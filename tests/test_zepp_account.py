"""Zepp key lookup against recorded-shape fake responses. All values are invented."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import aiohttp
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "custom_components" / "amazfit_helio_ble"))

import zepp_account as za
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

FAKE_EMAIL = "strap.owner@example.invalid"
FAKE_PASSWORD = "not-a-real-password"
FAKE_ADDRESS = "AA:BB:CC:00:11:22"
FAKE_KEY_HEX = "00112233445566778899aabbccddeeff"
OK_LOCATION = (
    "https://s3-us-west-2.amazonaws.com/hm-registration/successsignin.html"
    "?state=REDIRECTION&region=us-west-2&refresh=FAKE-REFRESH-TOKEN&access=FAKE-ACCESS-TOKEN"
)
BAD_PASSWORD_LOCATION = (
    "https://s3-us-west-2.amazonaws.com/hm-registration/successsignin.html"
    "?error=401&state=REDIRECTION&attempts=3&max_attempts=10"
)
LOGIN_OK = {
    "token_info": {"login_token": "FAKE-LOGIN-TOKEN", "app_token": "FAKE-APP-TOKEN", "user_id": "1000000001"},
    "result": "ok",
    "domains": [{"host": "api-mifit.zepp.com", "cnames": ["api-mifit-us2.zepp.com"]}],
}


def _item(mac: str, key: str, active: int = 1) -> dict:
    return {"macAddress": mac, "activeStatus": active, "additionalInfo": json.dumps({"auth_key": key, "productId": "999"})}


DEVICES_OK = {"items": [_item(FAKE_ADDRESS, FAKE_KEY_HEX), _item("AA:BB:CC:33:44:55", "", 0)]}
SECRETS = (FAKE_EMAIL, FAKE_PASSWORD, "FAKE-ACCESS-TOKEN", "FAKE-APP-TOKEN", "FAKE-LOGIN-TOKEN", "1000000001", FAKE_KEY_HEX)


class FakeResp:
    def __init__(self, status: int, body: object = None, location: str = "") -> None:
        self.status = status
        self._body = body
        self.headers = {"Location": location} if location else {}

    async def json(self, content_type: object = None) -> object:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def __aenter__(self) -> FakeResp:  # noqa: PYI034
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeHttp:
    """Answers by URL prefix and records every call."""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, dict]] = []

    def _answer(self, method: str, url: str, kwargs: dict) -> FakeResp:
        self.calls.append((method, url, kwargs))
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, list):
                    return answer.pop(0)
                return answer  # type: ignore[return-value]
        raise AssertionError(f"unexpected request {url}")

    def post(self, url: str, **kwargs: object) -> FakeResp:
        return self._answer("POST", url, kwargs)

    def get(self, url: str, **kwargs: object) -> FakeResp:
        return self._answer("GET", url, kwargs)


def _routes(**over: object) -> dict[str, object]:
    routes: dict[str, object] = {
        za.TOKENS_URL: FakeResp(303, location=OK_LOCATION),
        za.LOGIN_URL: FakeResp(200, LOGIN_OK),
        za.DEFAULT_API_HOST: FakeResp(200, DEVICES_OK),
        za.LOGOUT_URL: FakeResp(200, {"result": "ok"}),
    }
    routes.update(over)
    return routes


def run(coro):
    return asyncio.run(coro)


def test_happy_path_returns_key_and_signs_out(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    http = FakeHttp(_routes())
    devices = run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    picked = za.pick_device(devices, FAKE_ADDRESS.lower())
    assert picked is not None and picked.auth_key == bytes.fromhex(FAKE_KEY_HEX)
    assert [c[1] for c in http.calls] == [za.TOKENS_URL, za.LOGIN_URL, f"{za.DEFAULT_API_HOST}/users/1000000001/devices", za.LOGOUT_URL]
    # Step 1 must not follow the redirect, or the tokens would be sent to the S3 page.
    assert http.calls[0][2]["allow_redirects"] is False
    # Step 1 body is encrypted: the password never appears in plain text.
    body = http.calls[0][2]["data"]
    assert FAKE_PASSWORD.encode() not in body
    decryptor = Cipher(algorithms.AES(za.TOKEN_AES_KEY), modes.CBC(za.TOKEN_AES_IV)).decryptor()
    unpadder = padding.PKCS7(128).unpadder()
    plain = unpadder.update(decryptor.update(body) + decryptor.finalize()) + unpadder.finalize()
    assert b"token=access&token=refresh" in plain
    for secret in SECRETS:
        assert secret not in caplog.text
        assert secret not in repr(devices)


def test_wrong_password_reports_tries_left_once() -> None:
    http = FakeHttp(_routes(**{za.TOKENS_URL: FakeResp(303, location=BAD_PASSWORD_LOCATION)}))
    with pytest.raises(za.ZeppInvalidAuth) as err:
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    assert err.value.tries_left == 7
    assert len(http.calls) == 1
    for secret in SECRETS:
        assert secret not in str(err.value)


def test_no_redirect_means_zepp_changed() -> None:
    http = FakeHttp(_routes(**{za.TOKENS_URL: FakeResp(400)}))
    with pytest.raises(za.ZeppProtocolChanged):
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))


def test_rate_limited() -> None:
    http = FakeHttp(_routes(**{za.TOKENS_URL: FakeResp(429)}))
    with pytest.raises(za.ZeppRateLimited):
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))


def test_network_error_hides_details() -> None:
    http = FakeHttp(_routes(**{za.TOKENS_URL: aiohttp.ClientConnectionError(f"boom {OK_LOCATION}")}))
    with pytest.raises(za.ZeppCannotConnect) as err:
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert "FAKE" not in str(err.value)


def test_step2_refused_is_zepp_changed() -> None:
    http = FakeHttp(_routes(**{za.LOGIN_URL: FakeResp(400, {})}))
    with pytest.raises(za.ZeppProtocolChanged):
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))


def test_empty_account_and_logout_still_called() -> None:
    http = FakeHttp(_routes(**{za.DEFAULT_API_HOST: FakeResp(200, {"items": []})}))
    with pytest.raises(za.ZeppNoDevices):
        run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    assert http.calls[-1][1] == za.LOGOUT_URL


def test_logout_failure_is_ignored() -> None:
    http = FakeHttp(_routes(**{za.LOGOUT_URL: aiohttp.ClientConnectionError("down")}))
    devices = run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    assert za.pick_device(devices, FAKE_ADDRESS) is not None


def test_regional_host_fallback_and_hostile_hosts_filtered() -> None:
    hostile = {**LOGIN_OK, "domains": [{"host": "api-mifit.zepp.com", "cnames": ["api-mifit.attacker.example", "api-mifit-de2.zepp.com"]}]}
    http = FakeHttp(_routes(**{
        za.LOGIN_URL: FakeResp(200, hostile),
        za.DEFAULT_API_HOST: FakeResp(404),
        "https://api-mifit-de2.zepp.com": FakeResp(200, DEVICES_OK),
    }))
    run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    hosts = [c[1] for c in http.calls]
    assert not any("attacker" in h for h in hosts)
    assert any(h.startswith("https://api-mifit-de2.zepp.com/") for h in hosts)


def test_short_or_empty_keys_rejected() -> None:
    devices = za.parse_devices({"items": [_item(FAKE_ADDRESS, "0011223344556677"), _item("AA:BB:CC:33:44:55", "0x" + FAKE_KEY_HEX)]})
    assert za.pick_device(devices, FAKE_ADDRESS) is None
    assert [d.address for d in za.devices_with_keys(devices)] == ["AA:BB:CC:33:44:55"]


def test_active_entry_preferred_on_duplicates() -> None:
    other = "ffeeddccbbaa99887766554433221100"
    devices = za.parse_devices({"items": [_item(FAKE_ADDRESS, other, 0), _item(FAKE_ADDRESS, FAKE_KEY_HEX, 1)]})
    picked = za.pick_device(devices, FAKE_ADDRESS)
    assert picked is not None and picked.auth_key == bytes.fromhex(FAKE_KEY_HEX)


def test_session_repr_hides_secrets() -> None:
    session = za.ZeppSession("1000000001", "FAKE-APP-TOKEN", "FAKE-LOGIN-TOKEN", (za.DEFAULT_API_HOST,))
    assert "FAKE" not in repr(session) and "1000000001" not in repr(session)


def test_every_request_is_https_to_zepp_without_redirects_or_tls_opt_out() -> None:
    """A redirect would carry the app token header or the login code to whatever host it names."""
    http = FakeHttp(_routes())
    run(za.async_fetch_devices(http, FAKE_EMAIL, FAKE_PASSWORD))
    assert len(http.calls) == 4
    for _method, url, kwargs in http.calls:
        assert za.host_allowed(url), url
        assert kwargs.get("allow_redirects") is False, url
        assert "ssl" not in kwargs and "verify_ssl" not in kwargs, url


def test_host_allowed_rejects_lookalikes() -> None:
    assert za.host_allowed("https://api-mifit.zepp.com/x")
    assert not za.host_allowed("http://api-mifit.zepp.com/x")
    assert not za.host_allowed("https://zepp.com.attacker.example/x")
    assert not za.host_allowed("https://evilzepp.com/x")
    assert not za.host_allowed("https://api-mifit.zepp.com@attacker.example/x")


def test_source_never_turns_off_certificate_checks() -> None:
    pkg = ROOT / "custom_components" / "amazfit_helio_ble"
    for name in ("zepp_account.py", "config_flow.py"):
        text = (pkg / name).read_text()
        assert "verify_ssl" not in text and "ssl=False" not in text, name
