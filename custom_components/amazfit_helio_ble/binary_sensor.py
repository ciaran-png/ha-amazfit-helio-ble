"""Binary sensors for Amazfit Helio Strap BLE."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .backfill import BINARY_SENSOR_KEYS, PastValue
from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .entity import HelioBleEntity
from .models import HelioStrapState


@dataclass(frozen=True, kw_only=True)
class HelioBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[HelioStrapState], bool | None]
    requires_auth: bool = False


BINARY_SENSORS: tuple[HelioBinarySensorDescription, ...] = (
    HelioBinarySensorDescription(
        key="worn_on_wrist",
        name="Worn on Wrist",
        icon="mdi:watch",
        requires_auth=True,
        value_fn=lambda s: s.worn_on_wrist,
    ),
    HelioBinarySensorDescription(
        key="asleep",
        name="Asleep",
        icon="mdi:sleep",
        requires_auth=True,
        value_fn=lambda s: s.is_asleep,
    ),
    HelioBinarySensorDescription(
        key="charging",
        name="Charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        requires_auth=True,
        value_fn=lambda s: s.is_charging,
    ),
    HelioBinarySensorDescription(
        key="in_range",
        name="In Bluetooth Range",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.in_range,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        HelioBleBinarySensor(coordinator, desc)
        for desc in BINARY_SENSORS
        if not desc.requires_auth or coordinator.has_auth_key
    ]
    async_add_entities(entities)


class HelioBleBinarySensor(HelioBleEntity, BinarySensorEntity):
    """Binary sensor for Amazfit Helio Strap state."""

    entity_description: HelioBinarySensorDescription

    def __init__(self, coordinator: HelioBleCoordinator, desc: HelioBinarySensorDescription) -> None:
        super().__init__(coordinator, desc.key)
        self.entity_description = desc

    async def async_added_to_hass(self) -> None:
        """Have the history filled from the strap's per-minute log."""
        await super().async_added_to_hass()
        fill = self.coordinator.fill
        key = self.entity_description.key
        if fill is not None and key in BINARY_SENSOR_KEYS:
            self.async_on_remove(fill.async_add_sink(key, self))

    def past_state(self, value: PastValue) -> str | None:
        """Return the state the binary sensor had with a value from the past."""
        if value is None:
            return STATE_UNKNOWN
        return STATE_ON if value else STATE_OFF

    def past_attributes(self, attributes: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return the attributes of now: none of them only describes now."""
        return attributes

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.state)
