# Twitch Mobile Automation

## Project Overview

WAP-001 automates Twitch mobile web search, live stream selection, and screenshot capture using Selenium and pytest. Chrome runs with mobile emulation and a visible window by default.

## Test Scenario

1. Open the Twitch mobile website.
2. Open Search through the mobile Browse UI.
3. Search for StarCraft II.
4. Swipe down twice and verify both displacements.
5. Click the streamer name on the first actionable LIVE card in the viewport. Related StarCraft LIVE cards returned by the search are eligible. Verify the selected channel and URL.
6. Wait for the streamer page and verified LIVE playback, then capture a screenshot.

## Requirements

Python 3.10 or newer, Google Chrome, and network access to Twitch. Selenium Manager resolves ChromeDriver by default. An existing compatible driver can be passed with `--chromedriver-path`.

## Installation

From the repository root on Windows:

```text
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## How to Run

```text
.\.venv\Scripts\python.exe scripts\run_e2e.py
```

With an activated environment, use `python scripts/run_e2e.py`. Run in an interactive terminal to see the Rich dashboard with the current step, timing, playback evidence, and outcome. Use `--standard-logging` for plain output or `--help` to list runner options. The process returns pytest's exit code.

## Project Structure

```text
scripts/run_e2e.py             Formal test launcher
tests/conftest.py              Pytest fixture registration
tests/e2e/test_twitch_stream.py WAP-001
twitch_qa/                    Driver, pages, waits, popup rules, player and reports
docs/assets/                  Actual execution GIF location
results/final_run/            Selected submission evidence location
```

## Framework Design

The driver fixture owns Chrome startup and cleanup. WAP-001 calls the Home, Search, and Streamer page objects. Shared explicit waits coordinate Selenium actions. Structured events feed the live terminal dashboard, execution log, and HTML report.

## Popup Handling

Scoped rules handle recognized navigation prompts and verify that the expected page is usable after dismissal. Unknown blocking popups generate diagnostic evidence and stop the affected run. Popup checks remain active during playback waits.

## LIVE Playback Verification

The test requires the selected identity and URL, positive LIVE evidence, a visible video with `readyState >= 3`, and three qualified samples on the same video approximately one second apart. Playback must advance at least one second within the 30-second window. Identity and player readiness are checked again before capture.

## Test Results and Output Location

Each run creates `artifacts/e2e/<run_id>/` and prints the result, duration, run ID, and evidence paths.

| File | Contents |
| --- | --- |
| `execution.log` | Execution and step log |
| `final_screenshot.png` | Successful final capture |
| `failure_screenshot.png` | Failure capture when Chrome is available |
| `report.html` | HTML summary with a relative reference to the run screenshot |
| `results.xml` | pytest JUnit result |
| `events.jsonl` | Structured timeline used by reporting |
| Diagnostic files | Failure details, including popup evidence when applicable |

Open `results/final_run/report.html` once the selected final run evidence has been added. Keep the screenshot beside the HTML report so the relative reference resolves. The directory is reserved for one run.

## Actual Execution GIF

The recording location is [docs/assets/demo.gif](docs/assets/demo.gif). Add the real Windows execution recording there when it is available.

## Known Limitations

- Twitch wording, live channel inventory, and playback conditions vary. A run can be blocked when the viewport after both swipes has no actionable LIVE card.
- Streamer content warnings were not observed on the live site. Streamer popup mechanics were checked in simulation.
- Advertisement and offline detection remain unverified on the live site.
- Early identification of the Open in App prompt has unit coverage and awaits live verification.
