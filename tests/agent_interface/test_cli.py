import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner

from verdict.agent_interface import cli
from verdict.assertions.base import assertion_registry
from verdict.core.models import AssertionResult, UiNode
from verdict.device_driver.fake import FakeDeviceDriver
from verdict.scenario_engine import runner as scenario_runner
from verdict.scenario_engine import schema as scenario_schema


class _PassAssertion:
    name = "cli_always_pass"

    def check(self, ctx):
        return AssertionResult(passed=True, message="ok")


@pytest.fixture(autouse=True)
def _isolated_assertion_registry():
    assertions_backup = dict(assertion_registry._factories)
    actions_backup = dict(scenario_runner._ACTIONS)
    fields_backup = dict(scenario_schema._REQUIRED_FIELDS)
    try:
        yield
    finally:
        assertion_registry._factories.clear()
        assertion_registry._factories.update(assertions_backup)
        scenario_runner._ACTIONS.clear()
        scenario_runner._ACTIONS.update(actions_backup)
        scenario_schema._REQUIRED_FIELDS.clear()
        scenario_schema._REQUIRED_FIELDS.update(fields_backup)


def _write_scenario(tmp_path: Path, **overrides) -> Path:
    spec = {
        "name": "cli-scenario",
        "steps": [
            {"action": "tap", "selector": {"resource_id": "text_field"}},
            {"action": "assert", "assertion": "cli_always_pass"},
        ],
    }
    spec.update(overrides)
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(spec))
    return path


def _driver_with_text_field() -> FakeDeviceDriver:
    driver = FakeDeviceDriver()
    driver.set_hierarchy(UiNode(resource_id="text_field"))
    return driver


def test_execute_run_happy_path_writes_reports(tmp_path):
    assertion_registry.register("cli_always_pass", lambda: _PassAssertion())
    scenario_path = _write_scenario(tmp_path)
    output_dir = tmp_path / "out"

    result = cli.execute_run(
        scenario_path,
        {},
        output_dir,
        ("json", "markdown"),
        device=None,
        driver_factory=lambda serial: _driver_with_text_field(),
    )

    assert result.passed is True
    assert (output_dir / "report.json").exists()
    assert (output_dir / "report.md").exists()
    assert not (output_dir / "report.html").exists()


def test_execute_run_reports_failure(tmp_path):
    scenario_path = _write_scenario(
        tmp_path,
        steps=[{"action": "wait_for", "selector": {"description": "missing"}, "timeout_ms": 10}],
    )
    output_dir = tmp_path / "out"

    result = cli.execute_run(
        scenario_path,
        {},
        output_dir,
        ("json",),
        device=None,
        driver_factory=lambda serial: FakeDeviceDriver(),
    )

    assert result.passed is False


def test_run_command_exits_zero_on_pass(tmp_path, monkeypatch):
    assertion_registry.register("cli_always_pass", lambda: _PassAssertion())
    scenario_path = _write_scenario(tmp_path)
    output_dir = tmp_path / "out"
    monkeypatch.setattr(cli, "AndroidUiautomator2Driver", lambda serial=None: _driver_with_text_field())

    runner = CliRunner()
    result = runner.invoke(cli.main, ["run", str(scenario_path), "--output-dir", str(output_dir)])

    assert result.exit_code == 0
    assert "PASSED" in result.output


def test_run_command_exits_nonzero_on_fail(tmp_path, monkeypatch):
    scenario_path = _write_scenario(
        tmp_path,
        steps=[{"action": "wait_for", "selector": {"description": "missing"}, "timeout_ms": 10}],
    )
    output_dir = tmp_path / "out"
    monkeypatch.setattr(cli, "AndroidUiautomator2Driver", lambda serial=None: FakeDeviceDriver())

    runner = CliRunner()
    result = runner.invoke(cli.main, ["run", str(scenario_path), "--output-dir", str(output_dir)])

    assert result.exit_code == 1
    assert "FAILED" in result.output


def test_run_command_parses_variables(tmp_path, monkeypatch):
    assertion_registry.register("cli_always_pass", lambda: _PassAssertion())
    spec = {
        "name": "cli-scenario-vars",
        "steps": [
            {"action": "launch", "package": "${target_app}"},
            {"action": "assert", "assertion": "cli_always_pass"},
        ],
    }
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(spec))
    output_dir = tmp_path / "out"
    driver = FakeDeviceDriver()
    monkeypatch.setattr(cli, "AndroidUiautomator2Driver", lambda serial=None: driver)

    runner = CliRunner()
    result = runner.invoke(
        cli.main,
        [
            "run",
            str(path),
            "-e",
            "target_app=com.example.app",
            "--output-dir",
            str(output_dir),
        ],
    )

    assert result.exit_code == 0
    assert driver.current_package == "com.example.app"


def test_run_command_rejects_malformed_variable(tmp_path):
    scenario_path = _write_scenario(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli.main, ["run", str(scenario_path), "-e", "not-a-kv-pair"])
    assert result.exit_code != 0


def test_baseline_command_prints_summary(tmp_path, monkeypatch):
    from tests.device_state.fake_adb import PLAY, TARGET, FakePhone

    phone = FakePhone()
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    folder = tmp_path / "ev"
    result = CliRunner().invoke(
        cli.main, ["baseline", TARGET, "--dir", str(folder), "--packages-prefix", PLAY]
    )
    assert result.exit_code == 0, result.output
    assert f"package {TARGET}: 2.0-debug+abc1234 (100)" in result.output
    assert "app data: 2 file(s) backed up with checksums" in result.output
    assert (folder / "baseline.json").exists()


def test_baseline_command_exits_2_when_blocked(tmp_path, monkeypatch):
    from tests.device_state.fake_adb import FakePhone

    phone = FakePhone(devices_list=[])
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["baseline", "com.example.keyboard.debug", "--dir", str(tmp_path / "e")]
    )
    assert result.exit_code == 2
    assert "BLOCKED: no phone is connected" in result.output


def _baseline_and_test(tmp_path):
    from tests.device_state.fake_adb import PLAY, TARGET, FakePhone
    from verdict.device_state.baseline import prepare_private_folder, take_baseline

    phone = FakePhone()
    folder = prepare_private_folder(tmp_path / "ev")
    take_baseline(phone, TARGET, PLAY, folder)
    phone.run_candidate_test(code=100)
    return phone, folder


def test_restore_command_prints_table_and_deletes_backups(tmp_path, monkeypatch):
    phone, folder = _baseline_and_test(tmp_path)
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["restore", "com.example.keyboard.debug", "--dir", str(folder), "--result", "FAIL"]
    )
    assert result.exit_code == 0, result.output
    assert "| item | baseline | final | equal |" in result.output
    assert "| font_scale | 1.0 | 1.0 | yes |" in result.output
    assert "backups deleted" in result.output
    assert not (folder / "app-data.tar").exists()
    assert (folder / "baseline.json").exists()


def test_restore_command_exits_1_and_keeps_backups_on_a_difference(tmp_path, monkeypatch):
    phone, folder = _baseline_and_test(tmp_path)
    phone.builds[b"pretest-apk"] = (100, "something-else")
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["restore", "com.example.keyboard.debug", "--dir", str(folder), "--result", "FAIL"]
    )
    assert result.exit_code == 1, result.output
    assert "| no |" in result.output
    assert (folder / "app-data.tar").exists()


def test_restore_command_blocks_when_adb_fails(tmp_path, monkeypatch):
    phone, folder = _baseline_and_test(tmp_path)
    phone.fail_on = {"tar -xf"}
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["restore", "com.example.keyboard.debug", "--dir", str(folder), "--result", "PASS"]
    )
    assert result.exit_code == 2
    assert "BLOCKED: the restore stopped; finish recovery manually:" in result.output
    assert "skill" not in result.output.lower()


def test_restore_command_reports_apk_probe_failure_and_keeps_backups(tmp_path, monkeypatch):
    from verdict.device_state.adb import AdbError

    phone, folder = _baseline_and_test(tmp_path)
    original_pull = phone.pull
    pulls = 0

    def interrupted_pull(remote, local):
        nonlocal pulls
        pulls += 1
        if pulls == 1:
            local.write_bytes(b"partial")
            raise AdbError("APK read interrupted")
        original_pull(remote, local)

    monkeypatch.setattr(phone, "pull", interrupted_pull)
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["restore", "com.example.keyboard.debug", "--dir", str(folder), "--result", "FAIL"]
    )
    assert result.exit_code == 2, result.output
    assert "BLOCKED: the restore stopped" in result.output
    assert "APK read interrupted" in result.output
    assert not any(c.startswith("install") or "tar -xf" in c for c in phone.commands)
    assert (folder / "app-data.tar").exists() and (folder / "pretest.apk").exists()
    assert not (folder / "final-check.apk").exists()


def test_restore_command_blocks_when_adb_fails_in_the_preflight(tmp_path, monkeypatch):
    from verdict.device_state.adb import AdbError

    phone, folder = _baseline_and_test(tmp_path)

    def broken_devices():
        raise AdbError("`adb devices` failed: no server")

    phone.devices = broken_devices
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    result = CliRunner().invoke(
        cli.main, ["restore", "com.example.keyboard.debug", "--dir", str(folder), "--result", "FAIL"]
    )
    assert result.exit_code == 2, result.output
    assert "BLOCKED: the preflight check failed" in result.output


def test_run_command_reports_blocked_when_the_device_connection_drops(tmp_path, monkeypatch):
    # verdict#10: a dead uiautomator2 server gives RemoteDisconnected.
    import http.client

    class _DroppingDriver(FakeDeviceDriver):
        def wait_for(self, selector, timeout_ms=5000):
            raise http.client.RemoteDisconnected("Remote end closed connection without response")

    scenario_path = _write_scenario(
        tmp_path,
        steps=[{"action": "wait_for", "selector": {"description": "x"}, "timeout_ms": 10}],
    )
    monkeypatch.setattr(cli, "AndroidUiautomator2Driver", lambda serial=None: _DroppingDriver())

    result = CliRunner().invoke(cli.main, ["run", str(scenario_path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == 2
    assert "BLOCKED" in result.output
    assert "RemoteDisconnected" in result.output
    assert not isinstance(result.exception, http.client.RemoteDisconnected)


def test_run_command_writes_the_report_when_a_hierarchy_assertion_is_blocked(tmp_path, monkeypatch):
    # A lost connection during the dump of a hierarchy assertion is BLOCKED, and
    # the report keeps the steps that ran before it.
    import json

    import uiautomator2 as u2

    class _DroppingDriver(FakeDeviceDriver):
        def dump_hierarchy(self):
            raise u2.exceptions.HTTPError("connection lost")

    driver = _DroppingDriver()
    driver.set_hierarchy(UiNode(resource_id="text_field"))
    scenario_path = _write_scenario(
        tmp_path,
        steps=[
            {"action": "launch", "package": "com.example.keyboard.debug"},
            {"action": "assert", "assertion": "keyboard_visible"},
        ],
    )
    monkeypatch.setattr(cli, "AndroidUiautomator2Driver", lambda serial=None: driver)
    out = tmp_path / "out"

    result = CliRunner().invoke(cli.main, ["run", str(scenario_path), "--output-dir", str(out)])

    assert result.exit_code == 2, result.output
    assert "cli-scenario: BLOCKED (1 attempt(s))" in result.output
    report = json.loads((out / "report.json").read_text())
    assert report["blocked"] is True
    events = report["timeline"]["events"]
    assert [event["passed"] for event in events] == [True, False]
    assert events[1]["error"].startswith("BLOCKED: the device connection failed: HTTPError")
    assert "**Result:** BLOCKED" in (out / "report.md").read_text()


def test_importing_cli_does_not_import_ime_domain():
    code = "import sys, verdict.agent_interface.cli; assert 'verdict.domains.ime' not in sys.modules"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_execute_run_lazy_loads_ime_domain(tmp_path):
    assertion_registry._factories.pop("keyboard_visible", None)
    scenario_runner._ACTIONS.pop("trigger_autocorrect", None)
    scenario_schema._REQUIRED_FIELDS.pop("trigger_autocorrect", None)
    spec = {
        "name": "ime-lazy-load",
        "steps": [
            {"action": "trigger_autocorrect"},
            {"action": "assert", "assertion": "keyboard_visible"},
        ],
    }
    scenario_path = tmp_path / "ime.yaml"
    scenario_path.write_text(yaml.safe_dump(spec))
    driver = FakeDeviceDriver()
    driver.set_hierarchy(UiNode(resource_id="keyboard_view", visible=True))

    result = cli.execute_run(
        scenario_path,
        {},
        tmp_path / "out",
        ("json",),
        device=None,
        driver_factory=lambda serial: driver,
    )

    assert result.passed is True


def test_cli_baseline_and_restore_allow_emulator(tmp_path, monkeypatch):
    import json

    from tests.device_state.fake_adb import PLAY, TARGET, FakePhone

    phone = FakePhone(devices_list=[("emulator-5554", "device")])
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: phone)
    runner = CliRunner()

    blocked_dir = tmp_path / "blocked"
    blocked = runner.invoke(
        cli.main, ["baseline", TARGET, "--dir", str(blocked_dir), "--packages-prefix", PLAY]
    )
    assert blocked.exit_code == 2
    assert "BLOCKED:" in blocked.output
    assert "emulator" in blocked.output

    emu_dir = tmp_path / "emu"
    ok_baseline = runner.invoke(
        cli.main,
        [
            "baseline",
            TARGET,
            "--dir",
            str(emu_dir),
            "--packages-prefix",
            PLAY,
            "--allow-emulator",
        ],
    )
    assert ok_baseline.exit_code == 0, ok_baseline.output
    saved = json.loads((emu_dir / "baseline.json").read_text())
    assert saved["allow_emulator"] is True

    phone.run_candidate_test(code=100)
    ok_restore = runner.invoke(
        cli.main,
        ["restore", TARGET, "--dir", str(emu_dir), "--result", "PASS"],
    )
    assert ok_restore.exit_code == 0, ok_restore.output

    legacy_phone = FakePhone(devices_list=[("emulator-5554", "device")])
    monkeypatch.setattr(cli, "SubprocessAdb", lambda serial: legacy_phone)
    legacy_dir = tmp_path / "legacy"
    runner.invoke(
        cli.main,
        [
            "baseline",
            TARGET,
            "--dir",
            str(legacy_dir),
            "--packages-prefix",
            PLAY,
            "--allow-emulator",
        ],
    )
    legacy_json = json.loads((legacy_dir / "baseline.json").read_text())
    legacy_json.pop("allow_emulator")
    (legacy_dir / "baseline.json").write_text(json.dumps(legacy_json))
    legacy_phone.run_candidate_test(code=100)

    blocked_restore = runner.invoke(
        cli.main,
        ["restore", TARGET, "--dir", str(legacy_dir), "--result", "PASS"],
    )
    assert blocked_restore.exit_code == 2
    assert "emulator" in blocked_restore.output

    forced_restore = runner.invoke(
        cli.main,
        ["restore", TARGET, "--dir", str(legacy_dir), "--result", "PASS", "--allow-emulator"],
    )
    assert forced_restore.exit_code == 0, forced_restore.output


def test_validate_directory_runs_both_smoke_examples_offline(monkeypatch):
    def unexpected_ime_import(name):
        pytest.fail(f"Built-in scenarios must not load a domain plugin: {name}")

    monkeypatch.setattr(cli, "importlib", SimpleNamespace(import_module=unexpected_ime_import))
    examples = Path(__file__).resolve().parents[2] / "examples"
    result = CliRunner().invoke(cli.main, ["validate", str(examples)])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"OK {examples / 'android_smoke.yaml'}",
        f"OK {examples / 'ios_smoke.yaml'}",
    ]


def test_validate_reports_each_error_and_continues(tmp_path):
    bad_yaml = tmp_path / "a-malformed.yaml"
    bad_yaml.write_text("steps: [")
    unknown = tmp_path / "b-unknown.yml"
    unknown.write_text("name: unknown\nsteps: [{action: assert, assertion: no_such_check}]")
    missing = tmp_path / "c-missing.yml"
    missing.write_text("name: variable\nsteps: [{action: launch, package: '${PACKAGE}'}]")
    good = tmp_path / "d-valid.yaml"
    good.write_text("name: valid\nsteps: [{action: assert, assertion: screenshot_captured}]")

    result = CliRunner().invoke(cli.main, ["validate", str(tmp_path)])
    assert result.exit_code == 1
    lines = result.output.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith(f"INVALID {bad_yaml}:")
    assert lines[1] == f"INVALID {unknown}: step 1: unknown assertion 'no_such_check'"
    assert lines[2].startswith(f"INVALID {missing}: Undefined variable")
    assert lines[3] == f"OK {good}"


def test_validate_rejects_non_string_variable_and_checks_next_file(tmp_path):
    bad = tmp_path / "a-numeric-variable.yaml"
    bad.write_text(
        "name: invalid\nvariables: {N: 1}\nsteps: [{action: launch, package: '${N}'}]\n"
    )
    good = tmp_path / "b-string-variable.yaml"
    good.write_text(
        'name: valid\nvariables: {N: "1"}\nsteps: [{action: launch, package: "${N}"}]\n'
    )

    result = CliRunner().invoke(cli.main, ["validate", str(bad), str(good)])

    assert result.exit_code == 1
    assert result.output.splitlines() == [
        f"INVALID {bad}: 'variables' in {bad} must map strings to strings",
        f"OK {good}",
    ]


def test_validate_variables_and_lazy_ime_registration(tmp_path):
    path = _write_scenario(
        tmp_path,
        steps=[
            {"action": "${ACTION}"},
            {"action": "assert", "assertion": "keyboard_visible"},
        ],
    )
    result = CliRunner().invoke(
        cli.main, ["validate", "-e", "ACTION=trigger_autocorrect", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert result.output == f"OK {path}\n"


def test_validate_requires_selector_for_each_declared_platform(tmp_path):
    path = _write_scenario(
        tmp_path,
        platforms=["android", "ios"],
        steps=[{"action": "tap", "selector": {"android": {"resource_id": "send"}}}],
    )
    result = CliRunner().invoke(cli.main, ["validate", str(path)])

    assert result.exit_code == 1
    assert "no selector for platform 'ios'" in result.output
