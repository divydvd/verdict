from pathlib import Path

from verdict.assertions.base import assertion_registry
from verdict.assertions.generic import (
    AppDidNotCrashAssertion,
    ElementAbsentAssertion,
    ElementVisibleAssertion,
    LatencyUnderAssertion,
    ScreenshotCapturedAssertion,
)
from verdict.core.models import RunContext, Selector, UiHierarchy, UiNode
from verdict.device_driver.android_hierarchy import parse_hierarchy_xml
from verdict.device_driver.fake import FakeDeviceDriver
from verdict.device_driver.ios_hierarchy import parse_ios_hierarchy
from verdict.scenario_engine.runner import run_scenario
from verdict.scenario_engine.schema import ScenarioSpec, StepSpec


class _HierarchyDriver(FakeDeviceDriver):
    def __init__(self, hierarchy: UiHierarchy) -> None:
        super().__init__()
        self._parsed_hierarchy = hierarchy

    def dump_hierarchy(self) -> UiHierarchy:
        return self._parsed_hierarchy


def _ctx(driver: FakeDeviceDriver, **overrides) -> RunContext:
    defaults = {
        "session_id": "s1",
        "run_id": "r1",
        "scenario_name": "scenario",
        "driver": driver,
        "evidence_dir": driver.evidence_dir,
    }
    defaults.update(overrides)
    return RunContext(**defaults)


def test_builtin_assertions_are_registered():
    assert {
        "app_did_not_crash",
        "latency_under",
        "screenshot_captured",
        "element_visible",
        "element_absent",
    } <= set(assertion_registry.list())


def test_app_did_not_crash_passes_on_clean_logs():
    driver = FakeDeviceDriver()
    driver.set_logs("I/ActivityManager: Displaying com.example.app\n")
    result = AppDidNotCrashAssertion().check(_ctx(driver))
    assert result.passed is True


def test_app_did_not_crash_fails_on_fatal_exception():
    driver = FakeDeviceDriver()
    driver.set_logs("E/AndroidRuntime: FATAL EXCEPTION: main\nProcess: com.example.app\n")
    result = AppDidNotCrashAssertion().check(_ctx(driver))
    assert result.passed is False
    assert "FATAL EXCEPTION" in result.message
    assert result.evidence_refs[0].kind == "logcat"


def test_app_did_not_crash_scoped_to_package_ignores_other_crashes():
    driver = FakeDeviceDriver()
    driver.set_logs("E/AndroidRuntime: FATAL EXCEPTION: main\nProcess: com.other.app, PID: 123\n")
    result = AppDidNotCrashAssertion(package="com.example.app").check(_ctx(driver))
    assert result.passed is True


def test_app_did_not_crash_scoped_to_package_matches():
    driver = FakeDeviceDriver()
    driver.set_logs("E/AndroidRuntime: FATAL EXCEPTION: main\nProcess: com.example.app\n")
    result = AppDidNotCrashAssertion(package="com.example.app").check(_ctx(driver))
    assert result.passed is False


def test_latency_under_passes_when_within_limit():
    driver = FakeDeviceDriver()
    ctx = _ctx(driver, last_action_duration_ms=100.0)
    result = LatencyUnderAssertion(ms=500).check(ctx)
    assert result.passed is True


def test_latency_under_fails_when_over_limit():
    driver = FakeDeviceDriver()
    ctx = _ctx(driver, last_action_duration_ms=900.0)
    result = LatencyUnderAssertion(ms=500).check(ctx)
    assert result.passed is False


def test_latency_under_fails_when_no_prior_action():
    driver = FakeDeviceDriver()
    result = LatencyUnderAssertion(ms=500).check(_ctx(driver))
    assert result.passed is False
    assert "no prior action" in result.message


def test_screenshot_captured_passes_and_attaches_evidence():
    driver = FakeDeviceDriver()
    result = ScreenshotCapturedAssertion().check(_ctx(driver))
    assert result.passed is True
    assert result.message == "screenshot captured"
    assert isinstance(result.evidence_refs[0].path, Path)
    assert result.evidence_refs[0].path.exists()


def test_element_visible_and_absent_with_fake_driver():
    driver = FakeDeviceDriver()
    selector = Selector(text="Continue")
    driver.set_hierarchy(
        UiNode(
            children=[
                UiNode(text="Continue", visible=False),
                UiNode(text="Continue", visible=True),
            ]
        )
    )
    ctx = _ctx(driver, selector=selector)
    assert ElementVisibleAssertion().check(ctx).passed is True
    assert ElementAbsentAssertion().check(ctx).passed is False

    driver.set_hierarchy(UiNode(children=[UiNode(text="Continue", visible=False)]))
    assert ElementVisibleAssertion().check(ctx).passed is False
    assert ElementAbsentAssertion().check(ctx).passed is True

    driver.set_hierarchy(UiNode(children=[]))
    assert ElementVisibleAssertion().check(ctx).passed is False
    assert ElementAbsentAssertion().check(ctx).passed is True


def test_element_assertions_require_selector():
    driver = FakeDeviceDriver()
    ctx = _ctx(driver)
    assert ElementVisibleAssertion().check(ctx).passed is False
    assert ElementAbsentAssertion().check(ctx).passed is False


def test_element_visible_and_absent_in_run_scenario():
    driver = FakeDeviceDriver()
    driver.set_hierarchy(UiNode(children=[UiNode(text="Ready", visible=True)]))
    spec = ScenarioSpec(
        name="check-elements",
        steps=[
            StepSpec(
                action="assert",
                assertion="element_visible",
                selector=Selector(text="Ready"),
                settle_attempts=0,
            ),
            StepSpec(
                action="assert",
                assertion="element_absent",
                selector=Selector(text="Loading"),
                settle_attempts=0,
            ),
        ],
    )
    result = run_scenario(spec, driver, session_id="s1", evidence_dir=driver.evidence_dir)
    assert result.passed is True


def test_ios_xml_hidden_node_treated_as_absent_in_run_scenario():
    ios_xml = """<?xml version="1.0" encoding="UTF-8"?>
<AppiumAUT>
  <XCUIElementTypeApplication name="com.example.app" label="Demo" x="0" y="0" width="390" height="844">
    <XCUIElementTypeStaticText name="hidden_banner" label="Secret Banner" value="Secret Banner" visible="false" x="10" y="20" width="200" height="40" />
    <XCUIElementTypeButton name="submit_btn" label="Submit" value="Submit" visible="true" x="10" y="100" width="120" height="44" />
  </XCUIElementTypeApplication>
</AppiumAUT>
"""
    driver = _HierarchyDriver(parse_ios_hierarchy(ios_xml))
    spec = ScenarioSpec(
        name="ios-visibility",
        steps=[
            StepSpec(
                action="assert",
                assertion="element_visible",
                selector=Selector(text="Submit"),
                settle_attempts=0,
            ),
            StepSpec(
                action="assert",
                assertion="element_absent",
                selector=Selector(text="Secret Banner"),
                settle_attempts=0,
            ),
        ],
    )
    result = run_scenario(spec, driver, session_id="s-ios", evidence_dir=driver.evidence_dir)
    assert result.passed is True


def test_android_xml_visible_to_user_contract_in_run_scenario():
    android_xml = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" bounds="[0,0][1080,2280]">
    <node index="0" text="Hidden Toast" resource-id="com.example:id/toast" class="android.widget.TextView" visible-to-user="false" bounds="[0,0][200,50]" />
    <node index="1" text="Confirm" resource-id="com.example:id/confirm" class="android.widget.Button" visible-to-user="true" bounds="[100,500][400,600]" />
  </node>
</hierarchy>
"""
    hierarchy = UiHierarchy(raw_xml=android_xml, root=parse_hierarchy_xml(android_xml))
    driver = _HierarchyDriver(hierarchy)
    spec = ScenarioSpec(
        name="android-visibility",
        steps=[
            StepSpec(
                action="assert",
                assertion="element_visible",
                selector=Selector(text="Confirm"),
                settle_attempts=0,
            ),
            StepSpec(
                action="assert",
                assertion="element_absent",
                selector=Selector(text="Hidden Toast"),
                settle_attempts=0,
            ),
        ],
    )
    result = run_scenario(spec, driver, session_id="s-android", evidence_dir=driver.evidence_dir)
    assert result.passed is True
