"""Shared Selenium actions and bounded waits."""

from time import monotonic

from selenium.common.exceptions import (
    ElementClickInterceptedException, StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.support.ui import WebDriverWait


class ScenarioError(Exception):
    def __init__(self, category, message, *, blocked=False):
        super().__init__(message)
        self.category = category
        self.blocked = blocked


def failure_category(error):
    if isinstance(error, ScenarioError):
        return error.category
    if isinstance(error, TimeoutException):
        return "TIMEOUT"
    if isinstance(error, AssertionError):
        return "ASSERTION_FAILED"
    return type(error).__name__


class BasePage:
    def __init__(self, driver, config, reporter=None):
        self.driver = driver
        self.config = config
        self.reporter = reporter

    def emit(self, *args, **kwargs):
        if self.reporter:
            self.reporter.emit(*args, **kwargs)

    def until(self, condition, action, *, deadline=None):
        end = monotonic() + self.config.timeout if deadline is None else deadline
        remaining = end - monotonic()
        if remaining <= 0:
            raise TimeoutException(f"{action}: deadline exhausted")
        try:
            return WebDriverWait(
                self.driver, remaining, poll_frequency=min(self.config.poll, remaining),
                ignored_exceptions=(StaleElementReferenceException,),
            ).until(lambda driver: monotonic() < end and condition(driver), message=action)
        except TimeoutException as error:
            raise TimeoutException(f"{action} (budget {remaining:.2f}s): {error.msg}") from error

    def visible(self, locator):
        return [element for element in self.driver.find_elements(*locator) if element.is_displayed()]

    def wait_visible(self, locator):
        return self.until(lambda _: next(iter(self.visible(locator)), None), f"Wait for visible {locator}")

    def click(self, acquire, description, *, inspect_interception=None, deadline=None):
        def attempt(_):
            element = acquire()
            if not element or not element.is_enabled():
                return False
            try:
                element.click()
            except ElementClickInterceptedException:
                if inspect_interception and inspect_interception(element):
                    return False
                raise
            return True

        return self.until(attempt, f"Click {description}", deadline=deadline)

    def input_text(self, locator, text):
        def enter(_):
            elements = self.visible(locator)
            element = next((item for item in elements if item.is_enabled()), None)
            if element is None:
                return False
            element.clear()
            element.send_keys(text)
            if element.get_property("value") != text:
                raise AssertionError(f"Input value mismatch for {locator}")
            return element

        return self.until(enter, f"Enter text into {locator}")
