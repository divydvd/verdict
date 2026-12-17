from __future__ import annotations

import http.client
import shlex
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

try:
    import adbutils
    import uiautomator2 as u2
except ImportError:
    # The Android packages are optional at import time: `verdict doctor
    # android` must still start and report them missing (FAIL + fix, exit
    # 2) instead of crashing with ModuleNotFoundError. A real device run
    # still needs them -- see __post_init__.
    adbutils = None
    u2 = None

from verdict.core.exceptions import DriverError, ElementNotFoundError
from verdict.core.models import (
    Direction,
    KeyEvent,
    KeyInput,
    Platform,
    RecordingHandle,
    Selector,
    UiHierarchy,
    normalize_key,
)
from verdict.device_driver.android_hierarchy import dump_with_retry
from verdict.device_driver.android_keys import input_failed, key_input_commands, keyevent_command

# Maps our platform-neutral Selector field names onto uiautomator2's
# UiSelector kwarg names (see uiautomator2._selector.Selector.__fields).
_SELECTOR_FIELD_MAP = {
    "resource_id": "resourceId",
    "text": "text",
    "description": "description",
    "class_name": "className",
}


class _NeverRaised(Exception):
    """Stands in for a uiautomator2/adbutils error when it is not installed."""


def _driver_error(module: Any, *path: str) -> type[BaseException]:
    target: Any = module
    for part in path:
        target = getattr(target, part, None)
        if target is None:
            return _NeverRaised
    return cast(type[BaseException], target)


_DEVICE_ERROR = _driver_error(u2, "exceptions", "DeviceError")
_ADB_ERROR = _driver_error(adbutils, "AdbError")
_UI_OBJECT_NOT_FOUND_ERROR = _driver_error(u2, "exceptions", "UiObjectNotFoundError")
_RPC_ERROR = _driver_error(u2, "exceptions", "RPCError")
_U2_BASE_ERROR: type[Exception] = cast(
    type[Exception], _driver_error(u2, "exceptions", "BaseException")
)

# Errors that mean the device connection or the uiautomator2 server failed.
# They are not test results, so the CLI reports BLOCKED for them.
CONNECTION_ERRORS: tuple[type[BaseException], ...] = (
    ConnectionError,
    http.client.HTTPException,
    _DEVICE_ERROR,
    _ADB_ERROR,
)


def _expand_ime_id(ime_id: str) -> str:
    """Write an IME id in its long form: `pkg/.Service` becomes `pkg/pkg.Service`."""
    package, sep, service = ime_id.strip().partition("/")
    if sep and service.startswith("."):
        return f"{package}/{package}{service}"
    return ime_id.strip()


def _to_u2_kwargs(selector: Selector) -> dict[str, str]:
    kwargs: dict[str, str] = {}
    for our_field, u2_field in _SELECTOR_FIELD_MAP.items():
        value = getattr(selector, our_field)
        if value is not None:
            kwargs[u2_field] = value
    return kwargs


@dataclass
class AndroidUiautomator2Driver:
    """`DeviceDriver` implementation for Android — see ADR-0002.

    InputDriver operations go through `uiautomator2` (element selection,
    waits, gestures, text input). AppLifecycleDriver/DiagnosticsDriver
    operations go through the underlying `adbutils.AdbDevice`
    (`self._device.adb_device`) — install/uninstall/clear-data, logcat,
    screen recording, and bugreports have no IME-specific behaviour and
    don't benefit from the uiautomator2 layer.
    """

    serial: str | None = None
    evidence_dir: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="verdict-android-")))
    platform: Platform = field(default=Platform.ANDROID, init=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    dump_attempts: int = 3
    dump_retry_ms: int = 250
    tap_settle_ms: int = 1500
    tap_settle_checks: int = 8
    tap_wait_ms: int = 5000

    _device: u2.Device = field(init=False, repr=False)
    _adb: adbutils.AdbDevice = field(init=False, repr=False)
    _active_recording: tuple[RecordingHandle, Path] | None = field(default=None, init=False, repr=False)
    _settle_before_tap: bool = field(default=True, init=False, repr=False)

    def __post_init__(self) -> None:
        if u2 is None or adbutils is None:
            raise ImportError(
                "uiautomator2/adbutils is not installed. Install it: "
                "python -m pip install uiautomator2 adbutils"
            )
        self._device = u2.connect(self.serial) if self.serial else u2.connect()
        self._adb = self._device.adb_device
        self._restart_server()

    def _restart_server(self) -> None:
        # Let uiautomator2 stop its owned process connection. A name-based
        # kill can also stop a server owned by another runner.
        self._device.stop_uiautomator(wait=True)
        self._device.start_uiautomator()

    def _ui_object(self, selector: Selector) -> Any:
        return self._device(**_to_u2_kwargs(selector))

    # -- InputDriver -----------------------------------------------------

    def tap(self, x: int, y: int) -> None:
        self._device.click(x, y)

    def tap_selector(self, selector: Selector) -> None:
        obj = self._ui_object(selector)
        if not self._wait_until_exists(obj):
            raise ElementNotFoundError(f"No element matching {selector!r}")
        if self._settle_before_tap:
            self._wait_until_still(obj)
            self._settle_before_tap = False
        obj.click()

    def _wait_until_exists(self, obj: Any) -> bool:
        # After a cold deep-link start, the app can make its task again, and
        # the element is missing for 1-2 s. Read again until tap_wait_ms ends.
        for _ in range(max(1, self.tap_wait_ms // self.dump_retry_ms)):
            if obj.exists:
                return True
            self.sleep(self.dump_retry_ms / 1000)
        return bool(obj.exists)

    def _wait_until_still(self, obj: Any) -> None:
        # The first tap after a launch can land during the screen transition
        # (the phone logs "QueryController: Could not detect idle state"), and
        # then the field does not get focus. Wait, then wait until the element
        # bounds stop moving.
        self.sleep(self.tap_settle_ms / 1000)
        last = self._bounds_or_none(obj)
        for _ in range(self.tap_settle_checks):
            self.sleep(self.dump_retry_ms / 1000)
            bounds = self._bounds_or_none(obj)
            if bounds is not None and bounds == last:
                return
            last = bounds

    @staticmethod
    def _bounds_or_none(obj: Any) -> Any:
        # A missing element during the transition is not a still element.
        try:
            return obj.info.get("bounds")
        except _UI_OBJECT_NOT_FOUND_ERROR:
            return None

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self._device.swipe(x1, y1, x2, y2, duration=duration_ms / 1000)

    def scroll(self, direction: Direction, selector: Selector | None = None) -> None:
        if selector is None:
            self._device.swipe_ext(direction.value)
            return
        obj = self._ui_object(selector)
        axis = obj.scroll.horiz if direction in (Direction.LEFT, Direction.RIGHT) else obj.scroll.vert
        action = axis.forward if direction in (Direction.DOWN, Direction.RIGHT) else axis.backward
        action()

    def type_text(self, text: str) -> None:
        self._device.send_keys(text)

    def type_keys(self, text: str, interval_ms: int = 150) -> None:
        # One `adb shell input` call per character: a single long `input text`
        # call races and drops characters on Android.
        for command in key_input_commands(text):
            self._shell_input(command)
            self.sleep(interval_ms / 1000)

    def press_key(self, key: KeyInput) -> None:
        try:
            normalized = normalize_key(key)
        except ValueError as exc:
            raise DriverError(str(exc)) from exc
        if isinstance(normalized, KeyEvent):
            self._device.press(normalized.value)
            return
        self._shell_input(keyevent_command(normalized))

    def _shell_input(self, command: str) -> None:
        output = str(self._adb.shell(command))
        if input_failed(output):
            raise DriverError(f"`{command}` failed: {output.strip()}")

    def screenshot(self) -> Path:
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"screenshot-{uuid.uuid4().hex}.png"
        self._device.screenshot(filename=str(path))
        return path

    def dump_hierarchy(self) -> UiHierarchy:
        return dump_with_retry(
            self._device.dump_hierarchy,
            attempts=self.dump_attempts,
            pause_s=self.dump_retry_ms / 1000,
            sleep=self.sleep,
            retry_on=(_U2_BASE_ERROR,),
            raise_as_is=CONNECTION_ERRORS,
        )

    def wait_for(self, selector: Selector, timeout_ms: int) -> bool:
        return bool(self._ui_object(selector).wait(timeout=timeout_ms / 1000))

    def get_text(self, selector: Selector) -> str | None:
        # Android hierarchy XML can replace supplementary Unicode with dots.
        try:
            text = self._ui_object(selector).get_text(timeout=0)
        except CONNECTION_ERRORS:
            raise
        except _UI_OBJECT_NOT_FOUND_ERROR:
            return None
        except _RPC_ERROR as exc:
            raise DriverError(f"text read for {selector!r} failed: {exc}") from exc
        if not isinstance(text, str):
            raise DriverError(f"text read for {selector!r} returned {type(text).__name__}, not str")
        return text

    # -- KeyboardDriver ----------------------------------------------------

    def select_keyboard(self, name: str) -> None:
        """Select the input method `name` with `ime set`, then check it. See ADR-0010.

        `name` is an IME id, for example
        `com.example.keyboard.debug/com.example.keyboard.ExampleImeService`. The
        input method must be on (`ime list -s`). The driver does not turn it on.
        """
        wanted = _expand_ime_id(name)
        enabled = [_expand_ime_id(ime) for ime in str(self._adb.shell("ime list -s")).split()]
        if wanted not in enabled:
            raise DriverError(
                f"select_keyboard: the input method '{name}' is not on. The input methods "
                f"that are on: {', '.join(enabled) or '(none)'}. Turn it on with "
                f"`adb shell ime enable {wanted}` or in Settings."
            )
        self._adb.shell(f"ime set {shlex.quote(wanted)}")
        active = _expand_ime_id(str(self._adb.shell("settings get secure default_input_method")))
        if active != wanted:
            raise DriverError(
                f"select_keyboard: `ime set {wanted}` ran, but the active input method is '{active}'"
            )

    # -- AppLifecycleDriver ------------------------------------------------

    def install(self, path: str) -> None:
        self._adb.install(path)

    def uninstall(self, package: str) -> None:
        self._adb.uninstall(package)

    def launch(self, package: str, activity: str | None = None) -> None:
        self._device.app_start(package, activity)
        self._settle_before_tap = True

    def clear_data(self, package: str) -> None:
        self._adb.app_clear(package)

    # -- DiagnosticsDriver ---------------------------------------------------

    def collect_logs(self, since: datetime | None = None) -> Path:
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"logcat-{uuid.uuid4().hex}.txt"
        output = self._adb.shell("logcat -d -v time")
        path.write_text(output)
        return path

    def start_recording(self) -> RecordingHandle:
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"recording-{uuid.uuid4().hex}.mp4"
        handle = RecordingHandle(recording_id=uuid.uuid4().hex, started_at=datetime.now(UTC))
        self._adb.start_recording(str(path))
        self._active_recording = (handle, path)
        return handle

    def stop_recording(self, handle: RecordingHandle) -> Path:
        if self._active_recording is None or self._active_recording[0].recording_id != handle.recording_id:
            raise DriverError(f"No active recording with id {handle.recording_id}")
        self._adb.stop_recording()
        _, path = self._active_recording
        self._active_recording = None
        return path

    def collect_bugreport(self) -> Path | None:
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        local_path = self.evidence_dir / f"bugreport-{uuid.uuid4().hex}.zip"
        try:
            output = self._adb.shell("bugreportz")
        except _ADB_ERROR:
            return None
        if not output.startswith("OK:"):
            return None
        remote_path = output.split("OK:", 1)[1].strip()
        self._adb.sync.pull(remote_path, str(local_path))
        return local_path
