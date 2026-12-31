"""Switches: the live 1 Hz heart-rate stream, leaving the strap to the phone app, and the strap's own settings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .entity import HelioBleEntity, HelioStrapSettingEntity, async_add_offered_settings
from .protocol import (
    ACTIVITY_DETECTION_ANY,
    CONFIG_GROUP_HEALTH,
    CONFIG_GROUP_WORKOUT,
    HEALTH_ACTIVITY_HEART_RATE,
    HEALTH_HEART_HEALTH_MONITORING,
    HEALTH_HEART_HEALTH_QUIET_IN_SLEEP,
    HEALTH_INACTIVITY_WARNINGS,
    HEALTH_RELAXATION_REMINDER,
    HEALTH_SLEEP_BREATHING,
    HEALTH_SLEEP_HIGH_ACCURACY,
    HEALTH_SPO2_ALL_DAY_MONITORING,
    HEALTH_STRESS_MONITORING,
    WORKOUT_DETECTION_TYPES,
    ZeppSetting,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = [HelioContinuousHeartRateSwitch(coordinator)]
    if coordinator.has_auth_key:  # without the key Home Assistant is no hindrance to the phone
        entities.append(HelioPhonePauseSwitch(coordinator))
    async_add_entities(entities)
    if coordinator.has_auth_key:  # the strap's settings are behind the session its key opens
        async_add_offered_settings(
            coordinator,
            entry,
            async_add_entities,
            [
                *(HelioSettingSwitch(coordinator, desc) for desc in SETTING_SWITCHES),
                HelioActivityDetectionSwitch(coordinator),
            ],
        )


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


@dataclass(frozen=True, kw_only=True)
class HelioSettingSwitchDescription(SwitchEntityDescription):
    """A setting of the strap that is on or off."""

    group: int = CONFIG_GROUP_HEALTH
    code: int
    entity_category: EntityCategory | None = EntityCategory.CONFIG


SETTING_SWITCHES: tuple[HelioSettingSwitchDescription, ...] = (
    HelioSettingSwitchDescription(
        key="blood_oxygen_monitoring",
        name="Blood Oxygen Monitoring",
        code=HEALTH_SPO2_ALL_DAY_MONITORING,
    ),
    HelioSettingSwitchDescription(
        key="sleep_breathing_monitoring",
        name="Sleep Breathing Monitoring",
        code=HEALTH_SLEEP_BREATHING,
    ),
    HelioSettingSwitchDescription(
        key="high_accuracy_sleep",
        name="High Accuracy Sleep Monitoring",
        code=HEALTH_SLEEP_HIGH_ACCURACY,
    ),
    HelioSettingSwitchDescription(
        key="stress_monitoring",
        name="Stress Monitoring",
        code=HEALTH_STRESS_MONITORING,
    ),
    HelioSettingSwitchDescription(
        key="activity_heart_rate",
        name="Activity Heart Rate Monitoring",
        code=HEALTH_ACTIVITY_HEART_RATE,
    ),
    HelioSettingSwitchDescription(
        key="heart_health_monitoring",
        name="Heart Health Monitoring",
        code=HEALTH_HEART_HEALTH_MONITORING,
    ),
    # Reminders and alerts vibrate on the wrist: their entities have to be enabled first
    HelioSettingSwitchDescription(
        key="heart_health_quiet_in_sleep",
        name="Heart Health Quiet in Sleep",
        code=HEALTH_HEART_HEALTH_QUIET_IN_SLEEP,
        entity_registry_enabled_default=False,
    ),
    HelioSettingSwitchDescription(
        key="relaxation_reminder",
        name="Relaxation Reminder",
        code=HEALTH_RELAXATION_REMINDER,
        entity_registry_enabled_default=False,
    ),
    HelioSettingSwitchDescription(
        key="inactivity_reminder",
        name="Inactivity Reminder",
        code=HEALTH_INACTIVITY_WARNINGS,
        entity_registry_enabled_default=False,
    ),
)

ACTIVITY_DETECTION = HelioSettingSwitchDescription(
    key="activity_detection",
    name="Automatic Activity Detection",
    group=CONFIG_GROUP_WORKOUT,
    code=WORKOUT_DETECTION_TYPES,
)


class HelioSettingSwitch(HelioStrapSettingEntity, SwitchEntity):
    """A setting of the strap that is on or off."""

    entity_description: HelioSettingSwitchDescription

    def __init__(self, coordinator: HelioBleCoordinator, desc: HelioSettingSwitchDescription) -> None:
        super().__init__(coordinator, desc.key, desc.group, desc.code)
        self.entity_description = desc

    @property
    def is_on(self) -> bool | None:
        setting = self.setting
        return bool(setting.value) if setting is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_change(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_change(False)


class HelioActivityDetectionSwitch(HelioSettingSwitch):
    """Which activities the strap detects by itself: a list, of which this strap allows one entry.

    That entry stands for any activity. On is a list with it, off an empty list. A strap that
    allows other entries has a choice an on-off switch would overwrite, so it gets no switch.
    """

    def __init__(self, coordinator: HelioBleCoordinator) -> None:
        super().__init__(coordinator, ACTIVITY_DETECTION)

    @staticmethod
    def is_offered(setting: ZeppSetting) -> bool:
        return setting.allowed == (ACTIVITY_DETECTION_ANY,)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_change((ACTIVITY_DETECTION_ANY,))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_change(())
