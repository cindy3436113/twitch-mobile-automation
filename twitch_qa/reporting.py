"""Ordered run events, browser evidence, and an offline HTML report."""

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from twitch_qa.base import ScenarioError, failure_category

LOG = logging.getLogger(__name__)


class EventReporter:
    def __init__(self, directory, *sinks):
        self.directory = Path(directory)
        self.run_id = self.directory.name
        self.sinks = sinks
        self.sequence = 0
        self.started = monotonic()
        self.test_id = None
        self.step_id = None
        self.step_name = None
        self.stream = None
        try:
            self.stream = (self.directory / "events.jsonl").open("a", encoding="utf-8")
        except OSError:
            LOG.warning("Could not open JSONL monitoring output", exc_info=True)

    def emit(self, event_type, message, *, status=None, duration=None, evidence_path=None, **metadata):
        self.sequence += 1
        event = dict(run_id=self.run_id, timestamp=datetime.now(timezone.utc).isoformat(),
                     test_id=self.test_id, step_id=self.step_id, step_name=self.step_name,
                     status=status, duration=duration, message=message, evidence_path=evidence_path,
                     event_type=event_type, sequence_id=self.sequence,
                     elapsed=monotonic() - self.started, metadata=metadata)
        if self.stream is not None:
            self._safe(self._persist, event)
        for sink in self.sinks:
            self._safe(sink, event)
        return event

    def _persist(self, event):
        self.stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        self.stream.flush()

    @staticmethod
    def _safe(action, *args):
        try:
            action(*args)
        except Exception:
            LOG.warning("Monitoring output failed", exc_info=True)

    @contextmanager
    def step(self, step_id, name):
        self.step_id, self.step_name = step_id, name
        began = monotonic()
        self.emit("step_started", name, status="RUNNING")
        try:
            yield
        except Exception as error:
            status = "BLOCKED" if isinstance(error, ScenarioError) and error.blocked else "FAIL"
            self.emit("step_failed", str(error), status=status, duration=monotonic() - began,
                      failure_category=failure_category(error))
            raise
        else:
            self.emit("step_completed", name, status="PASS", duration=monotonic() - began)
        finally:
            self.step_id = self.step_name = None

    def close(self):
        if self.stream is not None:
            self._safe(self.stream.close)


def capture_screenshot(driver, reporter, name):
    path = reporter.directory / f"{name}.png"
    if not driver.save_screenshot(str(path)):
        raise OSError(f"Could not save {path.name}")
    data = path.read_bytes()
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or data[-12:] != bytes.fromhex("0000000049454e44ae426082"):
        raise ValueError(f"Invalid PNG: {path.name}")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if min(width, height) <= 0:
        raise ValueError(f"Invalid screenshot dimensions: {path.name}")
    reporter.emit("screenshot_captured", name, evidence_path=path.name, width=width, height=height)
    return path


def capture_diagnostics(driver, reporter, name, details, *, include_page_dom=False):
    """Collect each artifact independently before browser teardown."""
    artifacts = {}
    try:
        artifacts["screenshot"] = capture_screenshot(driver, reporter, name).name
    except Exception:
        LOG.warning("Could not capture diagnostic screenshot", exc_info=True)
    try:
        snapshot = {"url": driver.current_url, **details}
        if include_page_dom:
            try:
                snapshot["dom"] = driver.execute_script("""
                    const selectors = 'title, video, [role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open], [aria-busy="true"], button[aria-label]';
                    return [...document.querySelectorAll(selectors)].slice(0, 60)
                        .map(node => node.outerHTML.slice(0, 1500));
                """)
                from twitch_qa.player import VIDEO_PROBE, media_metadata
                snapshot["player_state"] = media_metadata(driver.execute_script(VIDEO_PROBE))
            except Exception:
                LOG.warning("Could not capture page details", exc_info=True)
        path = reporter.directory / f"{name}.json"
        path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        artifacts["dom_snapshot"] = path.name
    except Exception:
        LOG.warning("Could not capture diagnostic JSON", exc_info=True)
    return artifacts


def replay(directory):
    path = directory / "events.jsonl"
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.endswith("\n")]


def write_html(directory):
    events = replay(directory)
    tests = [event for event in events if event["event_type"] == "test_completed"]
    successes = [event for event in events if event["event_type"] == "screenshot_captured"
                 and (event["message"].endswith("-final") or event["message"] == "final_screenshot")]
    image = ""
    if successes:
        src = escape(quote(successes[-1]["evidence_path"]), quote=True)
        image = f'<h2>Final screenshot</h2><img src="{src}" alt="Final browser screenshot" width="300">'
    rows = []
    for event in events:
        artifact = event["evidence_path"]
        link = f'<a href="{escape(quote(artifact), quote=True)}">Evidence</a>' if artifact else ""
        columns = [event["test_id"], event["step_name"], event["event_type"], event["status"],
                   f'{event["elapsed"]:.2f}', event["duration"], event["message"],
                   json.dumps(event["metadata"], ensure_ascii=False)]
        rows.append("<tr>" + "".join(f"<td>{escape(str(value if value is not None else ''))}</td>"
                                    for value in columns) + f"<td>{link}</td></tr>")
    counts = ", ".join(f"{status} {sum(event['status'] == status for event in tests)}"
                       for status in ("PASS", "FAIL", "BLOCKED", "SKIPPED"))
    complete = bool(events and events[-1]["event_type"] == "run_completed")
    summary = f"{counts} | {'Run complete' if complete else 'Run incomplete'}"
    output = directory / "report.html"
    output.write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Framework verification</title>'
        '<style>body{font:15px system-ui;margin:2rem}table{border-collapse:collapse}'
        'th,td{padding:.45rem;border:1px solid #ccc;text-align:left}</style>'
        f'<h1>Framework verification</h1><p>{escape(directory.name)} | {escape(summary)}</p>{image}'
        '<h2>Step results and evidence</h2><table><thead><tr><th>Test</th><th>Step</th><th>Event</th>'
        '<th>Status</th><th>Elapsed (s)</th><th>Duration (s)</th><th>Message</th><th>Details</th>'
        f'<th>Artifact</th></tr></thead><tbody>{"".join(rows)}</tbody></table></html>',
        encoding="utf-8",
    )
    return output
