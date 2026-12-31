"""Selects: the strap's own settings that take one of a few values."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .entity import HelioStrapSettingEntity, async_add_offered_settings
from .protocol import (
    CONFIG_GROUP_HEALTH,
    HEALTH_HEART_RATE_ALL_DAY,
    HEALTH_HIGH_HEART_RATE_ALERT,
    HEALTH_LOW_HEART_RATE_ALERT,
    HEALTH_SPO2_LOW_ALERT,
    ZeppSetting,
)


@dataclass(frozen=True, kw_only=True)
class HelioSettingSelectDescription(SelectEntityDescription):
    """A setting of the strap that takes one of a few values.

    `labels` has the values with a known meaning. Offered are the ones the strap lists as allowed.
    """

    group: int = CONFIG_GROUP_HEALTH
    code: int
    labels: dict[int, str]
    entity_category: EntityCategory | None = EntityCategory.CONFIG


SETTING_SELECTS: tuple[HelioSettingSelectDescription, ...] = (
    HelioSettingSelectDescription(
        key="heart_rate_interval",
        name="All-Day Heart Rate Interval",
        code=HEALTH_HEART_RATE_ALL_DAY,
        labels={
            254: "continuous",
            1: "every_minute",
            5: "every_5_minutes",
            10: "every_10_minutes",
            30: "every_30_minutes",
            0: "off",
        },
    ),
    # Alerts vibrate on the wrist: their entities have to be enabled first
    HelioSettingSelectDescription(
        key="high_heart_rate_alert",
        name="High Heart Rate Alert",
        code=HEALTH_HIGH_HEART_RATE_ALERT,
        labels={0: "off", **{bpm: f"above_{bpm}" for bpm in range(100, 160, 10)}},
        entity_registry_enabled_default=False,
    ),
    HelioSettingSelectDescription(
        key="low_heart_rate_alert",
        name="Low Heart Rate Alert",
        code=HEALTH_LOW_HEART_RATE_ALERT,
        labels={0: "off", **{bpm: f"below_{bpm}" for bpm in (40, 45, 50)}},
        entity_registry_enabled_default=False,
    ),
    HelioSettingSelectDescription(
        key="low_blood_oxygen_alert",
        name="Low Blood Oxygen Alert",
        code=HEALTH_SPO2_LOW_ALERT,
        labels={0: "off", **{percent: f"below_{percent}" for percent in (80, 85, 90)}},
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    if coordinator.has_auth_key:  # the strap's settings are behind the session its key opens
        async_add_offered_settings(
            coordinator,
            entry,
            async_add_entities,
            [HelioSettingSelect(coordinator, desc) for desc in SETTING_SELECTS],
        )


class HelioSettingSelect(HelioStrapSettingEntity, SelectEntity):
    """A setting of the strap that takes one of a few values, as the strap lists them."""

    entity_description: HelioSettingSelectDescription

    def __init__(self, coordinator: HelioBleCoordinator, desc: HelioSettingSelectDescription) -> None:
        super().__init__(coordinator, desc.key, desc.group, desc.code)
        self.entity_description = desc

    @staticmethod
    def is_offered(setting: ZeppSetting) -> bool:
        return bool(setting.allowed)

    @property
    def options(self) -> list[str]:
        setting = self.setting
        allowed = setting.allowed if setting is not None and setting.allowed is not None else ()
        return [label for value, label in self.entity_description.labels.items() if value in allowed]

    @property
    def current_option(self) -> str | None:
        setting = self.setting
        return self.entity_description.labels.get(setting.value) if setting is not None else None

    async def async_select_option(self, option: str) -> None:
        # Home Assistant has checked that it is one of the options
        value = next(value for value, label in self.entity_description.labels.items() if label == option)
        await self._async_change(value)
