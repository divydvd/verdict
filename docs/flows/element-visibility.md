# Element visibility and hierarchy contract

Last verified: 2026-12-07

Scope: source and host tests only.

## Abstract

`element_visible` and `element_absent` evaluate matching nodes whose `UiNode.visible` flag is `True`.
Hierarchy parsers populate `UiNode.visible` from platform XML attributes rather than defaulting hidden nodes to visible.

## Sequence

1. The runner receives an `assert` step with `element_visible` or `element_absent` and `step.selector`.
2. `_do_assert` in `src/verdict/scenario_engine/runner.py` copies `RunContext` with `selector=step.selector`.
3. The assertion calls `ctx.driver.dump_hierarchy()` and filters `hierarchy.find_all(selector)` to nodes where `node.visible` is `True`.
4. iOS (`src/verdict/device_driver/ios_hierarchy.py`) sets `visible` to `False` when XCUITest `visible="false"` is present, and `True` otherwise.
5. Android (`src/verdict/device_driver/android_hierarchy.py`) checks `visible-to-user` (falling back to `visible` when present) and treats `"false"` as hidden (`False`), defaulting to `True` when omitted.
6. `element_visible` passes when at least one visible node matches; `element_absent` passes when zero visible nodes match.

## Key files

| File                                             | Role                                                       |
| ------------------------------------------------ | ---------------------------------------------------------- |
| `src/verdict/core/models.py`                     | Defines `UiNode.visible` and `RunContext.selector`         |
| `src/verdict/scenario_engine/runner.py`          | Propagates `step.selector` in `_do_assert`                 |
| `src/verdict/device_driver/ios_hierarchy.py`     | Parses iOS `visible` attribute into `IosUiNode.visible`    |
| `src/verdict/device_driver/android_hierarchy.py` | Parses Android visibility attributes into `UiNode.visible` |
| `src/verdict/assertions/generic.py`              | Implements `element_visible` and `element_absent`          |
| `tests/assertions/test_generic.py`               | Unit and parser-to-runner scenario tests                   |
