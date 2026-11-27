"""Bounded playback observation with explicit media classification."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

from twitch_qa.base import BasePage, ScenarioError
from twitch_qa.popups import PopupHandler

VIDEO_PROBE = r"""
const videos = [...document.querySelectorAll('video')];
const isVisible = node => {
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
        r.right > 0 && r.left < innerWidth &&
        node.checkVisibility({opacityProperty: true, visibilityProperty: true});
};
const visibleVideos = videos.filter(isVisible);
const video = visibleVideos[0];
const handle = arguments[0]?.toLowerCase();
const signal = (source, status, value, present) => ({source, status, value, present});
const absent = source => signal(source, 'not_observed', null, null);
const duration = video?.duration;
const infinite = duration === Infinity;
const safeLocation = value => {
    if (!value || typeof value !== 'string') return value ?? null;
    if (/^(?:data|blob):/i.test(value)) return value.split(':')[0] + ':<redacted>';
    return value.split(/[?#]/, 1)[0];
};
const buttons = handle ? [...document.querySelectorAll('button[aria-label]')].filter(node => {
    const label = node.getAttribute('aria-label').toLowerCase();
    const name = label.split(' ').includes(handle) || label.includes(handle + "'s") ||
        label.includes(handle + '\u2019s');
    return name && /(?:channel metadata|\u983b\u9053\u4e2d\u7e7c\u8cc7\u6599)/i.test(label);
}) : [];
const separatedUptime = /\blive\b[\s\S]*\d+:\d+/i;
// The mobile metadata button can concatenate sibling text without a separator.
const joinedUptime = /\d+:[0-5]\d:[0-5]\dLive\s*\u5be6\u6cc1\u5df2\u9032\u884c\s+\d+:[0-5]\d:[0-5]\d\s*$/i;
const contraryContext = /(?:^|[^a-z])(?:not\s+live|offline|vod|advertisement)\b/i;
const texts = buttons.map(node => node.textContent);
const hasText = texts.some(text => text.trim().length > 0);
const matches = texts.some(text => {
    const trimmed = text.trimStart();
    const context = trimmed.toLowerCase().startsWith(handle) ? trimmed.slice(handle.length) : trimmed;
    return !contraryContext.test(context) && (separatedUptime.test(text) || joinedUptime.test(text));
});
const classification = handle ? {
    decision: matches && infinite ? 'LIVE' : 'UNKNOWN',
    rejected_conditions: [
        ...(!buttons.length ? ['channel_metadata_missing'] : !matches ? ['live_uptime_text_no_match'] : []),
        ...(!video ? ['visible_video_missing'] : !infinite ? ['selected_video_duration_not_infinite'] : []),
    ],
    evidence: {
        metadata: signal('matching button[aria-label]', buttons.length ? 'observed' : 'missing',
            buttons.map(node => node.getAttribute('aria-label')), Boolean(buttons.length)),
        stream_duration_text: signal('matching button.textContent', hasText ? 'observed' : 'missing',
            texts.map(text => text.slice(0, 500)), hasText),
        live_indicator: signal('scoped LIVE and uptime parser', hasText ? 'observed' : 'missing',
            hasText ? matches : null, hasText),
        duration_infinite: signal('selected video.duration', video ? 'observed' : 'missing',
            video ? infinite : null, Boolean(video)),
        advertisement_indicator: absent('no verified Twitch advertisement probe'),
        offline_indicator: absent('no verified Twitch offline probe'),
        vod_indicator: signal('location.pathname', 'observed', /^\/videos\//.test(location.pathname), true),
    },
} : null;
return {
    document_ready: document.readyState === 'complete',
    element: video || null,
    video_elements: videos,
    video_element_count: videos.length,
    visible_video_count: visibleVideos.length,
    selected_video_index: video ? videos.indexOf(video) : null,
    video_visible: Boolean(video),
    ready_state: video?.readyState ?? null,
    time: video?.currentTime ?? null,
    duration: infinite ? 'Infinity' : Number.isFinite(duration) ? duration : null,
    source_url: video?.currentSrc || null,
    current_src: safeLocation(video?.currentSrc),
    src_attribute: safeLocation(video?.getAttribute('src')),
    source_information: video ? {
        src_property: safeLocation(video.src),
        src_object_present: Boolean(video.srcObject),
        src_object_type: video.srcObject?.constructor?.name ?? null,
        child_sources: [...video.querySelectorAll('source')].map(node => ({
            src: safeLocation(node.getAttribute('src')), type: node.getAttribute('type'),
        })),
    } : null,
    loading: Boolean(video?.closest('[aria-busy="true"]')),
    duration_infinite: infinite,
    paused: video?.paused ?? null, ended: video?.ended ?? null,
    seeking: video?.seeking ?? null, error: video?.error?.code ?? null,
    classification,
};
"""

@dataclass
class PlaybackWindow:
    config: object
    element: object = None
    samples: list = field(default_factory=list)

    def reset(self):
        self.element = None
        self.samples.clear()

    def observe(self, element, playback_time, now):
        if element != self.element or (self.samples and playback_time < self.samples[-1][1]):
            self.reset()
            self.element = element
        if self.samples and now - self.samples[-1][0] < self.config.sample_interval:
            return None, False
        if self.samples and playback_time == self.samples[-1][1]:
            self.reset()
            self.element = element
        self.samples.append((now, playback_time))
        self.samples = self.samples[-self.config.sample_count:]
        progress = playback_time - self.samples[0][1]
        return progress, len(self.samples) == self.config.sample_count and progress >= self.config.minimum_progress


def media_metadata(snapshot):
    details = {key: value for key, value in snapshot.items() if key not in {"element", "video_elements"}}
    details["video_element_id"] = getattr(snapshot["element"], "id", None)
    details["video_element_ids"] = [element.id for element in snapshot.get("video_elements", ())]
    return details


class VideoPlayer(BasePage):
    def wait_for_live(self, expected_route, streamer, source_probe=None, *, popups=None, channel_identity=None):
        started = monotonic()
        deadline = started + self.config.player_timeout
        window = PlaybackWindow(self.config)
        popups = popups or PopupHandler(self.driver, self.config, self.reporter)
        state = None
        last = {}
        previous_element = None
        previous_time = None
        previous_source = None
        previous_video_ids = None
        qualified_sample_count = 0

        def transition(value):
            nonlocal state
            if state != value:
                self.emit("video_state_changed", value, player_state=value, **last)
                state = value

        def observe_player(_):
            nonlocal last, previous_element, previous_time, previous_source, previous_video_ids, qualified_sample_count
            if not expected_route():
                raise ScenarioError("WRONG_CHANNEL_URL", f"Unexpected channel URL: {self.driver.current_url}")
            snapshot = self.driver.execute_script(VIDEO_PROBE, streamer) if source_probe is None else (
                self.driver.execute_script(VIDEO_PROBE)
            )
            observed_at = monotonic()
            observed_utc = datetime.now(timezone.utc).isoformat()
            element = snapshot["element"]
            media_time = snapshot["time"]
            source = (snapshot.get("classification") or {}).get("decision", "UNKNOWN") if source_probe is None else None
            details = media_metadata(snapshot)
            video_ids = details["video_element_ids"]
            last = {
                **details,
                "observed_at": observed_utc,
                "player_elapsed": observed_at - started,
                "channel_identity": channel_identity,
                "expected_streamer": streamer,
                "channel_url": self.driver.current_url,
                "playback_delta": media_time - previous_time
                    if element == previous_element and media_time is not None and previous_time is not None else None,
                "blocking_popup": {"source": "popup handler", "status": "not_observed", "value": None},
                "classification_decision": source,
                "classification_applied": False,
                "qualified_sample_count": qualified_sample_count,
                "rejected_classification_conditions": (snapshot.get("classification") or {}).get("rejected_conditions"),
            }
            if len(video_ids) > 1 and video_ids != previous_video_ids:
                self.emit("multiple_video_elements", "Multiple video elements observed",
                          video_element_ids=video_ids, selected_video_element_id=details["video_element_id"])
            previous_video_ids = video_ids
            if element is not None and previous_element is not None and element != previous_element:
                self.emit("video_element_replaced", "Selected video element changed",
                          previous_element_id=getattr(previous_element, "id", None),
                          video_element_id=details["video_element_id"])
                window.reset()
            if last["playback_delta"] is not None and last["playback_delta"] < 0:
                self.emit("playback_time_reset", "Playback time moved backwards",
                          video_element_id=details["video_element_id"], previous_time=previous_time, time=media_time)
            if element is not None:
                previous_element = element
            previous_time = media_time

            try:
                handled = popups.scan("player", deadline, expected_route, target=element,
                                      context={"streamer": streamer, "player_state": details, "url": self.driver.current_url})
            except ScenarioError:
                last["blocking_popup"] = {"source": "popup handler", "status": "observed" if popups.last_scan_blocking is not None else "not_observed",
                                          "value": popups.last_scan_blocking}
                raise
            last["blocking_popup"] = {"source": "popup handler hit test", "status": "observed",
                                      "value": popups.last_scan_blocking is True}
            if handled:
                window.reset()
                return False
            if source_probe is not None:
                source = source_probe()
                last["classification_decision"] = source
                last["classification"] = {"decision": source, "source": "injected source probe",
                                          "evidence": None, "rejected_conditions": None}
            last["classification_applied"] = True
            if previous_source != source and "ADVERTISEMENT" in (previous_source, source):
                self.emit("advertisement_player_transition", "Advertisement classification changed",
                          previous_classification=previous_source, classification=source,
                          video_element_id=details["video_element_id"])
            previous_source = source
            if snapshot["error"]:
                transition("PLAYBACK_ERROR")
                raise ScenarioError("PLAYBACK_ERROR", f"Media element error: {snapshot['error']}")
            if source in {"OFFLINE", "VOD"}:
                transition(source)
                raise ScenarioError(source, f"Selected LIVE content became {source}", blocked=True)
            if source != "LIVE":
                window.reset()
                transition("ADVERTISEMENT" if source == "ADVERTISEMENT" else "UNKNOWN_PLAYER_STATE")
                return False
            eligible = (snapshot["document_ready"] and element and not snapshot["loading"] and
                        snapshot["ready_state"] >= 3 and not snapshot["paused"] and
                        not snapshot["ended"] and not snapshot["seeking"])
            if not eligible:
                window.reset()
                transition("BUFFERING" if element else "UNKNOWN_PLAYER_STATE")
                return False
            previous = window.samples[-1][1] if window.samples else None
            progress, ready = window.observe((element, snapshot["source_url"]), media_time, monotonic())
            if progress is not None:
                qualified_sample_count += 1
                last["qualified_sample_count"] = qualified_sample_count
                transition("BUFFERING" if previous == media_time else "PLAYER_READY")
                self.emit("playback_sample", f"{media_time:.3f}s (+{progress:.3f}s)", progress=progress,
                          ready_state=snapshot["ready_state"], video_element_id=details["video_element_id"],
                          time=media_time, player_elapsed=last["player_elapsed"], observed_at=observed_utc,
                          qualified_sample_count=qualified_sample_count, window_sample_count=len(window.samples))
            if ready and expected_route() and monotonic() < deadline:
                transition("LIVE_PLAYING")
                return {**last, "progress": progress, "samples": [value for _, value in window.samples]}
            return False

        def inspect(driver):
            nonlocal previous_time
            before = last
            try:
                return observe_player(driver)
            except StaleElementReferenceException:
                window.reset()
                previous_time = None
                self.emit("stale_video_reference", "Player poll encountered a stale element reference",
                          video_element_id=last.get("video_element_id"),
                          player_elapsed=monotonic() - started)
                return False
            finally:
                if last is not before:
                    self.emit("player_observation", "Player observation", player_state=state, **last)

        try:
            return self.until(inspect, "Observe qualified LIVE playback", deadline=deadline)
        except TimeoutException as error:
            category = {"ADVERTISEMENT": "ADVERTISEMENT_TIMEOUT", "UNKNOWN_PLAYER_STATE": "UNKNOWN_PLAYER_STATE",
                        "BUFFERING": "BUFFERING_TIMEOUT"}.get(state, "PLAYBACK_TIMEOUT")
            self.emit("player_terminal_observation", category, player_state=state, **last)
            legacy = {key: last[key] for key in (
                "document_ready", "duration_infinite", "ended", "error", "loading", "paused",
                "ready_state", "seeking", "source_url", "time",
            ) if key in last}
            raise ScenarioError(category, f"{category}: last observation {legacy}; {error.msg}") from error
        except ScenarioError as error:
            self.emit("player_terminal_observation", error.category, player_state=state, **last)
            raise
