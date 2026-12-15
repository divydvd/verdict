# Field text verification

Last verified: 2026-12-15

Scope: source and host tests only. Physical verification remains deferred.

## Abstract
Verdict checks the preview field after keyboard input.
Android hierarchy XML can replace emoji with dots.
Field assertions use a platform text read to avoid that loss on Android.

## Purpose
The IME assertions report the actual text of the preview field, including Unicode and whitespace.
The generic `text_equals` assertion can target any field. Its result omits both text values.
For `clear_text` and `text_equals`, the timeline also omits native driver error details.
Use synthetic values: separately captured screenshots or hierarchy evidence may include text.

## Checking a field across repeated runs
Clear the previous value before sending a key. Otherwise a stale match can hide a missed key.

```yaml
- action: clear_text
  selector: {resource_id: preview}
- action: assert
  assertion: text_equals
  selector: {resource_id: preview}
  args: {text: ""}
```

`clear_text` fails if the field is missing. `text_equals` calls `driver.get_text` with the
step's platform selector. It matches the whole string, including whitespace. A missing
field or missing text does not match `""`. Android hierarchy XML can show a hint for an
empty field. The assertion uses the native value instead; if the native API itself returns
a hint, Verdict compares it literally rather than guessing that the field is empty.

## Entry points
- `execute_run()` in `src/verdict/agent_interface/cli.py` calls `verdict.domains.ime.register()` before `parse_scenario()`.
- Scenario `assert` with `text_inserted` or `autocorrect_applied` enters `src/verdict/scenario_engine/runner.py`.
- The assertion registry selects the implementation in `src/verdict/domains/ime/assertions.py`.

## IME assertion sequence
1. The CLI lazy-loads `verdict.domains.ime` and registers IME actions and assertions once.
2. The runner creates the assertion and passes the run context.
3. The assertion calls `driver.get_text(TEXT_FIELD)`.
4. Android maps the selector through `_ui_object` and calls native `get_text(timeout=0)`.
5. iOS parses its existing XML source. It keeps its empty-field and placeholder rules.
6. The fake driver reads its configured node.
7. `text_inserted` checks substring membership in the actual text.
8. `autocorrect_applied` requires the corrected substring and rejects the original substring when supplied.
9. The runner records the result or error in the timeline. Existing settling and scenario retry rules remain unchanged.

## Key files
| File | Role |
| --- | --- |
| `src/verdict/agent_interface/cli.py` | Lazy-loads `verdict.domains.ime` inside `execute_run()` |
| `src/verdict/device_driver/base.py` | Defines the text-read contract |
| `src/verdict/device_driver/android.py` | Reads native Android text and classifies read errors |
| `src/verdict/device_driver/ios_appium.py` | Uses the existing iOS source parser |
| `src/verdict/device_driver/ios_hierarchy.py` | Preserves iOS value and placeholder rules |
| `src/verdict/device_driver/fake.py` | Supplies host-only field state |
| `src/verdict/domains/ime/assertions.py` | Checks actual field text |
| `src/verdict/scenario_engine/runner.py` | Records failures and connection blockers |

## Invariants
- Importing `verdict.agent_interface.cli` does not import `verdict.domains.ime` until `execute_run()` runs; `verdict.domains.ime.register()` is idempotent.
- Read text without normalization, trimming, or punctuation substitution.
- Android field assertions never use hierarchy XML as a text fallback.
- A missing field never passes, including when the expected substring is empty.
- An empty field remains empty. iOS labels and placeholders are not inserted text.
- Android RPC failures raise `DriverError`. Connection errors propagate for the runner to report BLOCKED.
- Invalid Android text responses raise `DriverError`, not an empty or matching default.
- Hierarchy evidence remains available and unchanged. It can differ from the native Android field text.
- Preserve historical results. A repaired tool does not turn an older FAIL into a PASS.

## Tests
- `tests/scenario_engine/test_clear_text.py`: repeat runs, exact values, missing fields and platform selectors.
- `tests/device_driver/test_android_text.py`: lossy XML, exact emoji, combining text, negative results, errors, and scenario reporting.
- `tests/device_driver/test_ios_text.py`: Unicode, placeholders, empty fields, missing fields, and transport errors.
- `tests/domains/ime/test_assertions.py`: fake field reads, substring checks, and autocorrect negatives.
- `tests/device_driver/test_base.py`: protocol composition.
- Physical follow-up: Use synthetic text under a fresh coordinator grant. Check the native read before another full scenario.

## Pitfalls
- **Emoji assertion fails despite correct field text.** Android XML can contain dots before Python parses it. Use the native text read.
- **An empty iOS field appears to contain a prompt.** XCUITest can report a placeholder as its value. Keep the parser's safe empty-field rule.
- **A read failure looks like an assertion mismatch.** Do not substitute defaults or hierarchy text after native errors.

## Conclusion
Host tests cover the tool repair and its platform contracts.
The coordinator must use a fresh device grant for the physical follow-up.
Keep the original failed report and create separate evidence for the corrected tool.
