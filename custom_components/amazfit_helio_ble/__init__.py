"""The Amazfit Helio Strap BLE integration."""
from __future__ import annotations

import logging
from collections import Counter
from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .backfill import STORE_VERSION, store_key
from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .frontend import async_register_card, async_unregister_card
from .migration import migrate_key_to_data

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_DUMP_SENSOR_LOG = "dump_sensor_log"
SERVICE_RESET_BLUETOOTH_CACHE = "reset_bluetooth_cache"
SERVICE_READ_STRAP_SETTINGS = "read_strap_settings"
ATTR_HOURS = "hours"
ATTR_DTYPE = "dtype"
ATTR_TIMEOUT = "timeout"
DUMP_SENSOR_LOG_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_HOURS, default=24.0): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=24.0 * 21)),
        vol.Optional(ATTR_DTYPE, default=1): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional(ATTR_TIMEOUT, default=180.0): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=900.0)),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions once for the whole integration.

    The card is registered from async_setup_entry, not here: Home Assistant
    also runs async_setup for a strap the user ignored, and that must not
    touch the dashboard resources.
    """

    async def _handle_dump_sensor_log(call: ServiceCall) -> ServiceResponse:
        coordinators: list[HelioBleCoordinator] = list(hass.data.get(DOMAIN, {}).values())
        if not coordinators:
            raise ServiceValidationError("No Amazfit Helio Strap is set up.")
        # With more than one strap configured, read the one that has a live session
        coordinator = next((c for c in coordinators if c.has_live_session), coordinators[0])
        dtype: int = call.data[ATTR_DTYPE]
        since = dt_util.now() - timedelta(hours=call.data[ATTR_HOURS])
        result: dict[str, Any] = await coordinator.async_dump_sensor_log(
            dtype, since, timeout_s=call.data[ATTR_TIMEOUT]
        )
        raw = bytes.fromhex(result["raw_hex"])
        result["raw_bytes"] = len(raw)
        if dtype == 0x01 and raw:
            histogram = Counter(raw[off] for off in range(0, (len(raw) // 8) * 8, 8))
            result["category_histogram"] = {f"0x{cat:02X}": n for cat, n in sorted(histogram.items())}
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_DUMP_SENSOR_LOG,
        _handle_dump_sensor_log,
        schema=DUMP_SENSOR_LOG_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def _handle_reset_bluetooth_cache(call: ServiceCall) -> None:
        coordinators: list[HelioBleCoordinator] = list(hass.data.get(DOMAIN, {}).values())
        if not coordinators:
            raise ServiceValidationError("No Amazfit Helio Strap is set up.")
        live = [c for c in coordinators if c.has_live_session]
        for coordinator in live or coordinators[:1]:
            await coordinator.async_reset_bluetooth_cache()

    hass.services.async_register(
        DOMAIN,
        SERVICE_RESET_BLUETOOTH_CACHE,
        _handle_reset_bluetooth_cache,
        schema=vol.Schema({}),
    )

    async def _handle_read_strap_settings(call: ServiceCall) -> ServiceResponse:
        coordinators: list[HelioBleCoordinator] = list(hass.data.get(DOMAIN, {}).values())
        if not coordinators:
            raise ServiceValidationError("No Amazfit Helio Strap is set up.")
        # With more than one strap configured: the one with a live session, else the first that has its key
        with_key = [c for c in coordinators if c.has_auth_key] or coordinators
        coordinator = next((c for c in with_key if c.has_live_session), with_key[0])
        return await coordinator.async_read_strap_settings()

    hass.services.async_register(
        DOMAIN,
        SERVICE_READ_STRAP_SETTINGS,
        _handle_read_strap_settings,
        schema=vol.Schema({}),
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Minor version 2: the strap key moves from options to data.

    Older versions read options first and fall back to data, so a downgrade still finds the key.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        data, options = migrate_key_to_data(dict(entry.data), dict(entry.options))
        hass.config_entries.async_update_entry(entry, data=data, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Amazfit Helio Strap from a config entry."""
    try:
        # Serves the card and adds its one resource once a strap exists. Safe to repeat
        # per strap; also puts the resource back if the last strap was removed and a new
        # one added in this run.
        await async_register_card(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not load the card", exc_info=True)
    coordinator = HelioBleCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.async_create_task(coordinator.async_request_refresh())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry cleanly: unload platforms first, then stop BLE coordinator."""
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await coordinator.async_stop()
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The last strap removed takes its dashboard resource with it, and each what was kept of it."""
    await async_unregister_card(hass, entry.entry_id)
    await Store[dict](hass, STORE_VERSION, store_key(entry.entry_id)).async_remove()
