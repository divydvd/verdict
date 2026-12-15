import pytest
from pydantic import ValidationError

from verdict.core.exceptions import DriverError, ElementNotFoundError
from verdict.core.models import Platform, Selector, UiNode
from verdict.device_driver.fake import FakeDeviceDriver
from verdict.scenario_engine.parser import parse_scenario
from verdict.scenario_engine.runner import run_scenario
from verdict.scenario_engine.schema import ScenarioSpec, StepSpec

FIELD = Selector(resource_id="preview")


def _run(driver, *steps):
    return run_scenario(
        ScenarioSpec(name="preview", steps=list(steps)),
        driver,
        session_id="s",
        sleep=lambda _: None,
    )


def _equals(text, selector=FIELD):
    return StepSpec(
        action="assert", assertion="text_equals", selector=selector, args={"text": text}
    )


def test_clear_text_prevents_stale_input_passing_a_second_run(tmp_path):
    driver = FakeDeviceDriver()
    driver.set_hierarchy(
        UiNode(
            children=[
                UiNode(resource_id="other", text="keep"),
                UiNode(resource_id="preview", text="#"),
            ]
        )
    )
    path = tmp_path / "preview.yaml"
    path.write_text("""
name: preview
steps:
  - action: clear_text
    selector: {resource_id: preview}
  - action: assert
    assertion: text_equals
    selector: {resource_id: preview}
    args: {text: ""}
  - action: press_key
    key: KEYCODE_POUND
  - action: assert
    assertion: text_equals
    selector: {resource_id: preview}
    args: {text: "#"}
""")
    # The fake records the key but inserts nothing, just like the failing app.
    result = run_scenario(parse_scenario(path), driver, session_id="s", sleep=lambda _: None)
    assert [event.passed for event in result.timeline.events] == [True, True, True, False]
    assert driver.clear_text_calls == [FIELD]
    assert driver.get_text(FIELD) == ""
    assert driver.get_text(Selector(resource_id="other")) == "keep"


def test_clear_text_requires_a_selector_and_fails_on_a_missing_node():
    with pytest.raises(ValidationError, match="selector"):
        StepSpec(action="clear_text")
    result = _run(FakeDeviceDriver(), StepSpec(action="clear_text", selector=FIELD))
    assert result.status == "FAILED"
    assert "No matching field" in result.timeline.events[0].error


def test_clear_text_and_assertion_use_the_platform_selector():
    driver = FakeDeviceDriver(platform=Platform.IOS)
    driver.set_hierarchy(UiNode(resource_id="preview", text="old"))
    selector = {"android": {"resource_id": "android_preview"}, "ios": FIELD}
    assert _run(
        driver, StepSpec(action="clear_text", selector=selector), _equals("", selector)
    ).passed


@pytest.mark.parametrize(
    "actual, expected, passed",
    [
        ("#", "#", True),
        ("", "", True),
        ("# ", "#", False),
        ("e\u0301", "é", False),
        (None, "", False),
    ],
)
def test_text_equals_compares_the_whole_field(actual, expected, passed):
    driver = FakeDeviceDriver()
    driver.set_hierarchy(UiNode(resource_id="preview", text=actual))
    assert _run(driver, _equals(expected)).passed is passed


@pytest.mark.parametrize(
    "present, expected", [(True, "sample-value"), (True, "sample-other"), (False, "sample-other")]
)
def test_text_equals_keeps_field_values_out_of_the_timeline(present, expected):
    driver = FakeDeviceDriver()
    if present:
        driver.set_hierarchy(UiNode(text="sample-value"))
    result = _run(driver, _equals(expected, selector=Selector(text="sample-value")))
    assert result.passed is (present and expected == "sample-value")
    assert "sample-" not in result.timeline.model_dump_json()


@pytest.mark.parametrize("method", ["clear_text", "get_text"])
@pytest.mark.parametrize(
    "error, status, detail",
    [
        (ElementNotFoundError, "FAILED", "No matching field"),
        (DriverError, "FAILED", "Field operation failed"),
        (ConnectionError, "BLOCKED", "ConnectionError"),
    ],
)
def test_driver_errors_keep_status_without_echoing_field_data(
    monkeypatch, method, error, status, detail
):
    def fail(selector):
        raise error(f"sample-value for {selector!r}")

    driver = FakeDeviceDriver()
    monkeypatch.setattr(driver, method, fail)
    selector = Selector(text="sample-selector")
    step = (
        StepSpec(action="clear_text", selector=selector)
        if method == "clear_text"
        else _equals("", selector)
    )
    result = run_scenario(
        ScenarioSpec(name="preview", steps=[step]),
        driver,
        session_id="s",
        blocked_errors=(ConnectionError,),
    )
    assert result.status == status
    assert "sample-" not in result.timeline.model_dump_json()
    assert detail in result.timeline.events[0].error


def test_text_equals_missing_node_is_not_an_empty_field():
    assert not _run(FakeDeviceDriver(), _equals("")).passed


def test_text_equals_cannot_reuse_the_previous_steps_selector():
    driver = FakeDeviceDriver()
    driver.set_hierarchy(UiNode(resource_id="preview", text="ok"))
    result = _run(driver, _equals("ok"), _equals("ok", selector=None))
    assert [event.passed for event in result.timeline.events] == [True, False]
    assert "selector" in result.timeline.events[-1].error


@pytest.mark.parametrize("args", [{}, {"text": None}, {"text": 0}])
def test_text_equals_requires_a_string(args):
    step = StepSpec(action="assert", assertion="text_equals", selector=FIELD, args=args)
    result = _run(FakeDeviceDriver(), step)
    assert result.status == "FAILED"
    assert "text" in result.timeline.events[0].error
