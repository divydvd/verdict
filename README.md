# Verdict

Deterministic end-to-end mobile testing for Android, iOS, and custom keyboards — driven from declarative YAML scenarios by humans and AI coding agents.

[![CI](https://github.com/divydvd/verdict/actions/workflows/ci.yml/badge.svg)](https://github.com/divydvd/verdict/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/verdict-mobile.svg)](https://pypi.org/project/verdict-mobile/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![GitHub Sponsors](https://img.shields.io/github/sponsors/divydvd?label=Sponsor)](https://github.com/sponsors/divydvd)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-%245-FFDD00?logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/divydwivedi)

![Verdict terminal demo](docs/assets/demo.gif)

## Install

Run the CLI directly with `uvx` and zero setup:

```bash
uvx --from verdict-mobile verdict --help
```

Or install Verdict in a Python 3.11+ environment:

```bash
pip install verdict-mobile

# Optional: add Appium XCUITest support for iOS devices and Simulators
pip install "verdict-mobile[ios]"
```

> **Package and import names:** The PyPI package name is `verdict-mobile`. The CLI command is `verdict`, and the Python package import is `import verdict`.

## 2-minute quickstart

1. Install `verdict-mobile` onto `PATH` with `pip install verdict-mobile` (or prefix `verdict` commands below with `uvx --from verdict-mobile`, and `uvx --from "verdict-mobile[ios]"` on iOS), then clone this repository for the bundled `examples/` scenarios and `docs/assets/demo.tape` script:

```bash
git clone https://github.com/divydvd/verdict.git
cd verdict
```

2. Connect an unlocked Android phone with USB debugging enabled (or start an Android emulator), and run [`examples/android_smoke.yaml`](examples/android_smoke.yaml):

```bash
verdict run examples/android_smoke.yaml --output-dir verdict-report
```

3. Open `verdict-report/report.html` (or read `verdict-report/report.md` and `verdict-report/report.json`) to inspect step timings, assertions, and evidence. To record a terminal demo GIF with Charmbracelet `vhs` from this repository checkout, run `vhs docs/assets/demo.tape` (see [`docs/assets/demo.tape`](docs/assets/demo.tape)).
4. On macOS with Appium (`pip install "verdict-mobile[ios]"`) and a booted iOS Simulator, check your host and run [`examples/ios_smoke.yaml`](examples/ios_smoke.yaml) (for a physical iPhone, add WebDriverAgent signing capabilities as shown in [iOS device tests](#ios-device-tests)):

```bash
verdict doctor ios --device UDID
verdict run examples/ios_smoke.yaml --platform ios --device UDID --output-dir verdict-report
```

Write your own scenario in YAML and pass runtime variables with `-e KEY=VALUE`:

```yaml
name: login-smoke
platforms:
  - android
  - ios
evidence:
  on_failure:
    - screenshot
    - hierarchy
steps:
  - action: launch
    package: com.example.app
  - action: wait_for
    selector:
      resource_id: login_screen
    timeout_ms: 5000
  - action: assert
    assertion: latency_under
    args:
      ms: 5000
  - action: assert
    assertion: screenshot_captured
```

## Architecture

```mermaid
flowchart LR
    YAML["Scenario YAML"] --> Engine["Parser & Runner"]
    Engine --> Driver["DeviceDriver<br/>(Android uiautomator2 / iOS Appium / FakeDeviceDriver)"]
    Driver --> Evidence["Evidence & Assertions"]
    Evidence --> Reports["JSON / Markdown / HTML Reports"]
```

Read the architecture documents for module boundaries and design records:

- [`docs/architecture.md`](docs/architecture.md) — module boundaries, invariants, and extension points.
- [`docs/implementation-plan.md`](docs/implementation-plan.md) — phased delivery plan and test strategy.
- [`docs/adr/`](docs/adr/) — architecture decision records.

## Shipped vs Roadmap

| Capability | Phase | Status | Notes |
| --- | --- | --- | --- |
| Declarative YAML scenario parser, retries, and runner | Phase 1 | **Shipped** | `ScenarioSpec`, variable substitution, platform filtering (`SKIPPED`), and failure evidence capture |
| Android `uiautomator2` device driver | Phase 1 | **Shipped** | Tap, swipe, scroll, key events, app lifecycle, hierarchy dump, logcat, screenshots, and screen recording |
| iOS Appium XCUITest driver + `verdict doctor ios` | Phase 1 | **Shipped** | Physical iPhone and Simulator support via `verdict-mobile[ios]` ([ADR-0009](docs/adr/0009-ios-driver-appium-xcuitest.md)) |
| Android `verdict baseline` and `verdict restore` | Phase 1 | **Shipped** | Pretest APK, app-data checksums, display settings, and safe keyboard state restore |
| Custom keyboard (IME) domain plugin (`verdict.domains.ime`) | Phase 1 | **Shipped** | `select_keyboard`, key-by-key typing, autocorrect, suggestion strip, swipe typing, and IME assertions |
| JSON, Markdown, and HTML reports + `FakeDeviceDriver` | Phase 1 | **Shipped** | Structured step timelines, portable `assets/` reports, and fast unit tests without hardware |
| Vision / LLM assertions (`screen_matches_intent`) | Phase 2 | **Roadmap** | Opt-in multimodal judgment with token budgets and deterministic-first fallback |
| Performance collectors and deterministic regression planner | Phase 2 | **Roadmap** | `gfxinfo` / memory collectors and `covers`-based scenario selection from diffs |
| MCP server for AI coding agents | Phase 3 | **Roadmap** | Expose `run_scenario`, `doctor`, and structured failure artifacts over Model Context Protocol |

## Custom keyboard (IME) testing

Verdict includes a first-class IME domain plugin (`verdict.domains.ime`) and a cross-platform `select_keyboard` action (see [ADR-0010](docs/adr/0010-keyboard-selection-capability.md) and [`docs/ime-selector-contract.md`](docs/ime-selector-contract.md)).

> **Caution:** Enable the target keyboard once before you run a scenario. On Android, run `adb shell ime enable com.example.keyboard/.ExampleImeService`. On iOS, enable the keyboard in **Settings > General > Keyboard > Keyboards**. Verdict selects an enabled keyboard; it does not enable a disabled keyboard.

```yaml
- action: tap
  selector:
    resource_id: text_field
- action: select_keyboard
  keyboard:
    android: com.example.keyboard/.ExampleImeService
    ios: Example Keyboard
  selector:
    resource_id: keyboard_view
- action: assert
  assertion: keyboard_visible
- action: type_keys
  text: teh
- action: trigger_autocorrect
- action: assert
  assertion: autocorrect_applied
  args:
    corrected: the
    original: teh
```

- On Android, `keyboard` takes the full IME service ID (`package/service`).
- On iOS, focus a text field first so the keyboard appears. Verdict long-presses the globe key, taps the keyboard label (for example `Example Keyboard`), and re-opens the picker to confirm selection.
- Built-in IME actions include `trigger_autocorrect`, `select_suggestion`, and `swipe_type`.
- Built-in IME assertions include `keyboard_visible`, `text_inserted`, `autocorrect_applied`, `suggestion_contains`, `ai_suggestion_visible`, `clipboard_suggestion_shown`, `clipboard_updated`, `theme_matches`, and `language_switched`.

## Android baseline and restore

`verdict baseline` records an Android phone's state for one package before a device test.

> **Caution:** Pass a private `--dir` folder (mode `700`, outside any Git repository, with no existing `baseline.json`). Keep exactly one unlocked physical Android phone connected on user `0`; emulators (`emulator-*`) are rejected by default unless you pass `--allow-emulator`.

```bash
verdict baseline com.example.app.debug --packages-prefix com.example.app --dir "$EVIDENCE" [--allow-emulator]
```

- Rejects `emulator-*` targets by default unless `--allow-emulator` is passed.
- Records installed package versions, the pulled pretest APK with its SHA-256, keyboard and display settings, and debuggable app data via `run-as` with per-file checksums.
- Switches to another enabled keyboard before backup so the IME process does not mutate files mid-copy. The fallback keyboard stays active until `select_keyboard` or `verdict restore` runs.
- Exit `0`: baseline saved. Exit `2`: `BLOCKED: <reason>` (preflight leaves the phone untouched; a backup failure after `am force-stop` restores the previous keyboard setting).

After the test, `verdict restore` returns the phone to the recorded state:

```bash
verdict restore com.example.app.debug --dir "$EVIDENCE" --result PASS [--allow-emulator]
```

- Pass `--result PASS`, `--result FAIL`, or `--result BLOCKED` (plus optional `--keep-backup` and `--allow-emulator`; emulators are rejected by default unless `--allow-emulator` was recorded at baseline or passed to `restore`).
- After `PASS`, Verdict keeps the tested APK installed. After `FAIL` or `BLOCKED`, Verdict restores the pretest APK without downgrading and uninstalls only packages that were absent at baseline.
- Restores debuggable app data, removes files created after baseline, restores display and keyboard settings, and prints a `| item | baseline | final | equal |` verification table.
- Exit `0`: state matches baseline and backups are removed (unless `--keep-backup` is set). Exit `1`: a difference remains and backups stay on disk. Exit `2`: `BLOCKED: <reason>`.

## Android device tests

Check that the host and a connected Android device are ready:

```bash
verdict doctor android
verdict doctor android --device SERIAL
verdict doctor android --device emulator-5554 --allow-emulator
```

- Checks Python 3.11 or later, the installed `uiautomator2` and `adbutils` versions, `adb version`, and the selected device from `adb devices`.
- With no `--device`, exactly one device must be listed. Use `--device SERIAL` when multiple devices are connected; the doctor validates only that serial.
- Emulator serials (`emulator-*`) fail unless `--allow-emulator` is supplied.
- Prints one `OK`, `WARN`, or `FAIL` status line per check, with a fix for each `FAIL`. Exit `0`: ready. Exit `2`: a required check failed.

## iOS device tests

Verdict runs iOS scenarios through an Appium 3 server with the XCUITest driver (see [ADR-0009](docs/adr/0009-ios-driver-appium-xcuitest.md)). Install the iOS extra first with `pip install "verdict-mobile[ios]"`.

For a physical iPhone, save your Apple signing capabilities in `~/.verdict/ios-capabilities.json` (a booted Simulator needs no signing file; omit `--capabilities-file` on Simulator):

```json
{
  "appium:xcodeOrgId": "TEAMID",
  "appium:xcodeSigningId": "Apple Development"
}
```

Check that your Mac and target device are ready:

```bash
verdict doctor ios --device UDID --appium-url http://127.0.0.1:4723 \
  --capabilities-file ~/.verdict/ios-capabilities.json
```

- Checks Xcode, `appium`, the `xcuitest` driver, the Appium server, `ffmpeg`, the USB-connected iPhone or booted Simulator, Developer Mode, WebDriverAgent (WDA) signing, and the `ios` extra.
- Pass the same `--capability` and `--capabilities-file` options that you pass to `verdict run` so `doctor ios` can validate `appium:xcodeOrgId`, `appium:xcodeConfigFile`, or `appium:usePreinstalledWDA`.
- Prints an `INFO` reminder to enable **Settings > Developer > Enable UI Automation** on the iPhone, because iOS does not expose that toggle over USB.
- Prints one status line per check (`OK`, `INFO`, `WARN`, or `FAIL`) with fix instructions. Exit `0`: ready (`WARN` does not fail). Exit `2`: a required check failed.

Run a scenario on iOS:

```bash
verdict run examples/ios_smoke.yaml --platform ios --device UDID \
  --capabilities-file ~/.verdict/ios-capabilities.json
```

- `--platform` defaults to `android`. Set `--platform ios` and pass the iPhone or Simulator UDID to `--device` (`-s`).
- `--appium-url` sets the Appium server URL (default `http://127.0.0.1:4723`).
- `--app BUNDLE_ID=PATH` (for example `--app com.example.app=/path/to/Example.app`) supplies an existing `.app` directory or `.ipa` archive on your Mac when a scenario uses `clear_data`. You may pass `--app` multiple times.
- `--capability KEY=VALUE` sets one Appium capability. Verdict parses `true`, `false`, `null`, integers (`8100`), JSON objects, and JSON arrays; floats (such as `17.4`) and known string keys (`platformVersion`, `xcodeOrgId`, `xcodeSigningId`, `udid`, `bundleId`, `updatedWDABundleId`, `xcodeConfigFile`, `webDriverAgentUrl`) stay strings. Non-finite values (`Infinity`, `NaN`) exit `2`.
- `--capabilities-file PATH` loads a JSON object of capabilities; `--capability` overrides keys from the file.
- `--app`, `--capability`, and `--capabilities-file` apply only to `--platform ios` and raise a usage error on Android.
- Exit `0`: `PASSED`. Exit `1`: `FAILED`. Exit `2`: `BLOCKED` (connection failure or missing `ios` extra). Exit `3`: `SKIPPED` (scenario `platforms` excludes `ios`).

## Development and contributing

Set up a local virtual environment and run the verification suite:

> **Caution:** Do not pass `--run-device` unless an approved test device is connected. Without `--run-device`, the test suite uses `FakeDeviceDriver` and blocks `adb` and `uiautomator2` connections automatically.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/mypy src
```

- Read [`CONTRIBUTING.md`](CONTRIBUTING.md) for development workflow and pull request guidelines.
- Read [`SECURITY.md`](SECURITY.md) to report security vulnerabilities privately.
- Released under the [MIT License](LICENSE).

## Support and sponsorship

Verdict is MIT-licensed open-source software. You can fund maintenance, mobile driver updates, and new releases on GitHub Sponsors or Buy Me a Coffee.

[![GitHub Sponsors](https://img.shields.io/badge/GitHub%20Sponsors-divydvd-EA4AAA?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/divydvd)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-%245-FFDD00?logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/divydwivedi)

| Tier | Price | Platform | What it supports |
| --- | --- | --- | --- |
| **Buy me a coffee** | `$5` one-time (`1` coffee) | [Buy Me a Coffee](https://buymeacoffee.com/divydwivedi) or [GitHub Sponsors](https://github.com/sponsors/divydvd) | One-time support for bug fixes, mobile driver updates, and documentation improvements. |
| **Community Supporter** | `$5 / month` | [GitHub Sponsors](https://github.com/sponsors/divydvd) | Monthly support for ongoing maintenance, CI checks, and new Android and iOS releases. |
| **Featured Backer** | `$15 / month` or `$15` (`3` coffees) | [GitHub Sponsors](https://github.com/sponsors/divydvd) or [Buy Me a Coffee](https://buymeacoffee.com/divydwivedi) | Name or GitHub handle listed in [Supporters](#supporters) below, plus priority triage on community bug reports. |

### Supporters

Featured Backers (`$15 / month` on [GitHub Sponsors](https://github.com/sponsors/divydvd) or `3` coffees on [Buy Me a Coffee](https://buymeacoffee.com/divydwivedi)) appear here. Become the first Featured Backer, and open an issue or add a note with the name or GitHub handle to list.
