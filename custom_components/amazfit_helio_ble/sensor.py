"""Sensors for Amazfit Helio Strap BLE."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfLength,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .entity import HelioBleEntity
from .models import HelioStrapState
from .protocol import ACTIVITY_STATE_OPTIONS


@dataclass(frozen=True, kw_only=True)
class HelioSensorDescription(SensorEntityDescription):
    value_fn: Callable[[HelioStrapState], Any]
    attrs_fn: Callable[[HelioStrapState], dict[str, Any] | None] | None = None
    requires_auth: bool = False


SENSORS: tuple[HelioSensorDescription, ...] = (
    HelioSensorDescription(
        key="heart_rate",
        name="Heart Rate",
        native_unit_of_measurement="bpm",
        icon="mdi:heart-pulse",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.heart_rate_bpm,
    ),
    HelioSensorDescription(
        key="hrv_rmssd",
        name="HRV (RMSSD)",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        icon="mdi:waveform",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.hrv_rmssd_ms,
    ),
    HelioSensorDescription(
        key="resting_heart_rate",
        name="Resting Heart Rate Baseline",
        native_unit_of_measurement="bpm",
        icon="mdi:heart-outline",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.resting_hr_bpm,
    ),
    HelioSensorDescription(
        key="stress_score",
        name="Stress Score",
        icon="mdi:head-cog-outline",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.stress_score,
    ),
    HelioSensorDescription(
        key="exertion_score",
        name="Daily Exertion",
        icon="mdi:lightning-bolt",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        requires_auth=True,
        value_fn=lambda s: s.exertion_score,
    ),
    HelioSensorDescription(
        key="steps",
        name="Steps",
        native_unit_of_measurement="steps",
        icon="mdi:shoe-print",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_auth=True,
        value_fn=lambda s: s.steps,
    ),
    HelioSensorDescription(
        key="distance",
        name="Distance",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.METERS,
        icon="mdi:map-marker-distance",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_auth=True,
        value_fn=lambda s: s.distance_m,
    ),
    HelioSensorDescription(
        key="active_calories",
        name="Active Calories",
        native_unit_of_measurement="kcal",
        icon="mdi:fire",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_auth=True,
        value_fn=lambda s: s.calories_kcal,
    ),
    HelioSensorDescription(
        key="movement_intensity",
        name="Movement Intensity",
        icon="mdi:motion-sensor",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.movement_intensity,
    ),
    HelioSensorDescription(
        key="activity_state",
        name="Activity State",
        device_class=SensorDeviceClass.ENUM,
        options=list(ACTIVITY_STATE_OPTIONS),
        icon="mdi:account-clock-outline",
        requires_auth=True,
        value_fn=lambda s: s.activity_state,
        # The strap's own per-minute category byte, so an unmapped code is visible instead of hidden
        attrs_fn=lambda s: (
            {"raw_category": f"0x{s.minute_category:02X}"} if s.minute_category is not None else None
        ),
    ),
    HelioSensorDescription(
        key="battery",
        name="Battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.battery_pct,
    ),
    HelioSensorDescription(
        key="last_charge_level",
        name="Last Charge Level",
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:battery-charging-100",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_auth=True,
        value_fn=lambda s: s.last_charge_pct,
    ),
    HelioSensorDescription(
        key="last_sync",
        name="Last Sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:sync",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.last_sync,
    ),
    HelioSensorDescription(
        key="rssi",
        name="Signal Strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.rssi,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HelioBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        HelioBleSensor(coordinator, desc)
        for desc in SENSORS
        if not desc.requires_auth or coordinator.has_auth_key
    ]
    async_add_entities(entities)


class HelioBleSensor(HelioBleEntity, SensorEntity):
    """Representation of an Amazfit Helio Strap telemetry sensor."""

    entity_description: HelioSensorDescription

    def __init__(self, coordinator: HelioBleCoordinator, desc: HelioSensorDescription) -> None:
        super().__init__(coordinator, desc.key)
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.state)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs_fn = self.entity_description.attrs_fn
        return attrs_fn(self.coordinator.state) if attrs_fn is not None else None
