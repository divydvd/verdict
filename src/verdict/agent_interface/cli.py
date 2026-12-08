"""Thin CLI wiring parser -> runner -> reporting. See docs/architecture.md §6.9, §9."""

from __future__ import annotations

import importlib
import json
import math
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, TypeVar

import click
import yaml

from verdict.assertions.base import assertion_registry
from verdict.core.exceptions import ScenarioValidationError, VerdictError
from verdict.core.models import Platform, Timeline
from verdict.device_driver.android import CONNECTION_ERRORS, AndroidUiautomator2Driver
from verdict.device_driver.base import DeviceDriver
from verdict.device_driver.ios_appium import (
    DEFAULT_APPIUM_URL,
    IOS_CONNECTION_ERRORS,
    IosAppiumDriver,
)
from verdict.device_state.adb import Adb, AdbError, SubprocessAdb
from verdict.device_state.baseline import (
    Baseline,
    BlockedError,
    preflight,
    prepare_private_folder,
    take_baseline,
)
from verdict.device_state.ios_doctor import (
    IOS_EXTRA_INSTALL,
    IosExtraMissingError,
    doctor_passed,
    ios_extra_installed,
    run_ios_doctor,
)
from verdict.device_state.restore import (
    RestoreReport,
    TestResult,
    delete_backups,
    load_baseline,
    restore,
)
from verdict.reporting.generator import DEFAULT_FORMATS, ReportGenerator
from verdict.scenario_engine.parser import parse_scenario
from verdict.scenario_engine.runner import ScenarioResult, run_scenario
from verdict.scenario_engine.schema import ScenarioSpec, is_registered_action

DriverFactory = Callable[[str | None], DeviceDriver]


def _default_driver_factory(serial: str | None) -> DeviceDriver:
    return AndroidUiautomator2Driver(serial=serial)


def ios_driver_factory(
    appium_url: str, app_paths: dict[str, str], capabilities: dict[str, Any] | None = None
) -> DriverFactory:
    """Return a factory that opens an Appium session on the iOS device with that UDID."""

    def factory(udid: str | None) -> DeviceDriver:
        if not ios_extra_installed():
            raise IosExtraMissingError(
                f"the `ios` extra is not installed. Install it: {IOS_EXTRA_INSTALL}"
            )
        return IosAppiumDriver(
            udid=udid,
            appium_url=appium_url,
            capabilities=dict(capabilities or {}),
            app_paths=app_paths,
        )

    return factory


def blocked_errors_for(platform: Platform) -> tuple[type[BaseException], ...]:
    """Return the errors that make a run BLOCKED on `platform`."""
    return IOS_CONNECTION_ERRORS if platform is Platform.IOS else CONNECTION_ERRORS


def _close_driver(driver: DeviceDriver) -> None:
    close = getattr(driver, "close", None)
    if callable(close):
        # The session can be gone already (a BLOCKED run). That does not change the result.
        with suppress(Exception):
            close()


def _skipped_result(spec: ScenarioSpec, platform: Platform) -> ScenarioResult:
    # The same result and reason as `run_scenario` gives, but without a driver session.
    supported = ", ".join(p.value for p in spec.platforms or ())
    return ScenarioResult(
        passed=False,
        skipped=True,
        skip_reason=(
            f"the scenario supports only {supported}; the device platform is {platform.value}"
        ),
        attempts=0,
        timeline=Timeline(run_id=str(uuid.uuid4()), scenario_name=spec.name),
    )


def execute_run(
    scenario_path: Path,
    variables: dict[str, str],
    output_dir: Path,
    formats: tuple[str, ...],
    device: str | None,
    driver_factory: DriverFactory = _default_driver_factory,
    platform: Platform = Platform.ANDROID,
) -> ScenarioResult:
    """Parse, run, and report on a scenario. Split out from the `run` click
    command so tests can inject a `driver_factory` (e.g. FakeDeviceDriver)
    without a real device/emulator attached.

    `platform` selects the errors that make the run BLOCKED. If the scenario
    does not support `platform`, the result is SKIPPED and the driver is not
    made. The run closes the driver session at the end, also after an error.
    """
    # Lazy-load the IME domain plugin so scenario_engine stays domain-agnostic
    # while importing verdict.agent_interface.cli does not pull in domains.ime.
    importlib.import_module("verdict.domains.ime").register()
    spec = parse_scenario(scenario_path, variables)
    if not spec.supports(platform):
        result = _skipped_result(spec, platform)
        ReportGenerator(output_dir).generate(result, formats=formats)
        return result
    driver = driver_factory(device)
    try:
        result = run_scenario(
            spec,
            driver,
            session_id=str(uuid.uuid4()),
            blocked_errors=blocked_errors_for(platform),
        )
    finally:
        _close_driver(driver)
    ReportGenerator(output_dir).generate(result, formats=formats)
    return result


def _parse_variable(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise click.BadParameter(f"expected KEY=VALUE, got {raw!r}")
    key, value = raw.split("=", 1)
    return key, value


def _parse_app(raw: str) -> tuple[str, str]:
    bundle_id, path = raw.split("=", 1) if "=" in raw else ("", "")
    if not bundle_id or not path:
        raise click.BadParameter(f"expected BUNDLE_ID=PATH, got {raw!r}")
    app = Path(path).expanduser().resolve()
    # clear_data uninstalls the app before it installs this file again, so a bad path
    # must stop the run before the driver is made.
    if not app.exists():
        raise click.BadParameter(f"{app} does not exist", param_hint="--app")
    is_app = app.is_dir() and app.suffix == ".app"
    is_ipa = app.is_file() and app.suffix == ".ipa"
    if not (is_app or is_ipa):
        raise click.BadParameter(
            f"{app} must be an .app folder or an .ipa file", param_hint="--app"
        )
    return bundle_id, str(app)


# Appium wants text for these keys, also when the value looks like a number or a boolean.
_STRING_CAPABILITIES = frozenset(
    {
        "platformVersion",
        "xcodeOrgId",
        "xcodeSigningId",
        "udid",
        "bundleId",
        "app",
        "deviceName",
        "automationName",
        "platformName",
        "updatedWDABundleId",
        "xcodeConfigFile",
        "webDriverAgentUrl",
    }
)


class _NonFiniteError(ValueError):
    pass


def _refuse_constant(name: str) -> Any:
    raise _NonFiniteError(f"{name} is not a valid capability value")


def _check_finite(value: Any, raw: str, hint: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise click.BadParameter(f"{raw!r} contains inf or nan", param_hint=hint)
    if isinstance(value, dict):
        for item in value.values():
            _check_finite(item, raw, hint)
    elif isinstance(value, list):
        for item in value:
            _check_finite(item, raw, hint)


def _parse_capability(raw: str) -> tuple[str, Any]:
    """Parse KEY=VALUE. Only true, false, null, an integer, an object, or an array is
    parsed as JSON. Other values, and the values of known text keys, stay text."""
    key, text = raw.split("=", 1) if "=" in raw else ("", "")
    if not key:
        raise click.BadParameter(f"expected KEY=VALUE, got {raw!r}", param_hint="--capability")
    if key.removeprefix("appium:") in _STRING_CAPABILITIES:
        return key, text
    try:
        value = json.loads(text, parse_constant=_refuse_constant)
    except _NonFiniteError as exc:
        raise click.BadParameter(f"{raw!r}: {exc}", param_hint="--capability") from exc
    except ValueError:
        return key, text
    if isinstance(value, (float, str)):
        return key, text
    _check_finite(value, raw, "--capability")
    return key, value


def load_capabilities(path: Path | None, pairs: tuple[str, ...]) -> dict[str, Any]:
    """Read the capabilities file (a JSON object), then apply the KEY=VALUE pairs on top."""
    capabilities: dict[str, Any] = {}
    if path is not None:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise click.BadParameter(
                f"cannot read {path} as JSON: {exc}", param_hint="--capabilities-file"
            ) from exc
        if not isinstance(data, dict):
            raise click.BadParameter(
                f"{path} must contain a JSON object", param_hint="--capabilities-file"
            )
        capabilities.update(data)
    capabilities.update(_parse_capability(raw) for raw in pairs)
    return capabilities


_F = TypeVar("_F", bound=Callable[..., Any])


def _capability_options(func: _F) -> _F:
    func = click.option(
        "--capabilities-file",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        default=None,
        help="A JSON object of Appium capabilities (iOS only).",
    )(func)
    func = click.option(
        "--capability",
        "capability_pairs",
        multiple=True,
        metavar="KEY=VALUE",
        help="An Appium capability (iOS only), for example appium:xcodeOrgId=TEAMID. "
        "true, false, null, an integer, a JSON object, and a JSON array are parsed; other "
        "values stay text. Known text keys (platformVersion, xcodeOrgId, udid, ...) always "
        "stay text. It overrides --capabilities-file. "
        "May be passed multiple times.",
    )(func)
    return func


@click.group()
def main() -> None:
    """Verdict: agentic mobile testing platform CLI."""


@main.command()
@click.argument("scenario_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--var",
    "-e",
    "variables",
    multiple=True,
    metavar="KEY=VALUE",
    help="Override/define a scenario variable. May be passed multiple times.",
)
@click.option(
    "--platform",
    type=click.Choice([Platform.ANDROID.value, Platform.IOS.value]),
    default=Platform.ANDROID.value,
    show_default=True,
    help="The platform of the device.",
)
@click.option(
    "--device",
    "-s",
    default=None,
    help="Android: the adb serial (default: the only connected device). "
    "iOS: the UDID of the iPhone or the Simulator.",
)
@click.option(
    "--appium-url",
    default=DEFAULT_APPIUM_URL,
    show_default=True,
    help="iOS only: the URL of the Appium server.",
)
@click.option(
    "--app",
    "apps",
    multiple=True,
    metavar="BUNDLE_ID=PATH",
    help="iOS only: the .app or .ipa file of a bundle id. clear_data needs it. "
    "May be passed multiple times.",
)
@_capability_options
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(path_type=Path),
    default=Path("verdict-report"),
    show_default=True,
    help="Directory to write report.{json,md,html} into.",
)
@click.option(
    "--formats",
    default=",".join(DEFAULT_FORMATS),
    show_default=True,
    help="Comma-separated subset of: json,markdown,html.",
)
def run(
    scenario_path: Path,
    variables: tuple[str, ...],
    platform: str,
    device: str | None,
    appium_url: str,
    apps: tuple[str, ...],
    capability_pairs: tuple[str, ...],
    capabilities_file: Path | None,
    output_dir: Path,
    formats: str,
) -> None:
    """Run SCENARIO_PATH on a connected Android or iOS device.

    Exit 0: PASSED. Exit 1: FAILED. Exit 2: BLOCKED, the device connection
    failed or the `ios` extra is not installed. The report keeps the steps
    before the BLOCKED step. Exit 3: SKIPPED, the scenario does not support
    the platform. The skip reason is printed.
    """
    var_dict = dict(_parse_variable(v) for v in variables)
    format_tuple = tuple(f.strip() for f in formats.split(",") if f.strip())
    target = Platform(platform)
    if target is Platform.IOS:
        app_paths = dict(_parse_app(a) for a in apps)
        capabilities = load_capabilities(capabilities_file, capability_pairs)
        factory = ios_driver_factory(appium_url, app_paths, capabilities)
    else:
        if apps or capability_pairs or capabilities_file:
            raise click.UsageError(
                "--app, --capability, and --capabilities-file apply only to --platform ios."
            )
        factory = _default_driver_factory
    blocked_errors = blocked_errors_for(target)

    try:
        result = execute_run(
            scenario_path, var_dict, output_dir, format_tuple, device, factory, target
        )
    except IosExtraMissingError as exc:
        click.echo(f"BLOCKED: {exc}", err=True)
        raise SystemExit(2) from exc
    except VerdictError as exc:
        raise click.ClickException(str(exc)) from exc
    except blocked_errors as exc:
        click.echo(f"BLOCKED: the device connection failed: {type(exc).__name__}: {exc}", err=True)
        raise SystemExit(2) from exc

    click.echo(f"{result.timeline.scenario_name}: {result.status} ({result.attempts} attempt(s))")
    click.echo(f"Report written to {output_dir}")
    if result.skipped:
        click.echo(f"SKIPPED: {result.skip_reason}", err=True)
        raise SystemExit(3)
    if result.blocked:
        click.echo(f"BLOCKED: {result.timeline.events[-1].error}", err=True)
        raise SystemExit(2)
    if not result.passed:
        raise SystemExit(1)


def _load_scenario_vocabulary(data: dict[str, Any]) -> None:
    steps = data.get("steps")
    if not isinstance(steps, list):
        return
    known_assertions = set(assertion_registry.list())
    for step in steps:
        if not isinstance(step, dict):
            continue
        action, assertion = step.get("action"), step.get("assertion")
        if (isinstance(action, str) and not is_registered_action(action)) or (
            action == "assert" and isinstance(assertion, str) and assertion not in known_assertions
        ):
            importlib.import_module("verdict.domains.ime").register()
            return


@main.command()
@click.argument("paths", metavar="PATH...", nargs=-1, required=True, type=click.Path(path_type=Path))
@click.option(
    "--var",
    "-e",
    "variables",
    multiple=True,
    metavar="KEY=VALUE",
    help="Override/define a scenario variable. May be passed multiple times.",
)
def validate(paths: tuple[Path, ...], variables: tuple[str, ...]) -> None:
    """Validate scenario files or directories without connecting to a device."""
    var_dict = dict(_parse_variable(value) for value in variables)
    failed = False
    for path in paths:
        if path.is_dir():
            files = sorted(
                p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".yaml", ".yml"}
            )
        else:
            files = [path]
        if not files:
            click.echo(f"INVALID {path}: no YAML files found")
            failed = True
        for file in files:
            try:
                spec = parse_scenario(file, var_dict, before_validate=_load_scenario_vocabulary)
                known_assertions = set(assertion_registry.list())
                platforms = spec.platforms or [Platform.ANDROID, Platform.IOS]
                for number, step in enumerate(spec.steps, start=1):
                    if step.action == "assert" and step.assertion not in known_assertions:
                        raise ScenarioValidationError(
                            f"step {number}: unknown assertion {step.assertion!r}"
                        )
                    for platform in platforms:
                        step.for_platform(platform)
            except (VerdictError, OSError, UnicodeError, yaml.YAMLError) as exc:
                click.echo(f"INVALID {file}: {' '.join(str(exc).splitlines())}")
                failed = True
            else:
                click.echo(f"OK {file}")
    if failed:
        raise SystemExit(1)


@main.group()
def doctor() -> None:
    """Check that this computer is ready for device tests."""


@doctor.command(name="ios")
@click.option("--device", "-s", default=None, help="The UDID of the iPhone or the Simulator to find.")
@click.option(
    "--appium-url",
    default=DEFAULT_APPIUM_URL,
    show_default=True,
    help="The URL of the Appium server.",
)
@_capability_options
def doctor_ios(
    device: str | None,
    appium_url: str,
    capability_pairs: tuple[str, ...],
    capabilities_file: Path | None,
) -> None:
    """Check that this Mac and the device are ready for iOS tests.

    The checks: Xcode, Appium, the XCUITest driver, the Appium server, ffmpeg,
    the device, Developer Mode, WDA signing, and the `ios` extra. Give the
    same capabilities as to `verdict run`, so the WDA signing check can read them.

    Each check prints one line: OK, INFO, WARN, or FAIL. Each INFO, WARN, and
    FAIL also prints a fix. Exit 0: no required check failed. Exit 2: a
    required check failed. A WARN does not change the exit code.
    """
    capabilities = load_capabilities(capabilities_file, capability_pairs)
    checks = run_ios_doctor(device, appium_url, capabilities)
    for check in checks:
        click.echo(f"{check.status.value:<4} {check.name}: {check.detail}")
        if check.fix:
            click.echo(f"     fix: {check.fix}")
    if not doctor_passed(checks):
        click.echo("iOS is not ready: fix each FAIL line.")
        raise SystemExit(2)
    click.echo("iOS is ready.")


AdbFactory = Callable[[str | None], Adb]


def _baseline_summary(baseline: Baseline, folder: Path) -> list[str]:
    state = baseline.state
    lines = [f"Baseline of {baseline.package} saved in {folder}"]
    for name, version in state.packages.items():
        lines.append(f"  package {name}: {version.version_name} ({version.version_code})")
    if baseline.package not in state.packages:
        lines.append(f"  {baseline.package} is not installed: no APK pull, no app-data backup")
    if state.apk_sha256:
        lines.append(f"  pretest APK SHA-256: {state.apk_sha256[:12]}")
    for key, value in {**state.keyboard, **state.display}.items():
        lines.append(f"  {key}: {value}")
    if baseline.app_data_tar:
        lines.append(f"  app data: {len(state.app_data_sha256)} file(s) backed up with checksums")
    if baseline.ime_enabled_by_verdict:
        lines.append(f"  enabled for the test: {baseline.ime_enabled_by_verdict}")
    return lines


def execute_baseline(
    package: str,
    folder: Path,
    prefix: str | None,
    device: str | None,
    adb_factory: AdbFactory | None = None,
    allow_emulator: bool = False,
) -> tuple[Baseline, Path]:
    adb = (adb_factory or SubprocessAdb)(device)
    resolved = prepare_private_folder(folder)
    preflight(adb, device, allow_emulator=allow_emulator)
    return (
        take_baseline(adb, package, prefix or package, resolved, allow_emulator=allow_emulator),
        resolved,
    )


@main.command()
@click.argument("package")
@click.option(
    "--dir",
    "folder",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Private evidence folder (mode 700, outside any git repo) for the backups.",
)
@click.option(
    "--packages-prefix",
    default=None,
    help="Record every package with this prefix, and never select one of their keyboards. "
    "Default: PACKAGE.",
)
@click.option("--device", "-s", default=None, help="adb serial of the one connected phone.")
@click.option(
    "--allow-emulator",
    is_flag=True,
    help="Allow recording a baseline on an Android emulator.",
)
def baseline(
    package: str,
    folder: Path,
    packages_prefix: str | None,
    device: str | None,
    allow_emulator: bool,
) -> None:
    """Record the phone's state for PACKAGE before a device test.

    Exit 0: saved. Exit 2: BLOCKED (the reason is printed); the phone is unchanged,
    or its keyboard is set back.
    """
    try:
        result, resolved = execute_baseline(
            package,
            folder,
            packages_prefix,
            device,
            allow_emulator=allow_emulator,
        )
    except (BlockedError, OSError) as exc:
        click.echo(f"BLOCKED: {exc}")
        raise SystemExit(2) from exc
    except VerdictError as exc:
        raise click.ClickException(str(exc)) from exc
    for line in _baseline_summary(result, resolved):
        click.echo(line)


def execute_restore(
    package: str,
    folder: Path,
    result: TestResult,
    device: str | None,
    adb_factory: AdbFactory | None = None,
    allow_emulator: bool = False,
) -> RestoreReport:
    baseline = load_baseline(folder, package)
    adb = (adb_factory or SubprocessAdb)(device)
    try:
        preflight(
            adb,
            device,
            check_lock=False,
            allow_emulator=allow_emulator or baseline.allow_emulator,
        )
    except (AdbError, OSError) as exc:
        raise BlockedError(f"the preflight check failed: {exc}") from exc
    try:
        return restore(adb, baseline, folder, result)
    except (AdbError, VerdictError, OSError) as exc:
        raise BlockedError(f"the restore stopped; finish recovery manually: {exc}") from exc


@main.command(name="restore")
@click.argument("package")
@click.option(
    "--dir",
    "folder",
    required=True,
    type=click.Path(file_okay=False, exists=True, path_type=Path),
    help="The evidence folder that `verdict baseline` used.",
)
@click.option(
    "--result",
    required=True,
    type=click.Choice(["PASS", "FAIL", "BLOCKED"]),
    help="PASS keeps the tested build. FAIL or BLOCKED installs the pretest APK (never a downgrade).",
)
@click.option("--keep-backup", is_flag=True, help="Keep the backup files after a good check.")
@click.option("--device", "-s", default=None, help="adb serial of the one connected phone.")
@click.option(
    "--allow-emulator",
    is_flag=True,
    help="Allow restoring onto an Android emulator.",
)
def restore_command(
    package: str,
    folder: Path,
    result: TestResult,
    keep_backup: bool,
    device: str | None,
    allow_emulator: bool,
) -> None:
    """Put the phone back to the baseline of PACKAGE after a device test.

    Exit 0: equal to the baseline (expected differences allowed). Exit 1: a difference
    stays. Exit 2: BLOCKED (the reason is printed).
    """
    try:
        report = execute_restore(package, folder, result, device, allow_emulator=allow_emulator)
    except BlockedError as exc:
        click.echo(f"BLOCKED: {exc}")
        raise SystemExit(2) from exc
    except VerdictError as exc:
        raise click.ClickException(str(exc)) from exc
    for note in report.notes:
        click.echo(f"- {note}")
    click.echo("| item | baseline | final | equal |\n| --- | --- | --- | --- |")
    for row in report.rows:
        click.echo(f"| {row.item} | {row.baseline} | {row.final} | {row.status} |")
    if not report.equal:
        click.echo("Restore check: a difference stays. The backups are kept.")
        raise SystemExit(1)
    if not keep_backup:
        delete_backups(folder)
    click.echo("Restore check: equal to the baseline" + ("." if keep_backup else "; backups deleted."))
