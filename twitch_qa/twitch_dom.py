"""DOM probes and touch gestures derived from Phase 2 exploration."""


import re

QUERY = "StarCraft II"
SEARCH_STREAM_CATEGORIES = {QUERY, "StarCraft"}
LIVE_VIEWER_COUNT = re.compile(r"(?:觀眾人數\s*[:：]\s*[0-9][0-9,.]*|[0-9][0-9,.]*\s*[km]?\s+viewers?)", re.IGNORECASE)


DOM = r"""
const selector = arguments[0];
const visible = element => {
    const r = element.getBoundingClientRect();
    return r.width && r.height && r.bottom > 0 && r.right > 0 &&
           r.left < innerWidth && r.top < innerHeight &&
           getComputedStyle(element).visibility === 'visible';
};
return [...document.querySelectorAll(selector)].filter(visible).slice(0, 180)
    .map(element => {
        const rect = element.getBoundingClientRect();
        const attributes = {};
        for (const key of ['id', 'role', 'type', 'name', 'aria-label',
                           'placeholder', 'data-a-target', 'data-test-selector', 'href']) {
            if (element.hasAttribute(key)) attributes[key] = element.getAttribute(key);
        }
        return {
            element, tag: element.localName, attributes,
            text: (element.innerText || '').trim().slice(0, 150),
            image: [...element.querySelectorAll('img')].some(image =>
                image.complete && image.naturalWidth >= 64),
            live: [element, element.parentElement, element.parentElement?.parentElement]
                .filter(Boolean).some(container =>
                    [...container.querySelectorAll('[data-a-target="live-indicator"], ' +
                      '[data-a-target="tw-channel-status-indicator"], [aria-label]')]
                        .some(mark => visible(mark) &&
                            (mark.getAttribute('data-a-target') === 'live-indicator' ||
                             /^(live|\u76f4\u64ad\u4e2d|\u76f4\u64ad|\u5be6\u6cc1\u76f4\u64ad)$/i.test(
                                 (mark.getAttribute('aria-label') || mark.innerText || '').trim())))) ||
                (element.innerText || '').split('\n').some(line =>
                    /^(live|\u76f4\u64ad\u4e2d|\u76f4\u64ad|\u5be6\u6cc1\u76f4\u64ad)$/i.test(line.trim())),
            bounds: [rect.x, rect.y, rect.width, rect.height].map(Math.round)
        };
    });
"""


SCROLL_STATE = r"""
const root = document.scrollingElement;
const elements = [...document.querySelectorAll('*')].filter(node => {
    const r = node.getBoundingClientRect();
    return r.width && r.height && r.bottom > 0 && r.top < innerHeight &&
        /auto|scroll|overlay/.test(getComputedStyle(node).overflowY) &&
        node.scrollHeight > node.clientHeight + 2;
});
return [root, ...elements.filter(node => node !== root)].map(node => {
    const r = node.getBoundingClientRect();
    return {
        element: node, root: node === root, tag: node.localName, id: node.id,
        target: node.getAttribute('data-a-target'),
        top: node.scrollTop, maxTop: node.scrollHeight - node.clientHeight,
        bounds: (node === root
            ? [0, 0, innerWidth, innerHeight]
            : [r.x, r.y, r.width, r.height]).map(Math.round)
    };
});
"""


def swipe(browser, bounds):
    x, y, width, height = bounds
    viewport_width, viewport_height = browser.execute_script("return [innerWidth, innerHeight]")
    left, right = max(0, x), min(viewport_width, x + width)
    top, bottom = max(0, y), min(viewport_height, y + height)
    assert right - left > 32 and bottom - top > 80, "Chosen container has insufficient visible area"
    center = (left + right) // 2
    start = round(top + (bottom - top) * 0.76)
    end = round(top + (bottom - top) * 0.33)

    def dispatch(event, touch_points):
        browser.execute_cdp_cmd("Input.dispatchTouchEvent", {
            "type": event, "touchPoints": touch_points
        })

    dispatch("touchStart", [{"x": center, "y": start}])
    try:
        for step in range(1, 11):
            dispatch("touchMove", [{"x": center, "y": round(start + (end - start) * step / 10)}])
            browser.execute_async_script("const done = arguments[0]; setTimeout(done, 28);")
    finally:
        dispatch("touchEnd", [])
    return {"x": center, "startY": start, "endY": end}


def streamer_candidate(row):
    if not row["image"]:
        return None
    labels = [line.strip() for line in row["text"].splitlines() if line.strip()]
    href = row["attributes"].get("href", "")
    if row["tag"] == "a" and href.startswith("/videos/") and href.removeprefix("/videos/").isdigit():
        if QUERY not in labels[1:]:
            return None
        channel = labels[labels.index(QUERY, 1) - 1]
        kind, path = "vod", href
    elif row["tag"] in {"button", "a"}:
        if labels and labels[0].casefold() in {"live", "\u76f4\u64ad", "\u76f4\u64ad\u4e2d", "\u5be6\u6cc1\u76f4\u64ad"}:
            labels.pop(0)
        if len(labels) < 2 or labels[1] not in SEARCH_STREAM_CATEGORIES:
            return None
        channel = labels[0]
        path = f"/{channel.lower()}"
        if row["tag"] == "a" and href.casefold() != path:
            return None
        # The live badge can be clipped while the card's current viewer count remains in view.
        has_live_viewers = any(LIVE_VIEWER_COUNT.fullmatch(line) for line in labels[2:])
        kind = "live" if row["live"] or has_live_viewers else "channel"
    else:
        return None
    handle = channel.replace("_", "")
    return (channel, kind, path, row) if handle.isascii() and handle.isalnum() else None


def twitch_home_state(browser):
    return browser.execute_script(
        r"""
        const visible = element => {
            const rect = element.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0 && rect.bottom > 0 &&
                rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth &&
                getComputedStyle(element).visibility === 'visible';
        };
        const search = document.querySelectorAll(
            'a[href^="/search"], button[aria-label*="search" i], [role="search"]'
        );
        const card = [...document.querySelectorAll('a[href]')].find(link => {
            const target = new URL(link.href, location.href);
            const contentPath = /^\/directory\/category\/[^/]+\/?$/.test(target.pathname) ||
                (/^\/[a-zA-Z0-9_]+\/?$/.test(target.pathname) &&
                 !/^\/(directory|search|downloads|login|signup|settings|subscriptions)\/?$/i
                   .test(target.pathname));
            return target.origin === location.origin && contentPath && visible(link) &&
                [...link.querySelectorAll('img')].some(img => {
                    const rect = img.getBoundingClientRect();
                    return visible(img) && img.complete && img.naturalWidth >= 64 &&
                        rect.width >= 64 && rect.height >= 40;
                });
        });
        return {
            width: innerWidth,
            visualWidth: visualViewport.width,
            mobileUA: /Android.*Mobile/.test(navigator.userAgent),
            searchVisible: [...search].some(visible),
            contentPath: card?.pathname ?? null
        };
        """
    )
