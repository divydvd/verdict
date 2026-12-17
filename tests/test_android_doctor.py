from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from click.testing import CliRunner

from verdict.agent_interface import cli
from verdict.device_state import android_doctor
from verdict.device_state.android_doctor import CommandResult

_SERIAL = "R58M123456A"


def _ready_runner(devices: str = f"{_SERIAL}\tdevice\n"):
    calls: list[list[str]] = []

    def runner(command):
        calls.append(list(command))
        if command == ["adb", "version"]:
            return CommandResult(0, "Android Debug Bridge version 1.0.41")
        if command == ["adb", "devices"]:
            return CommandResult(0, f"List of devices attached\n{devices}")
        pytest.fail(f"unexpected subprocess call: {command}")

    return runner, calls


def _invoke_doctor(monkeypatch, runner, args=(), missing_packages=()):
    def run(device, allow_emulator):
        def version_lookup(package):
            if package in missing_packages:
                raise importlib.metadata.PackageNotFoundError(package)
            return {"uiautomator2": "3.2.8", "adbutils": "2.8.0"}[package]

        return android_doctor.run_android_doctor(device, allow_emulator, runner, version_lookup)

    monkeypatch.setattr(cli, "run_android_doctor", run)
    return CliRunner().invoke(cli.main, ["doctor", "android", *args])


def test_doctor_is_ready_for_one_physical_device(monkeypatch):
    runner, calls = _ready_runner()

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 0, result.output
    assert "OK   Python: Python " in result.output
    assert "OK   uiautomator2: version 3.2.8" in result.output
    assert "OK   adbutils: version 2.8.0" in result.output
    assert "OK   adb: Android Debug Bridge version 1.0.41" in result.output
    assert f"OK   device: {_SERIAL} (physical device)" in result.output
    assert calls == [["adb", "version"], ["adb", "devices"]]


def test_python_check_rejects_versions_before_311():
    check = android_doctor.check_python_runtime((3, 10, 14))

    assert check.status is android_doctor.CheckStatus.FAIL
    assert "requires Python 3.11 or later" in check.detail


def test_doctor_fails_when_adb_is_missing(monkeypatch):
    calls: list[list[str]] = []

    def runner(command):
        calls.append(list(command))
        raise FileNotFoundError("adb")

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 2
    assert "FAIL adb: adb is missing from PATH" in result.output
    assert "FAIL device: cannot check devices because adb is unavailable" in result.output
    assert calls == [["adb", "version"]]


@pytest.mark.parametrize("package", ["uiautomator2", "adbutils"])
def test_doctor_fails_when_an_android_package_is_missing(monkeypatch, package):
    runner, _ = _ready_runner()

    result = _invoke_doctor(monkeypatch, runner, missing_packages=(package,))

    assert result.exit_code == 2
    assert f"FAIL {package}: not installed" in result.output
    assert "python -m pip install uiautomator2 adbutils" in result.output


@pytest.mark.parametrize(
    ("state", "fix"),
    [
        ("unauthorized", "accept its USB debugging authorization prompt"),
        ("offline", "restart adb with `adb kill-server`"),
    ],
)
def test_doctor_explains_unavailable_device_states(monkeypatch, state, fix):
    runner, _ = _ready_runner(f"{_SERIAL}\t{state}\n")

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 2
    assert f"FAIL device: {_SERIAL} is {state}" in result.output
    assert fix in result.output


def test_doctor_fails_when_no_devices_are_listed(monkeypatch):
    runner, _ = _ready_runner("")

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 2
    assert "FAIL device: found no Android devices" in result.output
    assert "enable USB debugging" in result.output


def test_doctor_requires_a_serial_when_multiple_devices_are_listed(monkeypatch):
    runner, _ = _ready_runner(f"{_SERIAL}\tdevice\nemulator-5554\tdevice\n")

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 2
    assert "FAIL device: found multiple devices:" in result.output
    assert "Choose one with `--device SERIAL`" in result.output


def test_device_option_checks_only_the_selected_device(monkeypatch):
    runner, _ = _ready_runner(
        f"OTHER\tunauthorized\n{_SERIAL}\tdevice\nemulator-5554\toffline\n"
    )

    result = _invoke_doctor(monkeypatch, runner, ["--device", _SERIAL])

    assert result.exit_code == 0, result.output
    assert f"OK   device: {_SERIAL} (physical device)" in result.output


def test_emulator_is_rejected_without_allow_flag(monkeypatch):
    runner, _ = _ready_runner("emulator-5554\tdevice\n")

    result = _invoke_doctor(monkeypatch, runner)

    assert result.exit_code == 2
    assert "FAIL device: emulator-5554 is an emulator, which is not allowed by default" in result.output
    assert "Pass `--allow-emulator`" in result.output


def test_allow_emulator_accepts_a_selected_emulator(monkeypatch):
    runner, _ = _ready_runner("emulator-5554\tdevice\n")

    result = _invoke_doctor(
        monkeypatch, runner, ["--device", "emulator-5554", "--allow-emulator"]
    )

    assert result.exit_code == 0, result.output
    assert "OK   device: emulator-5554 (emulator)" in result.output


_BLOCKED_IMPORT_DOCTOR = textwrap.dedent(
    """
    import sys

    blocked = sys.argv[1]
    names = {name for name in blocked.split(",") if name}


    class Blocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in names:
                raise ModuleNotFoundError(f"No module named '{fullname}'")
            return None


    sys.meta_path.insert(0, Blocker())
    for module in list(sys.modules):
        if module.split(".")[0] in names:
            del sys.modules[module]

    # A truly absent package has no importable module and no distribution
    # metadata, so simulate both halves of "not installed".
    import importlib.metadata

    real_version = importlib.metadata.version


    def fake_version(name):
        if name in names:
            raise importlib.metadata.PackageNotFoundError(name)
        return real_version(name)


    from verdict.device_state import android_doctor

    android_doctor.run_android_doctor.__defaults__ = (
        android_doctor.subprocess_runner,
        fake_version,
    )

    from click.testing import CliRunner

    from verdict.agent_interface import cli

    result = CliRunner().invoke(cli.main, ["doctor", "android"])
    print(result.output)
    print("EXIT_CODE", result.exit_code)
    print("EXCEPTION", repr(result.exception))
    """
)


@pytest.mark.parametrize(
    ("blocked", "missing"),
    [
        ("uiautomator2", ("uiautomator2",)),
        ("adbutils", ("adbutils",)),
        ("uiautomator2,adbutils", ("uiautomator2", "adbutils")),
    ],
)
def test_doctor_starts_when_an_android_package_cannot_be_imported(blocked, missing):
    # Regression test: the CLI must start (in a fresh interpreter, with the
    # package import blocked) and report FAIL + exit 2, instead of crashing
    # with ModuleNotFoundError before Click starts. Mocking package metadata
    # in this process cannot catch that, because the CLI is already imported.
    env = dict(os.environ)
    src = str(Path(android_doctor.__file__).resolve().parents[2])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")

    done = subprocess.run(
        [sys.executable, "-c", _BLOCKED_IMPORT_DOCTOR, blocked],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert "EXIT_CODE 2" in done.stdout
    assert "ModuleNotFoundError" not in done.stdout + done.stderr
    for package in missing:
        assert f"FAIL {package}: not installed" in done.stdout
        assert "python -m pip install uiautomator2 adbutils" in done.stdout
