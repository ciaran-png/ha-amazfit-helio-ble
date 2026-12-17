"""One-time Zepp account lookup of a strap's pairing key.

The sign-in sequence follows the protocol documented by the huami-token project
(https://codeberg.org/argrento/huami-token, MIT, Kirill Snezhko). Reimplemented here.

Rules this module keeps:
- Only the returned 16-byte key is meant to be kept by the caller.
- Email, password, tokens and the user id are never logged, never stored, and never
  put into an exception message. Exceptions carry a short error code only.
- Requests go only to hosts ending in .zepp.com or .huami.com, over HTTPS, and never follow a
  redirect, so a token can not be carried to another host.

This module imports nothing from Home Assistant so it can be tested on its own.
All Zepp app identity strings live in one block below, so a Zepp change is a one-file fix.
"""
from __future__ import annotations

import json
import random
import uuid
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# ---------------------------------------------------------------------------
# Zepp app identity (one place to update when Zepp changes something)
# ---------------------------------------------------------------------------
APP_VERSION: Final = "9.12.5"
APP_CV: Final = f"151689_{APP_VERSION}"
APP_VB: Final = "202509151347"
APP_UA: Final = f"Zepp/{APP_VERSION} (Pixel 4; Android 12; Density/2.75)"
WEB_UA: Final = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
TOKENS_URL: Final = "https://api-user-us2.zepp.com/v2/registrations/tokens"
LOGIN_URL: Final = "https://api-mifit-us2.zepp.com/v2/client/login"
LOGOUT_URL: Final = "https://api-mifit-us2.zepp.com/v1/client/logout"
DEFAULT_API_HOST: Final = "https://api-mifit.zepp.com"
REDIRECT_URI: Final = "https://s3-us-west-2.amazonaws.com/hm-registration/successsignin.html"
TOKEN_AES_KEY: Final = b"xeNtBVqzDc6tuNTh"
TOKEN_AES_IV: Final = b"MAAAYAAAAAAAAABg"
LOGIN_DN: Final = (
    "api-mifit.zepp.com,api-user.zepp.com,api-mifit.zepp.com,api-watch.zepp.com,"
    "app-analytics.zepp.com,auth.zepp.com,api-analytics.zepp.com"
)
ALLOWED_HOST_SUFFIXES: Final = (".zepp.com", ".huami.com")
REQUEST_TIMEOUT_S: Final = 15.0

_APP_HEADERS: Final = {
    "app_name": "com.huami.midong",
    "appname": "com.huami.midong",
    "cv": APP_CV,
    "v": "2.0",
    "appplatform": "android_phone",
    "vb": APP_VB,
    "vn": APP_VERSION,
    "user-agent": APP_UA,
}
_WEB_HEADERS: Final = {
    "app_name": "com.huami.webapp",
    "appname": "com.huami.webapp",
    "origin": "https://user.zepp.com",
    "referer": "https://user.zepp.com/",
    "user-agent": WEB_UA,
    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.5",
}


# ---------------------------------------------------------------------------
# Errors: `code` is a strings.json error key and never carries secrets
# ---------------------------------------------------------------------------
class ZeppAccountError(Exception):
    """Base error."""

    code: str = "unknown"

    def __init__(self, code: str | None = None) -> None:
        if code:
            self.code = code
        super().__init__(self.code)


class ZeppInvalidAuth(ZeppAccountError):
    code = "invalid_auth"

    def __init__(self, attempts: int | None = None, max_attempts: int | None = None) -> None:
        super().__init__()
        self.attempts = attempts
        self.max_attempts = max_attempts

    @property
    def tries_left(self) -> int | None:
        if self.attempts is None or self.max_attempts is None:
            return None
        return max(self.max_attempts - self.attempts, 0)


class ZeppRateLimited(ZeppAccountError):
    code = "rate_limited"


class ZeppProtocolChanged(ZeppAccountError):
    """Unexpected status or shape. Most likely Zepp changed its sign-in."""

    code = "zepp_changed"


class ZeppCannotConnect(ZeppAccountError):
    code = "cannot_reach_zepp"


class ZeppNoDevices(ZeppAccountError):
    code = "no_devices"


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ZeppSession:
    """Lives only inside one flow step. repr hides secrets."""

    user_id: str
    app_token: str
    login_token: str | None
    api_hosts: tuple[str, ...]

    def __repr__(self) -> str:
        return f"ZeppSession(user_id=<hidden>, hosts={self.api_hosts})"


@dataclass(frozen=True, slots=True)
class ZeppDevice:
    address: str
    active: bool
    product_id: str | None
    auth_key: bytes | None

    @property
    def short_address(self) -> str:
        return self.address.replace(":", "")[-4:]

    def __repr__(self) -> str:
        return f"ZeppDevice({self.short_address}, active={self.active}, key={'yes' if self.auth_key else 'no'})"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def parse_key_hex(raw: str | None) -> bytes | None:
    """Return 16 bytes for a 32-hex key (0x prefix allowed), else None."""
    if not raw:
        return None
    cleaned = str(raw).strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    if len(cleaned) != 32:
        return None
    try:
        key = bytes.fromhex(cleaned)
    except ValueError:
        return None
    if key == bytes(16):
        return None
    return key


def host_allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host.endswith(s) for s in ALLOWED_HOST_SUFFIXES)


def encrypt_token_request(form_body: bytes) -> bytes:
    """AES-128-CBC with PKCS#7 padding and the fixed Zepp app key and IV."""
    padder = padding.PKCS7(128).padder()
    padded = padder.update(form_body) + padder.finalize()
    encryptor = Cipher(algorithms.AES(TOKEN_AES_KEY), modes.CBC(TOKEN_AES_IV)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _int_or_none(values: list[str] | None) -> int | None:
    try:
        return int(values[0]) if values else None
    except (TypeError, ValueError):
        return None


def parse_token_redirect(location: str) -> str:
    """Return the access token, or raise. Never puts `location` into an error."""
    query = parse_qs(urlsplit(location or "").query)
    if "error" in query:
        err = (query.get("error") or [""])[0]
        if err in ("401", "0113", "0117", "0106"):
            raise ZeppInvalidAuth(_int_or_none(query.get("attempts")), _int_or_none(query.get("max_attempts")))
        if err == "429":
            raise ZeppRateLimited()
        raise ZeppProtocolChanged()
    access = (query.get("access") or [""])[0]
    if not access:
        raise ZeppProtocolChanged()
    return access


def api_hosts_from_login(domains: Any) -> tuple[str, ...]:
    """The default host first, then the account's regional api-mifit host, filtered."""
    hosts = [DEFAULT_API_HOST]
    if isinstance(domains, list):
        for entry in domains:
            if not isinstance(entry, dict) or entry.get("host") != "api-mifit.zepp.com":
                continue
            for cname in entry.get("cnames") or []:
                url = f"https://{cname}"
                if isinstance(cname, str) and host_allowed(url) and url not in hosts:
                    hosts.append(url)
    return tuple(hosts)


def parse_devices(payload: Any) -> list[ZeppDevice]:
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ZeppProtocolChanged()
    devices: list[ZeppDevice] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mac = str(item.get("macAddress") or "").strip().upper()
        if not mac:
            continue
        info: dict[str, Any] = {}
        raw_info = item.get("additionalInfo")
        if isinstance(raw_info, str) and raw_info:
            try:
                decoded = json.loads(raw_info)
                if isinstance(decoded, dict):
                    info = decoded
            except ValueError:
                info = {}
        elif isinstance(raw_info, dict):
            info = raw_info
        devices.append(
            ZeppDevice(
                address=mac,
                active=item.get("activeStatus") == 1,
                product_id=str(info["productId"]) if info.get("productId") is not None else None,
                auth_key=parse_key_hex(info.get("auth_key")),
            )
        )
    return devices


def pick_device(devices: list[ZeppDevice], address: str) -> ZeppDevice | None:
    """Exact address match with a usable key, active ones first."""
    want = address.strip().upper()
    matches = [d for d in devices if d.address == want and d.auth_key is not None]
    matches.sort(key=lambda d: not d.active)
    return matches[0] if matches else None


def devices_with_keys(devices: list[ZeppDevice]) -> list[ZeppDevice]:
    seen: dict[str, ZeppDevice] = {}
    for dev in sorted(devices, key=lambda d: not d.active):
        if dev.auth_key is not None and dev.address not in seen:
            seen[dev.address] = dev
    return list(seen.values())


# ---------------------------------------------------------------------------
# Network calls
# ---------------------------------------------------------------------------
def _timeout() -> aiohttp.ClientTimeout:
    return aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)


async def async_sign_in(http: aiohttp.ClientSession, email: str, password: str) -> ZeppSession:
    """Steps 1 and 2. One attempt, no retry."""
    form = urlencode(
        {
            "emailOrPhone": email.strip(),
            "state": "REDIRECTION",
            "client_id": "HuaMi",
            "password": password,
            "redirect_uri": REDIRECT_URI,
            "region": "us-west-2",
            "token": ["access", "refresh"],
            "country_code": "US",
        },
        doseq=True,
    ).encode()
    body = encrypt_token_request(form)
    del form
    headers = {
        **_APP_HEADERS,
        "x-hm-ekv": "1",
        "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    try:
        async with http.post(
            TOKENS_URL, data=body, headers=headers, allow_redirects=False, timeout=_timeout()
        ) as resp:
            status = resp.status
            location = resp.headers.get("Location", "")
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise ZeppCannotConnect() from None
    if status == 429:
        raise ZeppRateLimited()
    if status != 303:
        raise ZeppProtocolChanged()
    access = parse_token_redirect(location)
    del location

    login_form = {
        "code": access,
        "device_id": str(uuid.uuid4()),
        "device_model": "android_phone",
        "app_version": APP_VERSION,
        "dn": LOGIN_DN,
        "third_name": "huami",
        "source": f"com.huami.watch.hmwatchmanager:{APP_VERSION}:151689",
        "app_name": "com.huami.midong",
        "country_code": "US",
        "grant_type": "access_token",
        "allow_registration": "false",
        "lang": "en",
        "countryState": "US-NY",
    }
    try:
        async with http.post(
            LOGIN_URL, data=login_form, headers=_WEB_HEADERS, allow_redirects=False, timeout=_timeout()
        ) as resp:
            if resp.status == 429:
                raise ZeppRateLimited()
            if resp.status != 200:
                raise ZeppProtocolChanged()
            payload = await resp.json(content_type=None)
    except ZeppAccountError:
        raise
    except (TimeoutError, aiohttp.ClientError, OSError):
        raise ZeppCannotConnect() from None
    except ValueError:
        raise ZeppProtocolChanged() from None
    token_info = payload.get("token_info") if isinstance(payload, dict) else None
    if not isinstance(token_info, dict):
        if isinstance(payload, dict) and payload.get("error_code") in ("0113", "0117", "0106"):
            raise ZeppInvalidAuth()
        raise ZeppProtocolChanged()
    app_token = str(token_info.get("app_token") or "")
    user_id = str(token_info.get("user_id") or "")
    if not app_token or not user_id:
        raise ZeppProtocolChanged()
    return ZeppSession(
        user_id=user_id,
        app_token=app_token,
        login_token=str(token_info.get("login_token") or "") or None,
        api_hosts=api_hosts_from_login(payload.get("domains")),
    )


async def async_list_devices(http: aiohttp.ClientSession, session: ZeppSession) -> list[ZeppDevice]:
    """Step 3, trying each allowed host in order."""
    last_error: ZeppAccountError = ZeppProtocolChanged()
    for base in session.api_hosts:
        if not host_allowed(base):
            continue
        request_id = str(uuid.uuid4())
        headers = {
            "hm-privacy-diagnostics": "false",
            "country": "US",
            "appplatform": "android_phone",
            "hm-privacy-ceip": "true",
            "x-request-id": str(uuid.uuid4()),
            "timezone": "Europe/London",
            "channel": "a100900101016",
            "vb": APP_VB,
            "cv": APP_CV,
            "appname": "com.huami.midong",
            "v": "2.0",
            "vn": APP_VERSION,
            "apptoken": session.app_token,
            "lang": "en_US",
            "user-agent": APP_UA,
        }
        params = [
            ("r", request_id),
            ("r", request_id),
            ("enableMultiDeviceOnMultiType", "true"),
            ("enableMultiDeviceOnMultiType", "true"),
            ("userid", session.user_id),
            ("appid", str(random.getrandbits(63))),
            ("channel", "a100900101016"),
            ("country", "US"),
            ("cv", APP_CV),
            ("device", "android_32"),
            ("device_type", "android_phone"),
            ("enableMultiDevice", "true"),
            ("lang", "en_US"),
            ("timezone", "Europe/London"),
            ("v", "2.0"),
        ]
        url = f"{base}/users/{session.user_id}/devices"
        try:
            async with http.get(
                url, headers=headers, params=params, allow_redirects=False, timeout=_timeout()
            ) as resp:
                if resp.status in (401, 403, 404):
                    last_error = ZeppProtocolChanged()
                    continue
                if resp.status == 429:
                    raise ZeppRateLimited()
                if resp.status != 200:
                    last_error = ZeppProtocolChanged()
                    continue
                payload = await resp.json(content_type=None)
        except ZeppAccountError:
            raise
        except (TimeoutError, aiohttp.ClientError, OSError):
            last_error = ZeppCannotConnect()
            continue
        except ValueError:
            last_error = ZeppProtocolChanged()
            continue
        devices = parse_devices(payload)
        if not devices:
            raise ZeppNoDevices()
        return devices
    raise last_error


async def async_sign_out(http: aiohttp.ClientSession, session: ZeppSession) -> None:
    """Step 4. Never raises."""
    if not session.login_token:
        return
    try:
        async with http.post(
            LOGOUT_URL,
            data={"login_token": session.login_token, "os_verison": "vnull"},
            headers=_APP_HEADERS,
            allow_redirects=False,
            timeout=_timeout(),
        ):
            pass
    except Exception:  # noqa: BLE001 - signing out is best effort
        return


async def async_fetch_devices(http: aiohttp.ClientSession, email: str, password: str) -> list[ZeppDevice]:
    """Sign in, read the device list, always sign out. Only the device list comes back."""
    session = await async_sign_in(http, email, password)
    try:
        return await async_list_devices(http, session)
    finally:
        await async_sign_out(http, session)
