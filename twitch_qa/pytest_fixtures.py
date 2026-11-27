"""Fixtures for framework verification."""

import logging

import pytest

from twitch_qa.config import Config, browser_metrics, create_run, start_chrome
from twitch_qa.pytest_support import FrameworkRun
from twitch_qa.reporting import EventReporter, capture_diagnostics

LOG = logging.getLogger(__name__)


@pytest.fixture(scope="session")
def framework_run(pytestconfig, tmp_path_factory):
    plugin = next((plugin for plugin in pytestconfig.pluginmanager.get_plugins()
                   if isinstance(plugin, FrameworkRun)), None)
    if plugin:
        yield plugin
        return
    directory = create_run(tmp_path_factory.mktemp("framework"))
    reporter = EventReporter(directory)
    try:
        yield FrameworkRun(Config(), reporter)
    finally:
        reporter.close()


@pytest.fixture
def framework_config(framework_run):
    return framework_run.config


@pytest.fixture
def chrome(request, framework_run, framework_config):
    driver = start_chrome(framework_config)
    request.node._framework_driver = driver
    try:
        try:
            capabilities = driver.capabilities
            chrome = capabilities.get("chrome") or {}
            framework_run.reporter.emit("browser_metrics", "Chrome mobile session started",
                                        chrome_version=capabilities.get("browserVersion"),
                                        chromedriver_version=chrome.get("chromedriverVersion"),
                                        **browser_metrics(driver, framework_config))
        except Exception as error:
            capture_diagnostics(driver, framework_run.reporter, "browser-setup-failure",
                                {"error": str(error)})
            raise
        yield driver
    finally:
        try:
            driver.quit()
            framework_run.reporter.emit("driver_closed", "Chrome quit completed")
        except Exception:
            LOG.warning("Chrome cleanup failed", exc_info=True)
        finally:
            request.node._framework_driver = None
