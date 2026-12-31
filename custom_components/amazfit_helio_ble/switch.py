"""Switches: the live 1 Hz heart-rate stream, leaving the strap to the phone app, and its blood oxygen monitoring."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .entity import HelioBleEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = [HelioContinuousHeartRateSwitch(coordinator)]
    if coordinator.has_auth_key:  # without the key Home Assistant is no hindrance to the phone
        entities.append(HelioPhonePauseSwitch(coordinator))
        # The strap's settings are behind the session its key opens
        entities.append(HelioBloodOxygenMonitoringSwitch(coordinator))
    async_add_entities(entities)


class HelioContinuousHeartRateSwitch(HelioBleEntity, SwitchEntity):
    """Toggle continuous 1 Hz heart-rate & instant sleep-onset streaming."""

    _attr_name = "Continuous 1 Hz Stream"
    _attr_icon = "mdi:heart-flash"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, "continuous_hr")

    @property
    def is_on(self) -> bool:
        return self.coordinator.state.continuous_hr_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_continuous_hr(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_continuous_hr(False)


class HelioPhonePauseSwitch(HelioBleEntity, SwitchEntity):
    """Leave the strap to the phone app. It turns itself off again after a quarter of an hour."""

    _attr_name = "Pause for Phone App"
    _attr_icon = "mdi:cellphone-link"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, "phone_pause")

    @property
    def is_on(self) -> bool:
        return self.coordinator.paused_for_phone

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_pause_for_phone()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.async_resume_after_phone()


class HelioBloodOxygenMonitoringSwitch(HelioBleEntity, SwitchEntity):
    """The strap's own setting for taking blood oxygen readings through the day.

    The strap takes blood oxygen readings through the day only while this is on. Unavailable until
    the strap has said what the setting is, and for a strap that has no such setting.
    """

    _attr_name = "Blood Oxygen Monitoring"
    _attr_icon = "mdi:water-check"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, "blood_oxygen_monitoring")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.state.blood_oxygen_monitoring is not None

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.state.blood_oxygen_monitoring

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_blood_oxygen_monitoring(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_blood_oxygen_monitoring(False)
