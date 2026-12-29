"""Buttons for Amazfit Helio Strap BLE."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, LEFT_TO_PHONE
from .coordinator import HelioBleCoordinator
from .entity import HelioBleEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = [HelioRefreshButton(coordinator)]
    if coordinator.has_auth_key:
        entities.append(HelioVibrateWristButton(coordinator))
    async_add_entities(entities)


class HelioVibrateWristButton(HelioBleEntity, ButtonEntity):
    """Trigger a 2.5 s silent wrist haptic buzz over encrypted Zepp OS Endpoint 0x001A."""

    _attr_name = "Vibrate Wrist"
    _attr_icon = "mdi:vibrate"

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, "vibrate_wrist")

    async def async_press(self) -> None:
        await self.coordinator.async_vibrate_wrist(2.5)


class HelioRefreshButton(HelioBleEntity, ButtonEntity):
    """Trigger an immediate local BLE telemetry sync."""

    _attr_name = "Sync Now"
    _attr_icon = "mdi:sync"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, "sync_now")

    async def async_press(self) -> None:
        if self.coordinator.paused_for_phone:
            raise HomeAssistantError(LEFT_TO_PHONE)
        await self.coordinator.async_request_refresh()
