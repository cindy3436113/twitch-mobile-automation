"""Page objects for the observed Twitch mobile navigation flow."""

from dataclasses import dataclass
import logging
import sys
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from twitch_qa.base import BasePage, ScenarioError
from twitch_qa.config import browser_metrics
from twitch_qa.player import VIDEO_PROBE, VideoPlayer, media_metadata
from twitch_qa.popups import PopupHandler
from twitch_qa.reporting import capture_screenshot
from twitch_qa.twitch_dom import DOM, QUERY, SCROLL_STATE, swipe, streamer_candidate, twitch_home_state

LOG = logging.getLogger(__name__)
HOME = "https://www.twitch.tv/"
BROWSE = 'a[href="/directory"]'
SEARCH = (By.CSS_SELECTOR, 'input[type="search"], input[role="searchbox"]')
HOSTS = {"m.twitch.tv", "www.twitch.tv", "twitch.tv"}
RESULTS = "button, a[href]"


def twitch_route(driver, path):
    url = urlsplit(driver.current_url)
    return url.scheme == "https" and url.hostname in HOSTS and url.path.rstrip("/").casefold() == path


class HomePage(BasePage):
    def open(self):
        self.emit("navigation_started", "Opening Twitch entry URL", initial_url=HOME)
        self.driver.get(HOME)

        def populated(driver):
            state = twitch_home_state(driver)
            return (twitch_route(driver, "") and state["mobileUA"] and state["contentPath"]
                    and abs(state["visualWidth"] - self.config.metrics["width"]) <= 2)

        self.until(populated, "Verify populated Twitch mobile homepage")
        metrics = browser_metrics(self.driver, self.config)
        self.emit("browser_metrics", "Twitch mobile homepage verified", initial_url=HOME, final_url=self.driver.current_url, **metrics)
        return metrics

    def open_browse(self):
        handler = PopupHandler(self.driver, self.config, self.reporter)
        deadline = monotonic() + self.config.timeout
        on_browse = lambda: twitch_route(self.driver, "/directory")

        def bottom_link():
            rows = self.driver.execute_script(DOM, BROWSE)
            link = max(rows, key=lambda row: row["bounds"][1], default=None)
            if link:
                handler.scan("navigation", deadline, lambda: twitch_route(self.driver, ""), target=link["element"])
                return link["element"]
            return None

        self.click(bottom_link, BROWSE, inspect_interception=lambda target: handler.scan(
            "navigation", deadline, lambda: twitch_route(self.driver, ""), target=target), deadline=deadline)

        try:
            self.until(lambda _: handler.scan("browse", deadline, on_browse),
                       "Observe optional Continue on Web prompt",
                       deadline=min(deadline, monotonic() + 3))
        except TimeoutException:
            # Browse can open directly without showing the app prompt.
            pass

        def browse_ready(_):
            handler.scan("browse", deadline, on_browse)
            return on_browse() and any(element.is_enabled() for element in self.visible(SEARCH))

        self.until(browse_ready, f"Browse route and search input {SEARCH}", deadline=deadline)
        handler.report_observation("navigation")
        return SearchPage(self.driver, self.config, self.reporter, popups=handler)


@dataclass(frozen=True)
class Selection:
    streamer: str
    kind: str
    path: str


class SearchPage(BasePage):
    def __init__(self, driver, config, reporter=None, *, popups=None):
        super().__init__(driver, config, reporter)
        self.popups = popups or PopupHandler(driver, config, reporter)

    def on_results(self):
        return twitch_route(self.driver, "/search") and parse_qs(urlsplit(self.driver.current_url).query).get("term") == [QUERY]

    def search(self):
        browse_route = lambda: twitch_route(self.driver, "/directory")
        deadline = monotonic() + self.config.timeout
        self.popups.scan("browse", deadline, browse_route)
        self.wait_visible(SEARCH)
        self.emit("search_keyword", QUERY, keyword=QUERY)
        field = self.input_text(SEARCH, QUERY)
        field.send_keys(Keys.ENTER)
        self.until(lambda _: self.on_results(), f"Verify search route and term {QUERY}")
        self.popups.report_observation("navigation")
        try:
            candidates = self.until(lambda _: self._candidates(), f"Find eligible {QUERY} cards")
        except TimeoutException as error:
            raise ScenarioError("SEARCH_RESULTS_UNAVAILABLE",
                                f"No eligible {QUERY} result cards were observed", blocked=True) from error
        self.emit("search_results", f"Observed {len(candidates)} eligible search results",
                  keyword=QUERY, url=self.driver.current_url,
                  candidates=[self._candidate_evidence(item) for item in candidates])

    def _candidates(self):
        return [item for row in self.driver.execute_script(DOM, RESULTS)
                if (item := streamer_candidate(row))]

    @staticmethod
    def _candidate_evidence(item):
        streamer, kind, path, row = item
        return {"streamer": streamer, "kind": kind, "path": path,
                "text": row.get("text"), "bounds": row.get("bounds")}

    def scroll_twice(self):
        def target(driver):
            rows = driver.execute_script(SCROLL_STATE)
            usable = [row for row in rows if row["maxTop"] > row["top"]
                      and row["bounds"][2] > 32 and row["bounds"][3] > 80]
            return max(usable, key=lambda row: (row["root"], row["bounds"][2] * row["bounds"][3]),
                       default=None)

        container = self.until(target, "Find usable search results scroll container")
        element = container["element"]
        container_evidence = {key: value for key, value in container.items() if key != "element"}

        def position(driver):
            return driver.execute_script(
                "return {top: arguments[0].scrollTop, max: arguments[0].scrollHeight - arguments[0].clientHeight}",
                element,
            )

        for index in (1, 2):
            observed = False
            before = position(self.driver)
            try:
                swipe(self.driver, container["bounds"])
                self.until(lambda driver: position(driver)["top"] > before["top"],
                           f"Observe positive displacement after swipe {index}",
                           deadline=monotonic() + self.config.swipe_timeout)
                observed = True
            except TimeoutException as error:
                raise ScenarioError("SCROLL_NO_DISPLACEMENT", f"Swipe {index} did not move within the scroll timeout") from error
            finally:
                # Preserve the swipe exception if obtaining diagnostics also fails.
                active_error = sys.exc_info()[1]
                try:
                    after = position(self.driver)
                    delta = after["top"] - before["top"]
                    self.emit("scroll_distance", f"Swipe {index}: {delta:g} CSS px",
                              index=index, container=container_evidence, before=before, after=after,
                              delta=delta, result="EFFECTIVE" if observed and delta > 0 else "INEFFECTIVE")
                except Exception:
                    if active_error is None:
                        raise
                    LOG.warning("Could not obtain swipe diagnostics", exc_info=True)
            if delta <= 0:
                raise ScenarioError("SCROLL_NO_DISPLACEMENT", f"Swipe {index} had no net positive displacement")
            if not self.on_results():
                raise ScenarioError("WRONG_SEARCH_URL", f"Left results after swipe {index}")

    def select(self):
        selected = None
        previous_candidates = None

        def actionable():
            nonlocal selected, previous_candidates
            candidates = sorted(self._candidates(), key=lambda item: (item[3]["bounds"][1], item[3]["bounds"][0]))
            evidence = [self._candidate_evidence(item) for item in candidates]
            if evidence != previous_candidates:
                self.emit("streamer_candidates", f"Observed {len(evidence)} candidate cards", candidates=evidence)
                previous_candidates = evidence
            for channel, kind, path, row in candidates:
                if kind != "live":
                    continue
                name = self.driver.execute_script(STREAMER_NAME_TARGET, row["element"], channel)
                if name and name.is_enabled():
                    selected = Selection(channel, kind, path)
                    self.emit("streamer_candidate_chosen", channel,
                              reason="First visible LIVE card with an actionable streamer name",
                              candidate=self._candidate_evidence((channel, kind, path, row)))
                    return name
            return None

        handler = PopupHandler(self.driver, self.config, self.reporter)
        deadline = monotonic() + self.config.timeout

        def acquire():
            handler.scan("results", deadline, self.on_results)
            if not self.on_results():
                raise ScenarioError("WRONG_SEARCH_URL", "Left search results before selecting a LIVE card")
            return actionable()

        try:
            self.click(acquire, f"streamer name on an eligible LIVE {QUERY} card",
                       inspect_interception=lambda target: handler.scan(
                           "results", deadline, self.on_results, target=target), deadline=deadline)
        except TimeoutException as error:
            raise ScenarioError("NO_LIVE_CANDIDATE",
                                f"No visible LIVE {QUERY} card had an actionable streamer name",
                                blocked=True) from error
        self.emit("streamer_selected", f"{selected.streamer} ({selected.kind})",
                  streamer=selected.streamer, content_kind=selected.kind, expected_path=selected.path,
                  expected_url=f"https://m.twitch.tv{selected.path}")
        return StreamerPage(self.driver, self.config, selected, self.reporter)


class StreamerPage(BasePage):
    def __init__(self, driver, config, selection, reporter=None):
        super().__init__(driver, config, reporter)
        self.selection = selection
        self.popups = PopupHandler(driver, config, reporter)
        self.identity = None
        self.playback = None

    def on_channel(self):
        return twitch_route(self.driver, self.selection.path)

    def _identity(self):
        return self.driver.execute_script(IDENTITY, self.selection.streamer, self.selection.kind)

    def verify_identity(self):
        deadline = monotonic() + self.config.timeout
        self.until(lambda _: self.on_channel(), f"Verify expected channel route {self.selection.path}",
                   deadline=deadline)

        def identify(_):
            self.popups.scan("identity", deadline, self.on_channel,
                             context={"streamer": self.selection.streamer,
                                      "player_state": media_metadata(self.driver.execute_script(VIDEO_PROBE))})
            if not self.on_channel():
                raise ScenarioError("WRONG_CHANNEL_URL", f"Expected channel {self.selection.path}")
            return self._identity()

        self.identity = self.until(identify, f"Verify visible streamer {self.selection.streamer}", deadline=deadline)
        self.emit("identity_verified", self.selection.streamer, url=self.driver.current_url, **self.identity)
        return self.identity

    def live_source(self, snapshot):
        return (snapshot.get("classification") or {}).get("decision", "UNKNOWN")

    def wait_for_video(self, source_probe=None):
        if not self.identity:
            raise ScenarioError("IDENTITY_UNVERIFIED", "Verify streamer identity before observing playback")
        if self.selection.kind != "live":
            deadline = monotonic() + self.config.timeout

            def ready(_):
                self.popups.scan("player", deadline, self.on_channel, context={"streamer": self.selection.streamer})
                return self.on_channel() and self.driver.execute_script("return document.readyState === 'complete'")

            self.until(ready, "Verify VOD page readiness", deadline=deadline)
            self.emit("video_state_changed", "VOD page loaded", player_state="VOD")
            return None
        self.playback = VideoPlayer(self.driver, self.config, self.reporter).wait_for_live(
            self.on_channel, self.selection.streamer, source_probe, popups=self.popups,
            channel_identity=self.identity)
        return self.playback

    def screenshot(self, name):
        if not self.identity or not self.on_channel():
            raise ScenarioError("INVALID_CAPTURE_TARGET", "Streamer identity or route could not be verified")
        if self.selection.kind == "live" and not self.playback:
            raise ScenarioError("PLAYBACK_UNVERIFIED", "Observe qualified LIVE playback before capture")
        surface = "player" if self.selection.kind == "live" else "identity"
        self.popups.scan(surface, monotonic() + self.config.poll, self.on_channel,
                         context={"streamer": self.selection.streamer, "player_state": self.playback})
        if not self.on_channel():
            raise ScenarioError("INVALID_CAPTURE_TARGET", "Streamer route changed before capture")
        current_identity = self._identity()
        if not current_identity or current_identity["channel"].casefold() != self.selection.streamer.casefold():
            raise ScenarioError("INVALID_CAPTURE_TARGET", "Streamer identity could not be reverified before capture")
        self.emit("identity_reverified", self.selection.streamer, url=self.driver.current_url, **current_identity)
        if self.selection.kind == "live":
            observed = self.driver.execute_script(VIDEO_PROBE, self.selection.streamer)
            classification = self.live_source(observed)
            verification = {"url": self.driver.current_url, "streamer": self.selection.streamer,
                            "player_state": media_metadata(observed), "classification": classification}
            if (not observed["element"] or not observed["document_ready"] or observed["error"] or observed["loading"]
                    or observed["ready_state"] < 3 or observed["paused"] or observed["ended"] or observed["seeking"]
                    or (self.playback.get("video_element_id") is not None
                        and verification["player_state"]["video_element_id"] != self.playback["video_element_id"])
                    or observed["source_url"] != self.playback["source_url"]
                    or observed["time"] < self.playback["time"] or classification != "LIVE"):
                self.emit("final_screenshot_verification", "Video readiness changed before capture",
                          status="FAIL", **verification)
                raise ScenarioError("INVALID_CAPTURE_TARGET", "Video readiness changed before capture")
        if not self.on_channel():
            raise ScenarioError("INVALID_CAPTURE_TARGET", "Streamer route changed during capture checks")
        if self.reporter is None:
            raise ValueError("Screenshot capture requires a run reporter")
        if self.selection.kind == "live":
            self.emit("final_screenshot_verification", "Streamer and LIVE player verified before capture",
                      status="PASS", **verification)
        else:
            self.emit("final_screenshot_verification", "VOD author and route verified before capture",
                      status="PASS", url=self.driver.current_url, streamer=self.selection.streamer,
                      classification="VOD")
        return capture_screenshot(self.driver, self.reporter, name)


STREAMER_NAME_TARGET = r"""
const [card, channel] = arguments;
const name = channel.toLowerCase();
for (const node of [...card.querySelectorAll('*')].reverse()) {
    if (node.innerText?.trim().toLowerCase() !== name ||
        !node.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const rect = node.getClientRects()[0];
    if (!rect) continue;
    const left = Math.max(0, rect.left), top = Math.max(0, rect.top);
    const right = Math.min(innerWidth, rect.right), bottom = Math.min(innerHeight, rect.bottom);
    if (right > left && bottom > top &&
        node.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2))) return node;
}
return null;
"""


IDENTITY = r"""
const [handle, kind] = arguments;
const channel = handle.toLowerCase();
const visible = node => {
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight / 2 &&
        r.right > 0 && r.left < innerWidth &&
        node.checkVisibility({opacityProperty: true, visibilityProperty: true});
};
const name = [...document.querySelectorAll('h1,h2,h3,[role="heading"],a,button,span,div')]
    .find(node => visible(node) && node.innerText?.trim().toLowerCase() === channel);
if (name) return {channel: name.innerText.trim(), source: 'visible text'};
if (kind === 'vod') {
    const author = [...document.querySelectorAll('a[href]')].find(node => visible(node) &&
        node.origin === location.origin && ['/' + channel, '/' + channel + '/home'].includes(node.pathname.toLowerCase()));
    return author ? {channel: handle, source: 'VOD author link'} : null;
}
const labels = [
    'open ' + channel + ' channel metadata',
    "open " + channel + "'s channel metadata",
    'open ' + channel + '\u2019s channel metadata',
    '\u958b\u555f ' + channel + ' \u7684\u983b\u9053\u4e2d\u7e7c\u8cc7\u6599'
];
const control = [...document.querySelectorAll('button[aria-label]')].find(node =>
    visible(node) && labels.includes(node.getAttribute('aria-label').toLowerCase()));
return control ? {channel: handle, source: 'channel metadata label'} : null;
"""
