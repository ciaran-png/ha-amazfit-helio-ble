"""Every field that takes a secret is masked on screen, and a typed secret is never shown back.

Values are invented.
"""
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

from homeassistant.config_entries import (  # noqa: E402
    SOURCE_BLUETOOTH,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
)
from homeassistant.const import CONF_PASSWORD  # noqa: E402
from homeassistant.helpers.selector import TextSelector, TextSelectorType  # noqa: E402

from custom_components.amazfit_helio_ble import config_flow as cf  # noqa: E402
from custom_components.amazfit_helio_ble.const import CONF_AUTH_KEY  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"
# Not a valid key (too short), so the form comes back with an error.
TYPED_SECRET = "abcdef-not-a-real-strap-key"

ALL_SOURCES = [SOURCE_BLUETOOTH, SOURCE_USER, SOURCE_REAUTH, SOURCE_RECONFIGURE]


def _flow(source: str) -> cf.AmazfitHelioBleConfigFlow:
    flow = cf.AmazfitHelioBleConfigFlow()
    flow.hass = MagicMock()
    flow.context = {"source": source, "entry_id": "e1"}
    flow.handler = "amazfit_helio_ble"
    flow.flow_id = "f1"
    flow._address = FAKE_ADDRESS
    return flow


def _selector(result: dict, field: str) -> TextSelector:
    for marker, selector in result["data_schema"].schema.items():
        if str(marker) == field:
            assert isinstance(selector, TextSelector), f"{field} is not a text field"
            return selector
    raise AssertionError(f"{field} is not on the form")


@pytest.mark.parametrize("source", ALL_SOURCES)
def test_strap_key_field_is_a_password_field(source: str) -> None:
    """Setup, reconfigure and reauth all reach the same paste_key form."""
    result = asyncio.run(_flow(source).async_step_paste_key())
    assert result["step_id"] == "paste_key"
    config = _selector(result, CONF_AUTH_KEY).config
    assert config["type"] == TextSelectorType.PASSWORD
    assert config["autocomplete"] == "off"


@pytest.mark.parametrize("source", ALL_SOURCES)
def test_zepp_password_field_is_a_password_field(source: str) -> None:
    result = asyncio.run(_flow(source).async_step_zepp_sign_in())
    config = _selector(result, CONF_PASSWORD).config
    assert config["type"] == TextSelectorType.PASSWORD


@pytest.mark.parametrize("source", ALL_SOURCES)
def test_a_typed_key_is_never_shown_back(source: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    result = asyncio.run(_flow(source).async_step_paste_key({CONF_AUTH_KEY: TYPED_SECRET}))
    assert result["errors"] == {CONF_AUTH_KEY: "invalid_auth_key"}
    shown = repr(result.get("errors")) + repr(result.get("description_placeholders"))
    assert TYPED_SECRET not in shown
    assert TYPED_SECRET not in caplog.text


def test_no_text_field_in_the_flows_is_left_unmasked_by_accident() -> None:
    """Only the email field may be a visible text field. Catches a new secret field added later."""
    src = (ROOT / "custom_components" / "amazfit_helio_ble" / "config_flow.py").read_text()
    assert src.count("TextSelector(") == 3  # email, Zepp password, strap key
    assert src.count("TextSelectorType.PASSWORD") == 2
    assert src.count("TextSelectorType.EMAIL") == 1
