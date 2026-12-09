from __future__ import annotations

import importlib.metadata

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
