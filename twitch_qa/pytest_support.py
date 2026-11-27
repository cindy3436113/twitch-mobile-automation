"""pytest lifecycle reporting for a framework verification run."""

from time import monotonic

import pytest

from twitch_qa.base import ScenarioError, failure_category
from twitch_qa.reporting import capture_diagnostics


class FrameworkRun:
    def __init__(self, config, reporter):
        self.config = config
        self.reporter = reporter
        self.outcome = None
        self.started = 0
        self.deselected = 0

    def pytest_deselected(self, items):
        self.deselected += len(items)

    def pytest_collection_finish(self, session):
        self.reporter.emit("collection_completed", "Collection completed",
                           collected=len(session.items) + self.deselected,
                           selected=len(session.items), deselected=self.deselected)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item):
        self.reporter.test_id = item.nodeid
        self.outcome = None
        self.started = monotonic()
        planned = item.get_closest_marker("framework_steps")
        case = item.get_closest_marker("wap_case")
        self.reporter.emit("test_started", item.name, status="RUNNING",
                           total_steps=planned.args[0] if planned else None,
                           **({"case_id": case.args[0], "case_name": case.args[1]} if case else {}))
        try:
            return (yield)
        finally:
            status, message = self.outcome or ("FAIL", "No pytest outcome recorded")
            self.reporter.emit("test_completed", message, status=status, duration=monotonic() - self.started,
                               **({"case_id": case.args[0]} if case else {}))
            self.reporter.test_id = None

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if report.failed:
            error = call.excinfo.value if call.excinfo else None
            category = failure_category(error) if error is not None else "PYTEST_FAILURE"
            status = "BLOCKED" if isinstance(error, ScenarioError) and error.blocked else "FAIL"
            if self.outcome is None or self.outcome[0] not in {"FAIL", "BLOCKED"}:
                self.outcome = (status, f"{category}: {error}")
            driver = getattr(item, "_framework_driver", None)
            artifacts = {}
            if driver is not None and report.when != "teardown":
                artifacts = capture_diagnostics(
                    driver, self.reporter, "failure_screenshot" if item.get_closest_marker("wap_case")
                    else f"failure-{self.reporter.sequence}",
                    {"test_id": item.nodeid, "phase": report.when, "category": category, "message": str(error)},
                    include_page_dom=bool(item.get_closest_marker("wap_case")),
                )
            self.reporter.emit("test_failure", f"{category}: {error}", status=status,
                               evidence_path=artifacts.get("screenshot"), artifacts=artifacts)
        elif report.skipped and (self.outcome is None or self.outcome[0] == "PASS"):
            self.outcome = ("SKIPPED", str(report.longrepr))
        elif report.when == "call" and report.passed:
            self.outcome = ("PASS", item.name)
        return report
