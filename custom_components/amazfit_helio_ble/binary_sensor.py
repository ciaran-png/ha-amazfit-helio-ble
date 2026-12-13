"""Binary sensors for Amazfit Helio Strap BLE."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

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

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.state)
