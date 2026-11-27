"""Render actual framework events with Rich or standard logging."""

from collections import Counter
import logging

from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text


class Dashboard:
    def __init__(self, *, enabled=True, console=None):
        self.console = console or Console(stderr=True)
        self.live = Live(console=self.console, auto_refresh=False, transient=False,
                         redirect_stdout=False, redirect_stderr=False) if enabled and self.console.is_terminal else None
        self.fields = {}
        self.steps = {}
        self.total = None
        self.collected = self.selected = None
        self.results = {}
        self.test_started = None
        self.fields["Overall Run Result"] = "PENDING"

    def __enter__(self):
        if self.live:
            try:
                self.live.start()
            except Exception:
                logging.getLogger(__name__).warning("Could not start Rich; using logging", exc_info=True)
                self.live = None
        return self

    def __exit__(self, *_):
        if self.live:
            try:
                self.live.stop()
            except Exception:
                logging.getLogger(__name__).warning("Could not stop Rich", exc_info=True)

    def __call__(self, event):
        kind = event["event_type"]
        if not self.live:
            return
        details = event["metadata"]
        if kind == "collection_completed":
            self.collected, self.selected = details["collected"], details["selected"]
        if kind == "test_started":
            run_result = self.fields["Overall Run Result"]
            self.fields.clear()
            self.fields["Overall Run Result"] = run_result
            if details.get("case_id"):
                self.fields["Test Case ID"] = details["case_id"]
                self.fields["Test Case Name"] = details["case_name"]
            self.fields["Actual Test Result"] = "RUNNING"
            self.fields["Actual Failure Reason"] = "None"
            self.test_started = event["elapsed"]
            self.steps.clear()
            total = event["metadata"].get("total_steps")
            self.fields["Current Test Step Progress"] = f"0 / {total}" if total else "Pending"
            self.total = total
        self.fields.update({"Run ID": event["run_id"], "Overall Run Elapsed Time": f'{event["elapsed"]:.2f}s'})
        if kind != "player_observation":
            self.fields["Latest log"] = event["message"]
        if event["test_id"]:
            self.fields["Current Test Name"] = event["test_id"].rsplit("::", 1)[-1]
            self.fields["Current Test Elapsed Time"] = f'{event["elapsed"] - self.test_started:.2f}s'
        elif kind == "run_completed":
            self.fields["Current Test Name"] = "None (run complete)"
        if kind in {"run_started", "run_completed"}:
            self.fields["Overall Run Result"] = event["status"]
        if kind == "test_completed":
            self.results[event["test_id"]] = event["status"]
            self.fields["Actual Test Result"] = event["status"]
            self.fields["Actual Failure Reason"] = event["message"] if event["status"] in {"FAIL", "BLOCKED"} else "None"
        counts = Counter(self.results.values())
        self.fields["Total Collected Tests"] = self.collected if self.collected is not None else "Pending"
        self.fields["Completed Tests"] = len(self.results)
        self.fields["Passed Tests"] = counts["PASS"]
        self.fields["Failed Tests"] = counts["FAIL"] + counts["BLOCKED"]
        self.fields["Skipped Tests"] = counts["SKIPPED"]
        self.fields["Test Suite Progress"] = f"{len(self.results)} / {self.selected}" if self.selected is not None else "Pending"
        if event["step_id"] and kind.startswith("step_"):
            self.steps[event["step_id"]] = event["status"]
            self.fields["Current step"] = event["step_name"]
            self.fields["Step status"] = event["status"]
            self.fields["Step duration"] = (f'{event["duration"]:.2f}s'
                                            if event["duration"] is not None else "Running")
            done = sum(status in {"PASS", "FAIL", "BLOCKED", "SKIPPED"} for status in self.steps.values())
            self.fields["Current Test Step Progress"] = f"{done} / {self.total}" if self.total else f"{done} completed"
        labels = {"streamer_selected": "Selected streamer", "search_keyword": "Search Keyword",
                  "popup_detected": "Popup", "popup_handled": "Popup", "video_state_changed": "Video state",
                  "playback_sample": "Playback progress"}
        if kind in labels:
            self.fields[labels[kind]] = event["message"]
        if kind == "scroll_distance":
            self.fields[f"Scroll {details['index']} Distance"] = event["message"]
        if kind in {"popup_detected", "popup_handled", "popup_rejected", "popup_observation"}:
            surface = details.get("surface")
            scope = details.get("scope")
            if scope == "navigation" or surface in {"browse", "navigation"}:
                self.fields["Navigation Popup"] = event["message"]
            elif scope == "streamer" or surface in {"identity", "player"}:
                self.fields["Streamer Page Popup"] = event["message"]
        if kind in {"player_observation", "player_terminal_observation"} and "ready_state" in details:
            ready_state = details["ready_state"]
            self.fields["Video readyState"] = ready_state if ready_state is not None else "Unavailable"
            if details.get("observed_at"):
                self.fields["Player observed at"] = details["observed_at"]
        elif kind in {"video_state_changed", "playback_sample"} and details.get("ready_state") is not None:
            self.fields["Video readyState"] = details["ready_state"]
        if kind in {"player_observation", "player_terminal_observation", "playback_sample"}:
            if "qualified_sample_count" in details:
                self.fields["Qualified LIVE Samples"] = details["qualified_sample_count"]
        if kind == "final_screenshot_verification":
            self.fields["Final Screenshot Verification"] = event["message"]
        if kind == "screenshot_captured":
            self.fields["Screenshot"] = event["evidence_path"]
        if kind == "expected_behavior":
            self.fields["Expected Behavior"] = event["message"]
            self.fields["Expected Exception"] = details.get("expected_exception") or "None"
        if kind in {"popup_rejected", "expected_failure_observed", "behavior_observed"}:
            self.fields["Observed Behavior"] = event["message"]
        if kind in {"step_failed", "test_failure"}:
            self.fields["Actual Failure Reason"] = event["message"]
        table = Table(title="Twitch QA")
        table.add_column("Field")
        table.add_column("Observed value")
        for key, value in self.fields.items():
            table.add_row(key, Text(str(value)))
        self.live.update(table, refresh=True)
