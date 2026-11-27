"""Scoped popup rules and passive obstruction diagnostics."""

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from selenium.common.exceptions import ElementClickInterceptedException, StaleElementReferenceException, TimeoutException

from twitch_qa.base import BasePage, ScenarioError
from twitch_qa.reporting import capture_diagnostics

DETECT = """
const [surface, target] = arguments;
const selector = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]';
const visible = node => {
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
        r.top < innerHeight && r.left < innerWidth &&
        node.checkVisibility({opacityProperty: true, visibilityProperty: true});
};
const dialogs = [...document.querySelectorAll(selector)].filter(visible);
const video = [...document.querySelectorAll('video')].find(visible);
const r = (target || (surface === 'player' && video))?.getBoundingClientRect?.();
const x = r ? Math.max(0, r.left) / 2 + Math.min(innerWidth, r.right) / 2 : innerWidth / 2;
const y = r ? Math.max(0, r.top) / 2 + Math.min(innerHeight, r.bottom) / 2 :
    innerHeight * (surface === 'player' ? 0.25 : 0.07);
const hit = document.elementFromPoint(x, y);
let fixed = hit;
while (fixed && getComputedStyle(fixed).position !== 'fixed') fixed = fixed.parentElement;
const backdrop = fixed && getComputedStyle(fixed).position === 'fixed' && fixed.getBoundingClientRect();
const isBackdrop = backdrop && backdrop.left <= 0 && backdrop.top <= 0 &&
    backdrop.right >= innerWidth && backdrop.bottom >= innerHeight;
const overlays = [...document.querySelectorAll('[role="alert"], [role="status"]')].filter(visible);
if (!dialogs.length && isBackdrop && !fixed.contains(video) && !fixed.contains(target) &&
    !fixed.matches('body, html') && (!fixed.textContent.trim() || fixed.hasAttribute('data-overlay'))) dialogs.push(fixed);
for (const overlay of overlays) {
    if (!dialogs.some(node => node.contains(overlay))) dialogs.push(overlay);
}
return dialogs.map(node => {
    const buttons = [...node.querySelectorAll('button, [role="button"], a[href]')].filter(visible);
    const label = el => (el.getAttribute('aria-label') || el.innerText || '').trim();
    const heading = document.getElementById(node.getAttribute('aria-labelledby'));
    const title = heading && node.contains(heading) ? heading.textContent.trim() : null;
    const linkedBackdrop = isBackdrop && (fixed.contains(node) || fixed.parentElement === node.parentElement);
    return {element: node, dialog: node.matches(selector), title, label: label(node).slice(0, 1000), text: (node.innerText || '').trim().slice(0, 1000),
        buttons: buttons.map(label), controls: buttons, dom: node.outerHTML.slice(0, 6000),
        blocking: Boolean(hit && (node.contains(hit) || linkedBackdrop))};
});
"""


@dataclass(frozen=True)
class PopupRule:
    id: str
    surface: str
    actions: tuple[str, ...]
    matches: Callable[[dict], bool]
    verification: str
    wait_for_action: bool = False


BROWSE_ACTIONS = ("Continue on web", "\u7e7c\u7e8c\u4f7f\u7528\u7db2\u9801\u7248")
BROWSE_WEB_SHEET_LABEL = "\u5728\u884c\u52d5 App \u4e2d\u958b\u555f\u6216\u767b\u5165\u9078\u9805"
BROWSE_RULE = PopupRule(
    "browse_continue_on_web", "browse", BROWSE_ACTIONS,
    lambda popup: popup["dialog"] and (
        popup.get("label") == BROWSE_WEB_SHEET_LABEL or any(label in BROWSE_ACTIONS for label in popup["buttons"])
    ),
    "Continue on Web live verified; early sheet identification pending host verification",
    wait_for_action=True,
)


BROWSE_APP_RULE = PopupRule(
    "browse_app_continue_watching", "browse", ("\u7e7c\u7e8c\u89c0\u8cde",),
    lambda popup: popup["dialog"] and popup.get("title") == "\u4e0b\u8f09 Twitch App",
    "Dialog and action observed on Twitch; production handling pending host verification",
    wait_for_action=True,
)


BROWSE_SIGNUP_RULE = PopupRule(
    "browse_signup_continue_watching", "browse", ("\u7e7c\u7e8c\u89c0\u8cde",),
    lambda popup: popup["dialog"] and popup.get("title") ==
    "\u5efa\u7acb\u5e33\u865f\uff0c\u638c\u63e1\u5fc3\u611b\u5275\u4f5c\u8005\u7684\u52d5\u614b",
    "Dialog and action observed on Twitch; production handling pending host verification",
    wait_for_action=True,
)


BROWSE_LOGIN_RULE = PopupRule(
    "browse_login_continue_watching", "browse", ("\u7e7c\u7e8c\u89c0\u8cde",),
    lambda popup: popup["dialog"] and popup.get("title") ==
    "\u767b\u5165\u4ee5\u8ffd\u96a8\u4f60\u559c\u611b\u7684\u5275\u4f5c\u8005",
    "Browse dialog and guest action observed; handling pending host verification",
    wait_for_action=True,
)


def matching_action(rule, popup):
    matched = [control for label, control in zip(popup["buttons"], popup["controls"])
               if label in rule.actions]
    return matched[0] if len(matched) == 1 else None


class PopupHandler(BasePage):
    def __init__(self, driver, config, reporter=None, *, rules=(BROWSE_RULE, BROWSE_APP_RULE, BROWSE_SIGNUP_RULE, BROWSE_LOGIN_RULE)):
        super().__init__(driver, config, reporter)
        self.rules = rules
        self.attempted = set()
        self.observed = set()
        self.handled = False
        self.rejected = False
        self.scanned = False
        self.last_scan_blocking = None

    def report_observation(self, scope):
        if self.rejected:
            outcome = "Blocked"
        elif self.handled:
            outcome = "Handled"
        elif self.observed:
            outcome = "Observed"
        else:
            outcome = "Not Observed" if self.scanned else "Not Inspected"
        self.emit("popup_observation", outcome, scope=scope)

    def _details(self, popup, surface, category, context):
        details = {key: popup[key] for key in ("label", "text", "buttons", "blocking", "dom")}
        details["title"] = popup.get("title")
        details.update(context)
        details.update(surface=surface, category=category)
        return details

    def _fail(self, category, popup, surface, context, *, cause=None):
        self.rejected = True
        details = self._details(popup, surface, category, context)
        artifacts = capture_diagnostics(self.driver, self.reporter, f"popup-{self.reporter.sequence + 1}",
                                        details) if self.reporter else {}
        self.emit("popup_rejected", category, status="BLOCKED", artifacts=artifacts,
                  evidence_path=artifacts.get("screenshot"), **details)
        error = ScenarioError(category, f"{category} on {surface}: {popup['text']}", blocked=True)
        if cause is not None:
            raise error from cause
        raise error

    def scan(self, surface, deadline, expected_route, *, target=None, context=None):
        context = context or {}
        handled = False
        self.last_scan_blocking = None
        while True:
            pending = None
            popups = self.driver.execute_script(DETECT, surface, target)
            self.scanned = True
            self.last_scan_blocking = bool(self.last_scan_blocking or any(popup["blocking"] for popup in popups))
            for popup in popups:
                rule = next((rule for rule in self.rules
                             if rule.surface == surface and rule.matches(popup)), None)
                fingerprint = (surface, rule.id if rule else None, " ".join(popup["text"].split()),
                               tuple(popup["buttons"]))
                if (fingerprint, popup["blocking"]) not in self.observed:
                    self.observed.add((fingerprint, popup["blocking"]))
                    category = ("known" if rule else "unknown_blocking" if popup["blocking"] else "non_blocking")
                    self.emit("popup_detected", f"{category}: {popup['text']}", popup_id=rule.id if rule else None,
                              **self._details(popup, surface, category, context))
                if rule or popup["blocking"]:
                    pending = popup, rule, fingerprint
                    break
            if pending is None:
                return handled
            popup, rule, fingerprint = pending
            if monotonic() >= deadline:
                self._fail("POPUP_HANDLING_TIMEOUT", popup, surface, context)
            if rule is None:
                self._fail("BLOCKED_BY_POPUP", popup, surface, context)
            if fingerprint in self.attempted or len(self.attempted) >= self.config.popup_attempts:
                self._fail("POPUP_HANDLING_LIMIT", popup, surface, context)
            action = matching_action(rule, popup)
            if rule.wait_for_action and (action is None or not action.is_enabled() or not action.is_displayed()):
                def ready_action(driver):
                    candidates = [
                        item for item in driver.execute_script(DETECT, surface, target)
                        if rule.matches(item) and item["element"] == popup["element"]
                    ]
                    if len(candidates) != 1:
                        return None
                    candidate = candidates[0]
                    control = matching_action(rule, candidate)
                    if control is not None and control.is_enabled() and control.is_displayed():
                        return candidate, control
                    return None

                try:
                    popup, action = self.until(ready_action, f"Wait for {rule.id} action", deadline=deadline)
                except TimeoutException as error:
                    self._fail("POPUP_ACTION_UNAVAILABLE", popup, surface, context, cause=error)
            if action is None or not action.is_enabled() or not action.is_displayed():
                self._fail("POPUP_ACTION_UNAVAILABLE", popup, surface, context)
            self.attempted.add(fingerprint)
            try:
                action.click()
            except ElementClickInterceptedException as error:
                self._fail("POPUP_ACTION_UNAVAILABLE", popup, surface, context, cause=error)

            def dismissed(_):
                try:
                    return not popup["element"].is_displayed()
                except StaleElementReferenceException:
                    return True

            try:
                self.until(dismissed, f"Dismiss {rule.id}", deadline=deadline)
                self.until(lambda _: expected_route(), f"Verify route after {rule.id}", deadline=deadline)
            except TimeoutException as error:
                self._fail("POPUP_DISMISSAL_FAILED", popup, surface, context, cause=error)
            self.emit("popup_handled", f"Handled {rule.id}", popup_id=rule.id,
                      verification=rule.verification, surface=surface)
            self.handled = handled = True
