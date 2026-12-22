"""DataDome cookie minting, normalization, deduplication, and captcha extraction."""

from __future__ import annotations

import logging
import random
import re
import time
from http.cookiejar import CookieJar

import httpx

from device import DeviceProfile

log = logging.getLogger(__name__)

SDK_URL = "https://api-sdk.datadome.co/sdk/"
DDK = "1D42C2CA6131C526E09F294FE96F94"
DDV = "3.0.4"

_COOKIE_RE = re.compile(r"datadome=([^;\"\s,}]+)", re.IGNORECASE)
_CAPTCHA_RE = re.compile(r"https://(?:geo\.)?captcha-delivery\.com/captcha/[^\s\"'<>]*")
_CID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789~_"


def generate_cid() -> str:
    return "".join(random.choice(_CID_CHARS) for _ in range(120))


def normalize_cookie(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    match = _COOKIE_RE.search(text)
    if match:
        return match.group(1)
    if "=" not in text.rstrip("=") and ";" not in text and " " not in text:
        return text
    return None


def extract_captcha_url(response: httpx.Response) -> str:
    try:
        if url := response.json().get("url"):
            return url
    except ValueError:
        pass
    match = _CAPTCHA_RE.search(response.text or "")
    return match.group(0) if match else ""


def has_cookie(jar: CookieJar) -> bool:
    return any(c.name == "datadome" and c.value for c in jar)


def clear_cookies(jar: CookieJar) -> None:
    for cookie in [c for c in jar if c.name == "datadome"]:
        jar.clear(cookie.domain, cookie.path, cookie.name)


def deduplicate_cookies(jar: CookieJar, keep_domain: str, keep_path: str) -> None:
    for cookie in [
        c for c in jar
        if c.name == "datadome" and (c.domain, c.path) != (keep_domain, keep_path)
    ]:
        jar.clear(cookie.domain, cookie.path, cookie.name)


def sync_from_response(response: httpx.Response, jar: CookieJar) -> str | None:
    latest = None
    for cookie in response.cookies.jar:
        if cookie.name == "datadome" and cookie.value:
            latest = cookie
    if latest is None:
        return None
    deduplicate_cookies(jar, latest.domain, latest.path)
    return latest.value


def fetch_cookie(
    profile: DeviceProfile,
    apk_version: str,
    request_url: str,
    *,
    proxy: str | None = None,
    timeout: float = 10.0,
) -> str | None:
    ua = profile.user_agent(apk_version)
    data = {
        "camera": f'{{"auth":"true", "info":"{{\\"front\\":\\"{profile.camera_front}\\",\\"back\\":\\"{profile.camera_back}\\"}}"}}',
        "cid": generate_cid(),
        "ddk": DDK,
        "ddv": DDV,
        "ddvc": apk_version,
        "events": f'[{{"id":1,"message":"response validation","source":"sdk","date":{int(time.time() * 1000)}}}]',
        "inte": "android-java-okhttp",
        "mdl": profile.model,
        "os": "Android",
        "osn": profile.os_name,
        "osr": profile.os_release,
        "osv": profile.sdk_int,
        "request": request_url,
        "screen_d": profile.screen_d,
        "screen_x": profile.screen_x,
        "screen_y": profile.screen_y,
        "ua": ua,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "*/*",
        "User-Agent": ua,
        "Accept-Encoding": "gzip, deflate, br",
    }
    try:
        with httpx.Client(proxy=proxy or None, timeout=timeout) as sdk_client:
            res = sdk_client.post(SDK_URL, data=data, headers=headers)
            res.raise_for_status()
            payload = res.json()
        if payload.get("status") == 200 and payload.get("cookie"):
            return normalize_cookie(payload["cookie"])
    except Exception as err:
        log.warning("Failed to fetch DataDome cookie: %s", err)
    return None
