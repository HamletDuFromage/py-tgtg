import base64
import json
import random
import secrets
import time
import uuid

import httpx
import socksio

import datadome
from device import (
    DEFAULT_APK_VERSION,
    DeviceProfile,
    extract_apk_version,
    fetch_latest_apk_version,
    get_profile,
    pick_profile,
)
from exceptions import (
    TgtgBadRequestError,
    TgtgConnectionError,
    TgtgForbiddenError,
    TgtgLoggedOutError,
    TgtgRequestError,
    TgtgUnauthorizedError,
)

BASE_URL = "https://api.toogoodtogo.com/api/"
COOKIE_DOMAIN = ".toogoodtogo.com"
TOKEN_REFRESH_MARGIN = 300

AUTH = "auth/v5/"
AUTH_BY_EMAIL = AUTH + "authByEmail"
AUTH_BY_REQUEST_PIN = AUTH + "authByRequestPin"
LOGOUT = AUTH + "logout"
AUTH_POLLING_ID = AUTH + "authByRequestPollingId"
REFRESH = "token/v1/refresh"

ITEM = "item/v9"
ITEM_INFO = ITEM + "/{}"
FAVORITES = ITEM + "/favorites"

SET_FAVORITE = "user/favorite/v1/{}/update"

ORDER = "order/v8/"
ACTIVE_ORDERS = ORDER + "active"
# INACTIVE_ORDERS = ORDER + "inactive" # depreciated
ABORT_ORDER = ORDER + "{}/abort"

INVITATION = "invitation/v1/order/{}/"
ENABLE_INVITATION = INVITATION + "createOrEnable"
DISABLE_INVITATION = "invitation/v1/{}/disable"

BUCKET = "discover/v1/bucket"

DEVICE = "user/device/v1/"
SET_USER_DEVICE = DEVICE + "setUserDevice"


class TooGoodToGoApi:
    def __init__(self, config_fname: str = "config.json"):
        self.config_fname = config_fname
        self.config = self.loadConfig()
        self.baseurl = BASE_URL
        self.requests_count = 0
        self.failed_requests = 0
        self.proxy = ""
        self._ensureDeviceProfile()
        self.setDefaultHeaders()
        self.newClient()

    def _ensureDeviceProfile(self) -> DeviceProfile:
        api_cfg = self.config["api"]
        headers = api_cfg["headers"]
        profile = get_profile(api_cfg.get("device_profile"))
        changed = False
        if profile is None:
            key, profile = pick_profile()
            api_cfg["device_profile"] = key
            changed = True
        version = extract_apk_version(headers.get("user-agent")) or DEFAULT_APK_VERSION
        ua = profile.user_agent(version)
        if headers.get("user-agent") != ua:
            headers["user-agent"] = ua
            changed = True
        if changed:
            self.saveConfig()
        return profile

    def getApkVersion(self) -> str:
        return extract_apk_version(self.getUserAgent()) or DEFAULT_APK_VERSION

    def updateAppVersion(self, force: bool = False) -> bool:
        current = self.getApkVersion()
        version = fetch_latest_apk_version(default=current, force=force)
        if version != current:
            self.config["api"]["headers"]["user-agent"] = self._ensureDeviceProfile().user_agent(version)
            self.saveConfig()
            return True
        return False

    def setDefaultHeaders(self) -> None:
        headers = {
            "accept": "application/json",
            "content-type": "application/json; charset=utf-8",
            "accept-language": "en-US",
            "host": "api.toogoodtogo.com",
            "accept-encoding": "gzip",
            "x-24hourformat": "false",
            "x-timezoneoffset": "+01:00",
        }
        api_headers = self.config["api"]["headers"]
        changed = any(api_headers.get(k) != v for k, v in headers.items())
        api_headers.update(headers)
        for key in ("cookie", "Cookie"):
            changed |= api_headers.pop(key, None) is not None
        if not api_headers.get("x-correlation-id"):
            api_headers["x-correlation-id"] = str(uuid.uuid4())
            changed = True
        if changed:
            self.saveConfig()

    def newCorrelationId(self) -> None:
        self.config["api"]["headers"]["x-correlation-id"] = str(uuid.uuid4())
        self.saveConfig()

    def randomizeUserAgent(self) -> bool:
        key, profile = pick_profile(exclude_key=self.config["api"].get("device_profile"))
        self.config["api"]["device_profile"] = key
        self.config["api"]["headers"]["user-agent"] = profile.user_agent(self.getApkVersion())
        datadome.clear_cookies(self.client.cookies.jar)
        self.config["api"]["datadome"] = ""
        self.saveConfig()
        return True

    def getUserAgent(self) -> str:
        return self.config["api"]["headers"]["user-agent"]

    def setLocation(self, latitude: float, longitude: float) -> None:
        self.config["origin"]["latitude"] = latitude
        self.config["origin"]["longitude"] = longitude
        self.saveConfig()

    def randomizeLocation(self, origin: dict[str, float]) -> dict[str, float]:
        var = 1 + random.randint(-10, 10) / 100000
        lat = origin.get("latitude", 0) * var
        lon = origin.get("longitude", 0) * var

        lat = 180 - lat if lat > 90 else -180 - lat if lat < -90 else lat
        lon = ((lon + 180) % 360) - 180

        origin["latitude"], origin["longitude"] = lat, lon
        return origin

    def url(self, endpoint: str) -> str:
        return f"{self.baseurl}{endpoint}"

    def newClient(self, use_proxy: bool = False) -> None:
        self.client = httpx.Client(
            cookies=httpx.Cookies(),
            proxy=self.proxy if (use_proxy and self.proxy) else None,
            timeout=7.5,  # default is 5s
        )
        if saved_dd := datadome.normalize_cookie(self.config["api"].get("datadome")):
            self.client.cookies.set("datadome", saved_dd, domain=COOKIE_DOMAIN, path="/")

    def getAuthHeaders(self, session: dict[str, str]) -> dict[str, str]:
        return {"Authorization": f"Bearer {session.get('accessToken')}"}

    def _fetchDatadome(self, url: str) -> bool:
        token = datadome.fetch_cookie(
            self._ensureDeviceProfile(), self.getApkVersion(), url, proxy=self.proxy or None
        )
        if token:
            self.setCookie("datadome", token)
            return True
        return False

    def post(
        self,
        endpoint: str,
        json: dict = {},
        headers: dict = {},
        track_failed: bool = True,
        _retry: bool = True,
        _fallback_captcha: str = "",
    ) -> httpx.Response:
        url = self.url(endpoint)
        if not datadome.has_cookie(self.client.cookies.jar):
            self._fetchDatadome(url)
        self.requests_count += 1
        if track_failed:
            self.failed_requests += 1
        try:
            post = self.client.post(url, json=json, headers={**self.getHeaders(), **headers})
        except (socksio.exceptions.ProtocolError, httpx.HTTPError) as error:
            raise TgtgRequestError(endpoint, repr(error))
        if token := datadome.sync_from_response(post, self.client.cookies.jar):
            if self.config["api"].get("datadome") != token:
                self.config["api"]["datadome"] = token
                self.saveConfig()
        if not post.is_success:
            message = f"Error {post.status_code} for post request {endpoint}"
            if post.status_code == 401:
                raise TgtgUnauthorizedError(endpoint, message, post)
            elif post.status_code == 400:
                raise TgtgBadRequestError(endpoint, message, post)
            elif post.status_code == 403:
                captcha = datadome.extract_captcha_url(post) or _fallback_captcha
                if _retry:
                    datadome.clear_cookies(self.client.cookies.jar)
                    self.config["api"]["datadome"] = ""
                    if self._fetchDatadome(url):
                        return self.post(endpoint, json, headers, track_failed, False, captcha)
                raise TgtgForbiddenError(endpoint, message, captcha, post)
            else:
                raise TgtgConnectionError(endpoint, message, post)
        if track_failed:
            self.failed_requests = 0
        return post

    def authByEmail(self) -> httpx.Response:
        self.newCorrelationId()
        json = {
            "device_type": self.config.get("api").get("deviceType", "ANDROID"),
            "email": self.getCredentials().get("email"),
        }
        return self.post(AUTH_BY_EMAIL, json=json)

    def handleAuthResponse(self, post: httpx.Response) -> int:
        if post.status_code != 200:
            return post.status_code
        login = post.json()
        self.config["api"]["session"] = {
            "accessToken": login["access_token"],
            "refreshToken": login["refresh_token"],
        }
        self.saveConfig()
        return post.status_code

    def authByRequestPin(self, polling_id: str, pin: str) -> int:
        credentials = self.getCredentials()
        json = {
            "device_type": self.config.get("api").get("deviceType", "ANDROID"),
            "email": credentials.get("email"),
            "request_pin": pin,
            "request_polling_id": polling_id,
        }
        post = self.post(AUTH_BY_REQUEST_PIN, json=json)
        return self.handleAuthResponse(post)

    def authPoll(self, polling_id: str) -> int:
        credentials = self.getCredentials()
        json = {
            "device_type": self.config.get("api").get("deviceType", "ANDROID"),
            "email": credentials.get("email"),
            "request_polling_id": polling_id,
        }
        post = self.post(AUTH_POLLING_ID, json=json)
        return self.handleAuthResponse(post)

    def logout(self) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        return self.post(LOGOUT, headers=headers)

    def getSession(self) -> dict[str, str]:
        return self.config.get("api").get("session")

    def getHeaders(self) -> dict[str, str]:
        return self.config.get("api").get("headers")

    def getCredentials(self) -> dict[str, str]:
        return self.config.get("api").get("credentials")

    def setCookie(self, key: str, value: str) -> None:
        if key.lower() == "datadome":
            token = datadome.normalize_cookie(value)
            if not token:
                raise ValueError("Invalid datadome cookie value")
            datadome.deduplicate_cookies(self.client.cookies.jar, COOKIE_DOMAIN, "/")
            self.client.cookies.set("datadome", token, domain=COOKIE_DOMAIN, path="/")
            self.config["api"]["datadome"] = token
            self.saveConfig()
            return
        self.client.cookies.set(key, value, COOKIE_DOMAIN)

    def needsTokenRefresh(self) -> bool:
        token = self.getSession().get("accessToken")
        if not token:
            return True
        parts = token.split(".")
        if len(parts) < 2:
            return True
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(padded)).get("exp")
        return exp is None or time.time() >= exp - TOKEN_REFRESH_MARGIN

    def refreshToken(self) -> httpx.Response:
        session = self.getSession()
        json = {"refresh_token": session.get("refreshToken")}
        res = self.post(REFRESH, json=json, track_failed=False)
        self.config["api"]["session"]["refreshToken"] = res.json().get("refresh_token")
        self.config["api"]["session"]["accessToken"] = res.json().get("access_token")
        self.config["origin"] = self.randomizeLocation(self.config.get("origin"))
        self.saveConfig()
        self.requests_count = 0
        return res

    def login(self, force_refresh: bool = False) -> httpx.Response | None:
        if self.getSession().get("refreshToken"):
            if not force_refresh and not self.needsTokenRefresh():
                return None
            self.newCorrelationId()
            return self.refreshToken()
        raise TgtgLoggedOutError("You are not logged in.")

    def generateDeviceId(self) -> None:
        self.config["api"]["device_id"] = secrets.token_hex(8)
        self.saveConfig()

    def setUserDevice(self) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        if not self.config.get("api").get("device_id"):
            self.generateDeviceId()
        json = {
            "device_id": self.config.get("api").get("device_id"),
        }
        return self.post(SET_USER_DEVICE, json=json, headers=headers)

    def listBucket(
        self, type: str = "Favorites", radius: int = 200, page: int = 0, page_size: int = 50
    ) -> httpx.Response:
        session = self.getSession()
        json = {
            "origin": self.config.get("origin"),
            "radius": radius,
            "paging": {"page": page, "size": page_size},
            "bucket": {"filler_type": type},
            "filters": [],
        }
        headers = self.getAuthHeaders(session)
        return self.post(BUCKET, json=json, headers=headers)

    def listFavoriteBusinesses(
        self, page: int = 0, page_size: int = 50
    ) -> httpx.Response:
        session = self.getSession()
        json = {
            "origin": self.config.get("origin"),
            "paging": {"page": page, "size": page_size},
        }
        headers = self.getAuthHeaders(session)
        return self.post(FAVORITES, json=json, headers=headers)

    def getOrders(self, page: int = 0, page_size: int = 20) -> httpx.Response:
        session = self.getSession()
        json = {
            "paging": {"page": page, "size": page_size},
        }
        headers = self.getAuthHeaders(session)
        return self.post(ORDER, json=json, headers=headers)

    def setFavorite(
        self, item_id: str | int, is_favorite: bool = True
    ) -> httpx.Response:
        session = self.getSession()
        json = {"is_favorite": is_favorite}
        headers = self.getAuthHeaders(session)
        return self.post(SET_FAVORITE.format(item_id), json=json, headers=headers)

    def getItemInfo(self, item_id: str | int) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        json = {"origin": None}
        return self.post(ITEM_INFO.format(item_id), json=json, headers=headers)

    def abortOrder(self, order_id: str) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        json = {"cancel_reason_id": 1}
        return self.post(ABORT_ORDER.format(order_id), json=json, headers=headers)

    def createInvitation(self, order_id: str, create: bool = True) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        endpoint = ENABLE_INVITATION if create else INVITATION
        return self.post(endpoint.format(order_id), headers=headers)

    def cancelInvitation(self, invitation_id: str) -> httpx.Response:
        session = self.getSession()
        headers = self.getAuthHeaders(session)
        return self.post(DISABLE_INVITATION.format(invitation_id), headers=headers)

    def saveConfig(self) -> None:
        with open(self.config_fname, "w") as outfile:
            json.dump(self.config, outfile, indent=4)

    def loadConfig(self):
        with open(self.config_fname, "r") as infile:
            return json.load(infile)


if __name__ == "__main__":
    api = TooGoodToGoApi()
    auth = api.authByEmail()
