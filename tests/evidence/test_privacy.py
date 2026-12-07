"""Evidence privacy: every writer leaves owner-only paths behind.

Issue #11: failure evidence was written under `/tmp` in a world-readable place.
The permissions have to survive three paths that do not go through
`EvidenceCollector`: an assertion calling the driver directly, a pre-existing
directory that is already 0755, and a caller-supplied evidence directory.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from verdict.agent_interface.cli import execute_run
from verdict.core.models import Platform
from verdict.device_driver.fake import FakeDeviceDriver
from verdict.evidence.collector import EvidenceCollector
from verdict.evidence.privacy import private_dir, private_file
from verdict.scenario_engine.runner import run_scenario
from verdict.scenario_engine.schema import ScenarioSpec, StepSpec

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX permission bits are the behaviour under test"
)

SCENARIO = Path(__file__).resolve().parents[2] / "examples" / "android_smoke.yaml"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def world_readable(path: Path) -> bool:
    """True when anyone outside the owner can read (or, for a dir, enter) it."""
    bits = mode(path)
    if path.is_dir():
        return bool(bits & 0o055)
    return bool(bits & 0o044)


def test_private_helpers_tighten_an_existing_directory_and_file(tmp_path: Path) -> None:
    """The helpers fix permissions that are already wrong, not just new ones."""
    directory = tmp_path / "evidence"
    directory.mkdir()
    directory.chmod(0o755)
    existing = directory / "logcat.txt"
    existing.write_text("secret")
    existing.chmod(0o644)

    assert private_dir(directory) == directory
    assert private_file(existing) == existing

    assert mode(directory) == 0o700
    assert mode(existing) == 0o600


def test_collector_tightens_a_world_readable_directory(tmp_path: Path) -> None:
    directory = tmp_path / "evidence"
    directory.mkdir()
    directory.chmod(0o755)
    driver = FakeDeviceDriver(evidence_dir=directory)
    collector = EvidenceCollector(driver, directory)

    ref = collector.capture("logcat", seq=0)

    assert ref is not None
    assert mode(directory) == 0o700
    assert mode(ref.path) == 0o600
    assert not world_readable(ref.path)


def test_assertion_path_tightens_what_the_driver_writes(tmp_path: Path) -> None:
    """Assertions call the driver directly, bypassing EvidenceCollector."""
    directory = tmp_path / "evidence"
    directory.mkdir()
    directory.chmod(0o755)
    driver = FakeDeviceDriver(evidence_dir=directory)

    screenshot = driver.screenshot()
    logs = driver.collect_logs()
    bugreport = driver.collect_bugreport()

    assert mode(directory) == 0o700
    for path in (screenshot, logs, bugreport):
        assert path is not None
        assert mode(path) == 0o600, path
        assert not world_readable(path)


def test_run_scenario_tightens_a_caller_supplied_evidence_dir(tmp_path: Path) -> None:
    directory = tmp_path / "caller-evidence"
    directory.mkdir()
    directory.chmod(0o755)

    run_scenario(
        ScenarioSpec(
            name="privacy",
            platforms=[Platform.ANDROID],
            steps=[StepSpec(action="launch", package="com.android.settings")],
        ),
        FakeDeviceDriver(evidence_dir=directory),
        session_id="privacy-session",
        evidence_dir=directory,
    )

    assert mode(directory) == 0o700


def test_execute_run_leaves_no_world_readable_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / "report" / "evidence"
    evidence.mkdir(parents=True)
    evidence.chmod(0o755)
    driver = FakeDeviceDriver(evidence_dir=evidence)

    execute_run(
        scenario_path=SCENARIO,
        variables={},
        output_dir=tmp_path / "report",
        formats=("json",),
        device=None,
        driver_factory=lambda _device: driver,
        platform=Platform.ANDROID,
    )

    assert mode(evidence) == 0o700
    for path in evidence.iterdir():
        if path.is_file():
            assert not world_readable(path), path


def test_a_storage_failure_happens_before_the_driver_is_opened(tmp_path: Path) -> None:
    """A directory that cannot be created must not leak a device session."""
    output_dir = tmp_path / "not-a-directory"
    output_dir.write_text("in the way")
    opened: list[str | None] = []

    def driver_factory(device: str | None) -> FakeDeviceDriver:
        opened.append(device)
        return FakeDeviceDriver()

    with pytest.raises(OSError):
        execute_run(
            scenario_path=SCENARIO,
            variables={},
            output_dir=output_dir,
            formats=("json",),
            device=None,
            driver_factory=driver_factory,
            platform=Platform.ANDROID,
        )

    assert opened == []
