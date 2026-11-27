"""Formal Twitch mobile assessment scenario."""

import pytest

from twitch_qa.pages import HomePage
from twitch_qa.reporting import capture_screenshot

CASE_ID = "WAP-001"
CASE_NAME = "Verify Twitch Mobile Search, Stream Selection and Playback"


@pytest.fixture
def opted_in_chrome(pytestconfig, request):
    if not pytestconfig.getoption("--live-wap"):
        pytest.skip("Use python scripts/run_e2e.py to execute the live assessment.")
    return request.getfixturevalue("chrome")


@pytest.mark.wap_case(CASE_ID, CASE_NAME)
@pytest.mark.framework_steps(6)
def test_wap_001(opted_in_chrome, framework_run, record_property):
    reporter = framework_run.reporter
    config = framework_run.config
    home = HomePage(opted_in_chrome, config, reporter)
    record_property("case_id", CASE_ID)
    record_property("case_name", CASE_NAME)

    with reporter.step("S1", "Go to Twitch"):
        home.open()
        if config.step_screenshots:
            capture_screenshot(opted_in_chrome, reporter, "home")
    with reporter.step("S2", "Open Search"):
        search = home.open_browse()
        if config.step_screenshots:
            capture_screenshot(opted_in_chrome, reporter, "browse")
    with reporter.step("S3", "Search StarCraft II"):
        search.search()
        assert search.on_results(), "Expected the StarCraft II search results page"
        if config.step_screenshots:
            capture_screenshot(opted_in_chrome, reporter, "search_results")
    with reporter.step("S4", "Scroll Down Twice"):
        search.scroll_twice()
        if config.step_screenshots:
            capture_screenshot(opted_in_chrome, reporter, "after_scroll")
    with reporter.step("S5", "Select One LIVE Streamer"):
        streamer = search.select()
        identity = streamer.verify_identity()
        assert streamer.selection.kind == "live"
        assert identity["channel"].casefold() == streamer.selection.streamer.casefold()
        if config.step_screenshots:
            capture_screenshot(opted_in_chrome, reporter, "streamer_identity")
    with reporter.step("S6", "Wait Until Loaded and Capture Screenshot"):
        try:
            playback = streamer.wait_for_video()
            assert len(playback["samples"]) == config.sample_count
            assert playback["progress"] >= config.minimum_progress
            screenshot = streamer.screenshot("final_screenshot")
            assert screenshot.is_file(), f"Missing final screenshot: {screenshot}"
        finally:
            streamer.popups.report_observation("streamer")
        reporter.emit("final_success", "Qualified LIVE playback and final screenshot verified",
                      evidence_path=screenshot.name, case_id=CASE_ID,
                      content_kind=streamer.selection.kind)
