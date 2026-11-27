"""Configuration, run paths, and Chrome lifecycle."""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from math import isfinite
from pathlib import Path
import re
from uuid import uuid4

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service

PROFILES = {"android-390": (390, 720, 3.0), "android-412": (412, 720, 2.625)}


@dataclass(frozen=True)
class Config:
    profile: str = "android-390"
    headless: bool = False
    driver_path: Path | None = None
    chrome_binary: Path | None = None
    timeout: float = 25
    swipe_timeout: float = 8
    player_timeout: float = 30
    poll: float = 0.2
    sample_count: int = 3
    sample_interval: float = 1
    minimum_progress: float = 1
    popup_attempts: int = 5
    step_screenshots: bool = False

    def __post_init__(self):
        if self.profile not in PROFILES:
            raise ValueError(f"Unknown mobile profile: {self.profile}")
        for name in ("timeout", "swipe_timeout", "player_timeout", "poll",
                     "sample_interval", "minimum_progress"):
            value = getattr(self, name)
            if not isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not isinstance(self.sample_count, int) or self.sample_count < 2:
            raise ValueError("At least two playback samples are required")
        if not isinstance(self.popup_attempts, int) or self.popup_attempts < 1:
            raise ValueError("At least one popup attempt is required")
        if (self.sample_count - 1) * max(self.poll, self.sample_interval) >= self.player_timeout:
            raise ValueError("Playback samples must fit within the player timeout")
        for path in (self.driver_path, self.chrome_binary):
            if path is not None and not path.is_file():
                raise ValueError(f"Executable does not exist: {path}")

    @property
    def metrics(self):
        width, height, dpr = PROFILES[self.profile]
        return {"width": width, "height": height, "pixelRatio": dpr,
                "touch": True, "mobile": True}


def new_run_id():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{stamp}-{uuid4().hex[:8]}"


def create_run(root, *, run_id=None):
    run_id = new_run_id() if run_id is None else run_id
    if not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{8}", run_id):
        raise ValueError(f"Invalid run ID: {run_id!r}")
    directory = Path(root) / run_id
    directory.mkdir(parents=True)
    return directory


def chrome_options(config):
    options = Options()
    options.add_argument("--window-position=0,0")
    options.add_argument("--window-size=1050,850")
    if config.headless:
        options.add_argument("--headless=new")
    if config.chrome_binary:
        options.binary_location = str(config.chrome_binary.resolve())
    options.add_experimental_option("mobileEmulation", {
        "deviceMetrics": config.metrics,
        "clientHints": {"platform": "Android", "mobile": True},
    })
    return options


def start_chrome(config):
    options = chrome_options(config)
    service = Service(executable_path=str(config.driver_path.resolve())) if config.driver_path else Service()
    driver = webdriver.Chrome(service=service, options=options)
    try:
        driver.set_page_load_timeout(config.timeout)
        driver.set_script_timeout(config.timeout)
    except Exception:
        try:
            driver.quit()
        except Exception:
            logging.getLogger(__name__).warning("Chrome startup cleanup failed", exc_info=True)
        raise
    return driver


def browser_metrics(driver, config):
    observed = driver.execute_script("""
        const v = visualViewport;
        return {userAgent: navigator.userAgent, innerWidth, innerHeight,
            visualViewport: v ? {width: v.width, height: v.height, scale: v.scale} : null,
            screen: {width: screen.width, height: screen.height},
            devicePixelRatio, maxTouchPoints: navigator.maxTouchPoints,
            touchEvent: 'ontouchstart' in window, coarsePointer: matchMedia('(pointer: coarse)').matches};
    """)
    return {"profile": config.profile, "configured": config.metrics,
            "headless": config.headless, "observed": observed}
