"""Android device profiles and cached Play Store APK version lookup."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path

from google_play_scraper import app as play_store_app

log = logging.getLogger(__name__)

DEFAULT_APK_VERSION = "26.12.0"
APK_VERSION_CACHE_TTL = 24 * 3600

_apk_version_cache: tuple[str, float] | None = None


@dataclass(frozen=True)
class DeviceProfile:
    model: str
    os_release: str
    os_name: str
    sdk_int: str
    build: str
    screen_x: str
    screen_y: str
    screen_d: str
    camera_front: str = "2000x1500"
    camera_back: str = "5472x3648"

    def user_agent(self, apk_version: str) -> str:
        return (
            f"TGTG/{apk_version} Dalvik/2.1.0 "
            f"(Linux; U; Android {self.os_release}; {self.model} Build/{self.build})"
        )


# Profiles live in device_profiles.json so they can be refreshed without editing code.
# Sources for verified builds, API levels, and screen specs:
#   - Build numbers / codenames / API levels: https://source.android.com/docs/setup/reference/build-numbers
#   - Google Pixel factory images:            https://developers.google.com/android/images
#   - Samsung firmware builds (SM-*):         https://www.sammobile.com/firmwares/
#   - Model codes & screen dimensions:        https://www.gsmarena.com/
DEVICE_PROFILES_PATH = Path(__file__).with_name("device_profiles.json")


def load_device_profiles(path: Path = DEVICE_PROFILES_PATH) -> dict[str, DeviceProfile]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {key: DeviceProfile(**fields) for key, fields in raw.items()}


DEVICE_PROFILES: dict[str, DeviceProfile] = load_device_profiles()


def get_profile(key: str | None) -> DeviceProfile | None:
    return DEVICE_PROFILES.get(key) if key else None


def pick_profile(exclude_key: str | None = None) -> tuple[str, DeviceProfile]:
    keys = [k for k in DEVICE_PROFILES if k != exclude_key] or list(DEVICE_PROFILES)
    key = random.choice(keys)
    return key, DEVICE_PROFILES[key]


def extract_apk_version(user_agent: str | None) -> str | None:
    match = re.match(r"TGTG/([0-9]+(?:\.[0-9]+)+)", user_agent or "")
    return match.group(1) if match else None


def fetch_latest_apk_version(
    default: str = DEFAULT_APK_VERSION,
    *,
    force: bool = False,
    ttl: float = APK_VERSION_CACHE_TTL,
) -> str:
    global _apk_version_cache
    now = time.monotonic()
    if not force and _apk_version_cache and now - _apk_version_cache[1] < ttl:
        return _apk_version_cache[0]
    try:
        version = play_store_app("com.app.tgtg").get("version")
        if version and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
            _apk_version_cache = (version, now)
            return version
    except Exception as err:
        log.warning("Failed to fetch latest TGTG APK version: %s", err)
    return _apk_version_cache[0] if _apk_version_cache else default
