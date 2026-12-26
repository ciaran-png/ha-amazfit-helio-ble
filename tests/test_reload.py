"""One reload for a changed key or option, and no warning in the log about how it is asked for.

Home Assistant warns about an integration that both listens for changes to its entry and reloads
the entry from the setup dialog: the entry is then reloaded twice. Every address here is invented.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")
pytest.importorskip("pytest_homeassistant")

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from pytest_homeassistant.common import MockConfigEntry  # noqa: E402

import custom_components.amazfit_helio_ble as integration  # noqa: E402
from custom_components.amazfit_helio_ble import config_flow as cf  # noqa: E402
from custom_components.amazfit_helio_ble.const import (  # noqa: E402
    CONF_AUTH_KEY,
    CONF_CONTINUOUS_HR,
    CONF_POLL_INTERVAL,
    DOMAIN,
)

FAKE_ADDRESS = "AA:BB:CC:00:11:22"
OLD_KEY = "00112233445566778899aabbccddeeff"


async def _loaded_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Run the integration's own setup, with Bluetooth and the platforms left out."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=FAKE_ADDRESS,
        data={"address": FAKE_ADDRESS, CONF_AUTH_KEY: OLD_KEY},
        options={CONF_POLL_INTERVAL: 180},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    coordinator = MagicMock(async_start=AsyncMock(), async_request_refresh=AsyncMock())
    with (
        patch.object(integration, "HelioBleCoordinator", return_value=coordinator),
        patch.object(integration, "async_register_card", AsyncMock()),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        assert await integration.async_setup_entry(hass, entry)
        await hass.async_block_till_done()
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


async def test_a_key_changed_with_reconfigure_reloads_once(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await _loaded_entry(hass)
    flow = cf.AmazfitHelioBleConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "f1"
    flow.context = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    flow._address = FAKE_ADDRESS
    with patch.object(hass.config_entries, "async_reload", AsyncMock(return_value=True)) as reload:
        result = await flow.async_step_heart_rate_only()
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_AUTH_KEY] == ""
    assert reload.await_count == 1
    assert "update listener" not in caplog.text


async def test_a_changed_option_reloads_once_and_the_switch_does_not(hass: HomeAssistant) -> None:
    entry = await _loaded_entry(hass)
    flow = cf.AmazfitHelioBleOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id
    with patch.object(hass.config_entries, "async_reload", AsyncMock(return_value=True)) as reload:
        # What the Continuous 1 Hz Stream switch does
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CONTINUOUS_HR: True})
        await hass.async_block_till_done()
        assert reload.await_count == 0

        result = await flow.async_step_init({CONF_CONTINUOUS_HR: True, CONF_POLL_INTERVAL: 60})
        await hass.config_entries.options.async_finish_flow(flow, result)
        await hass.async_block_till_done()
    assert entry.options[CONF_POLL_INTERVAL] == 60
    assert reload.await_count == 1
