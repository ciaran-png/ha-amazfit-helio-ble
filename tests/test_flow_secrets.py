"""The Zepp sign-in step keeps nothing but the strap key. All values are invented."""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import config_flow as cf  # noqa: E402
from custom_components.amazfit_helio_ble import zepp_account as za  # noqa: E402

FAKE_EMAIL = "strap.owner@example.invalid"
FAKE_PASSWORD = "not-a-real-password"
FAKE_ADDRESS = "AA:BB:CC:00:11:22"
FAKE_KEY = bytes.fromhex("00112233445566778899aabbccddeeff")


def _flow() -> cf.AmazfitHelioBleConfigFlow:
    flow = cf.AmazfitHelioBleConfigFlow()
    flow.hass = MagicMock()
    flow._address = FAKE_ADDRESS
    return flow


def _walk(obj: object) -> str:
    """Text of every attribute value on the flow."""
    out = []
    for value in vars(obj).values():
        out.append(repr(value))
    return "\n".join(out)


@pytest.mark.parametrize(
    "outcome",
    ["key", "wrong_password", "network", "unexpected"],
)
def test_flow_keeps_no_email_or_password(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outcome: str) -> None:
    caplog.set_level(logging.DEBUG)
    seen_session: list[object] = []

    async def fake_fetch(http: object, email: str, password: str) -> list[za.ZeppDevice]:
        seen_session.append(http)
        assert (email, password) == (FAKE_EMAIL, FAKE_PASSWORD)
        if outcome == "wrong_password":
            raise za.ZeppInvalidAuth(3, 10)
        if outcome == "network":
            raise za.ZeppCannotConnect()
        if outcome == "unexpected":
            raise RuntimeError(f"server said {FAKE_EMAIL} {FAKE_PASSWORD}")
        return [za.ZeppDevice(FAKE_ADDRESS, True, "999", FAKE_KEY)]

    shared = object()
    monkeypatch.setattr(cf, "async_fetch_devices", fake_fetch)
    monkeypatch.setattr(cf, "async_get_clientsession", lambda hass, **kw: (kw and pytest.fail(f"session options {kw}")) or shared)

    flow = _flow()
    asyncio.run(flow._fetch_key_from_zepp(FAKE_EMAIL, FAKE_PASSWORD))

    assert seen_session == [shared]  # Home Assistant's shared session, certificate checks on
    state = _walk(flow)
    assert FAKE_EMAIL not in state and FAKE_PASSWORD not in state
    assert FAKE_EMAIL not in caplog.text and FAKE_PASSWORD not in caplog.text
    if outcome == "key":
        assert flow._key == FAKE_KEY.hex() and flow._zepp_error is None
    else:
        assert flow._key is None and flow._zepp_error


def test_new_entry_data_holds_only_address_key_and_live_flag() -> None:
    src = (ROOT / "custom_components" / "amazfit_helio_ble" / "config_flow.py").read_text()
    assert "data={CONF_ADDRESS: self._address, CONF_AUTH_KEY: key, CONF_CONTINUOUS_HR: False}" in src
    assert "CONF_PASSWORD]" in src  # read once from the form
    assert "self._password" not in src and "self._email" not in src and "self._username" not in src
