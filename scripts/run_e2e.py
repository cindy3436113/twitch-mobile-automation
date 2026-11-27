"""Run the live WAP-001 assessment and retain per-run evidence."""

import argparse
import logging
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

from twitch_qa.config import Config, PROFILES, create_run
from twitch_qa.dashboard import Dashboard
from twitch_qa.pytest_support import FrameworkRun
from twitch_qa.reporting import EventReporter, write_html


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="android-390")
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--chromedriver-path", type=Path)
    parser.add_argument("--chrome-binary", type=Path)
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--player-timeout", type=float, default=30)
    parser.add_argument("--sample-count", type=int, default=3)
    parser.add_argument("--sample-interval", type=float, default=1)
    parser.add_argument("--minimum-progress", type=float, default=1)
    parser.add_argument("--popup-attempts", type=int, default=5)
    parser.add_argument("--step-screenshots", action="store_true")
    parser.add_argument("--standard-logging", action="store_true")
    args = parser.parse_args()
    try:
        config = Config(profile=args.profile, headless=args.headless, driver_path=args.chromedriver_path,
                        chrome_binary=args.chrome_binary, timeout=args.timeout, player_timeout=args.player_timeout,
                        sample_count=args.sample_count, sample_interval=args.sample_interval,
                        minimum_progress=args.minimum_progress, popup_attempts=args.popup_attempts,
                        step_screenshots=args.step_screenshots)
    except ValueError as error:
        parser.error(str(error))

    try:
        directory = create_run(ROOT / "artifacts" / "e2e", run_id=args.run_id)
    except (ValueError, OSError) as error:
        parser.error(f"Could not create evidence directory: {error}")
    print(f"Run ID: {directory.name}\nEvidence: {directory}", flush=True)
    test_path = ROOT / "tests" / "e2e" / "test_twitch_stream.py"
    command = [
        str(test_path), "-c", str(ROOT / "pytest.ini"), "-s", "-p", "no:cacheprovider",
        "--live-wap", "-o", "junit_family=xunit1",
        "--junitxml", str(directory / "results.xml"),
        "--log-file", str(directory / "execution.log"), "--log-file-level=INFO",
    ]
    started = monotonic()
    with Dashboard(enabled=not args.standard_logging) as dashboard:
        logging_sink = logging.getLogger("twitch_qa.execution")
        try:
            with (directory / "execution.log").open("w", encoding="utf-8") as log:
                log.write(f"Run ID: {directory.name}\n")
        except OSError:
            logging_sink.warning("Could not initialize the execution log", exc_info=True)
            index = command.index("--log-file")
            del command[index:index + 4]
        if not dashboard.live:
            command.extend(["-v", "--tb=short", "-o", "log_cli=true", "--log-cli-level=INFO"])
        else:
            # Rich owns the terminal while pytest still writes JUnit and the execution log.
            command.extend(["-p", "no:terminal"])
        command.extend(["-o", "log_file_mode=a"])

        def log_event(event):
            logging_sink.info("%s %s %s", event["sequence_id"], event["event_type"], event["message"])

        reporter = EventReporter(directory, log_event, dashboard)
        try:
            reporter.emit("run_started", directory.name, status="RUNNING", live_wap=True)
            code = pytest.main(command, plugins=[FrameworkRun(config, reporter)])
            duration = monotonic() - started
            reporter.emit("run_completed", f"Pytest exit code: {int(code)}",
                          status="PASS" if code == 0 else "FAIL", exit_code=int(code))
        finally:
            reporter.close()
    try:
        write_html(directory)
    except Exception:
        logging.getLogger(__name__).warning("Could not write HTML report", exc_info=True)
    try:
        with (directory / "execution.log").open("a", encoding="utf-8") as log:
            log.write(f"Pytest exit code: {int(code)}\n")
    except OSError:
        logging.getLogger(__name__).warning("Could not append execution summary", exc_info=True)
    screenshot = directory / ("final_screenshot.png" if code == 0 else "failure_screenshot.png")
    result = "PASS" if code == 0 else "FAIL"
    print(f"Test result: {result} (pytest exit code {int(code)}) | Duration: {duration:.2f}s")
    print(f"Run ID: {directory.name}\nEvidence directory: {directory}")
    for label, path in (
        ("Screenshot", screenshot),
        ("Execution log", directory / "execution.log"),
        ("HTML report", directory / "report.html"),
    ):
        print(f"{label}: {path if path.is_file() else 'Unavailable'}", flush=True)
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
