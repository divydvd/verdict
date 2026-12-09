"""Readiness checks for Android device tests (``verdict doctor android``)."""

from __future__ import annotations

import importlib.metadata
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

ANDROID_PACKAGES_INSTALL = "python -m pip install uiautomator2 adbutils"
_ADB_INSTALL_FIX = "Install Android SDK Platform-Tools and add its platform-tools directory to PATH"
_DEVICE_FIX = "Connect an Android device, enable USB debugging, and run `adb devices`"
_UNAUTHORIZED_FIX = (
    "Unlock the device and accept its USB debugging authorization prompt, then run `adb devices`"
)
_OFFLINE_FIX = (
    "Reconnect and unlock the device, then restart adb with `adb kill-server` "
    "and `adb start-server`"
)
_EMULATOR_FIX = "Pass `--allow-emulator` to use an emulator for this check"


class CheckStatus(str, Enum):
    OK = "OK"
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True)
class Check:
    name: str
    status: CheckStatus
    detail: str
    fix: str | None = None


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def output(self) -> str:
        return f"{self.stdout}\n{self.stderr}"


@dataclass(frozen=True)
class AndroidDevice:
    serial: str
    state: str

    @property
    def is_emulator(self) -> bool:
        return self.serial.startswith("emulator-")


CommandRunner = Callable[[Sequence[str]], CommandResult]
VersionLookup = Callable[[str], str]


def subprocess_runner(command: Sequence[str]) -> CommandResult:
    try:
        done = subprocess.run(list(command), capture_output=True, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired as exc:
        return CommandResult(returncode=124, stderr=f"timeout after {exc.timeout} s")
    return CommandResult(done.returncode, done.stdout, done.stderr)


def _run(runner: CommandRunner, command: Sequence[str]) -> CommandResult | None:
    try:
        return runner(command)
    except OSError:
        return None


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _failed(command: Sequence[str], result: CommandResult) -> str:
    reason = _first_line(result.stderr) or _first_line(result.stdout) or "no output"
    return f"`{' '.join(command)}` failed with exit code {result.returncode}: {reason}"


def check_python_runtime(version: tuple[int, int, int] | None = None) -> Check:
    current = version or sys.version_info[:3]
    rendered = ".".join(str(part) for part in current)
    if current[:2] < (3, 11):
        return Check(
            "Python",
            CheckStatus.FAIL,
            f"Python {rendered} is unsupported; Verdict requires Python 3.11 or later",
            "Install Python 3.11 or later and rerun Verdict with that interpreter",
        )
    return Check("Python", CheckStatus.OK, f"Python {rendered}")


def check_package(name: str, version_lookup: VersionLookup) -> Check:
    try:
        version = version_lookup(name)
    except importlib.metadata.PackageNotFoundError:
        return Check(
            name,
            CheckStatus.FAIL,
            "not installed",
            ANDROID_PACKAGES_INSTALL,
        )
    return Check(name, CheckStatus.OK, f"version {version}")


def check_adb(runner: CommandRunner) -> Check:
    command = ["adb", "version"]
    result = _run(runner, command)
    if result is None:
        return Check("adb", CheckStatus.FAIL, "adb is missing from PATH", _ADB_INSTALL_FIX)
    if result.returncode != 0:
        return Check(
            "adb",
            CheckStatus.FAIL,
            _failed(command, result),
            "Repair Android SDK Platform-Tools and ensure `adb version` succeeds",
        )
    return Check("adb", CheckStatus.OK, _first_line(result.stdout))


def parse_devices(output: str) -> list[AndroidDevice]:
    devices = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] != "List" and not fields[0].startswith("*"):
            devices.append(AndroidDevice(fields[0], fields[1]))
    return devices


def _state_failure(device: AndroidDevice) -> Check:
    if device.state == "unauthorized":
        return Check("device", CheckStatus.FAIL, f"{device.serial} is unauthorized", _UNAUTHORIZED_FIX)
    if device.state == "offline":
        return Check("device", CheckStatus.FAIL, f"{device.serial} is offline", _OFFLINE_FIX)
    return Check(
        "device",
        CheckStatus.FAIL,
        f"{device.serial} is in adb state `{device.state}`, not `device`",
        _DEVICE_FIX,
    )


def check_device(
    runner: CommandRunner,
    device: str | None,
    allow_emulator: bool,
    adb_available: bool,
) -> Check:
    if not adb_available:
        return Check(
            "device",
            CheckStatus.FAIL,
            "cannot check devices because adb is unavailable",
            _ADB_INSTALL_FIX,
        )

    command = ["adb", "devices"]
    result = _run(runner, command)
    if result is None:
        return Check("device", CheckStatus.FAIL, "`adb devices` could not start", _ADB_INSTALL_FIX)
    if result.returncode != 0:
        return Check("device", CheckStatus.FAIL, _failed(command, result), _DEVICE_FIX)

    devices = parse_devices(result.stdout)
    if device is not None:
        selected = next((found for found in devices if found.serial == device), None)
        if selected is None:
            found = ", ".join(f"{item.serial} ({item.state})" for item in devices)
            detail = f"{device} is not listed by adb"
            if found:
                detail += f"; found: {found}"
            return Check("device", CheckStatus.FAIL, detail, _DEVICE_FIX)
        if selected.state != "device":
            return _state_failure(selected)
        if selected.is_emulator and not allow_emulator:
            return Check(
                "device",
                CheckStatus.FAIL,
                f"{selected.serial} is an emulator, which is not allowed by default",
                _EMULATOR_FIX,
            )
        return Check(
            "device",
            CheckStatus.OK,
            f"{selected.serial} ({'emulator' if selected.is_emulator else 'physical device'})",
        )

    if not devices:
        return Check("device", CheckStatus.FAIL, "found no Android devices", _DEVICE_FIX)
    if len(devices) > 1:
        available = ", ".join(f"{item.serial} ({item.state})" for item in devices)
        serials = ", ".join(item.serial for item in devices)
        return Check(
            "device",
            CheckStatus.FAIL,
            f"found multiple devices: {available}",
            f"Choose one with `--device SERIAL`; available serials: {serials}",
        )

    selected_device = devices[0]
    if selected_device.state != "device":
        return _state_failure(selected_device)
    if selected_device.is_emulator and not allow_emulator:
        return Check(
            "device",
            CheckStatus.FAIL,
            f"{selected_device.serial} is an emulator, which is not allowed by default",
            _EMULATOR_FIX,
        )
    return Check(
        "device",
        CheckStatus.OK,
        f"{selected_device.serial} "
        f"({'emulator' if selected_device.is_emulator else 'physical device'})",
    )


def run_android_doctor(
    device: str | None,
    allow_emulator: bool,
    runner: CommandRunner = subprocess_runner,
    version_lookup: VersionLookup = importlib.metadata.version,
) -> list[Check]:
    """Run Android host and device readiness checks."""
    adb = check_adb(runner)
    return [
        check_python_runtime(),
        check_package("uiautomator2", version_lookup),
        check_package("adbutils", version_lookup),
        adb,
        check_device(runner, device, allow_emulator, adb.status is CheckStatus.OK),
    ]


def doctor_passed(checks: Sequence[Check]) -> bool:
    """Return True if no required check failed."""
    return all(check.status is not CheckStatus.FAIL for check in checks)
