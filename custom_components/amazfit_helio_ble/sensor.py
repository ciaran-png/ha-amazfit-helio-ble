"""Sensors for Amazfit Helio Strap BLE."""
from __future__ import annotations

from collections.abc import Callable, Mapping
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
    STATE_UNKNOWN,
    EntityCategory,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfLength,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import FLOAT_PRECISION
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .backfill import SENSOR_KEYS, PastValue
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


def _stage_attributes(state: HelioStrapState) -> dict[str, Any] | None:
    """The night stage by stage, for cards and templates."""
    if state.last_night is None:
        return None
    return {
        "stages": [
            {"stage": s.stage, "start": s.start.isoformat(), "end": s.end.isoformat()}
            for s in state.last_night.stages
        ]
    }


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
        key="week_exertion_score",
        name="7-Day Exertion",
        icon="mdi:calendar-week",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        requires_auth=True,
        value_fn=lambda s: s.week_exertion_score,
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
        key="skin_temperature",
        name="Skin Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        icon="mdi:thermometer",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.skin_temperature_c,
    ),
    HelioSensorDescription(
        key="blood_oxygen",
        name="Blood Oxygen",
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:water-percent",
        state_class=SensorStateClass.MEASUREMENT,
        # Experimental: decoded from a log shared by one user. Its log is read only while enabled.
        entity_registry_enabled_default=False,
        requires_auth=True,
        value_fn=lambda s: s.blood_oxygen_pct,
    ),
    HelioSensorDescription(
        key="sleep_score",
        name="Sleep Score",
        icon="mdi:sleep",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.score if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_duration",
        name="Sleep Duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:bed-clock",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.asleep_min if s.last_night else None,
        attrs_fn=_stage_attributes,
    ),
    HelioSensorDescription(
        key="sleep_light",
        name="Light Sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:sleep",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.light_min if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_deep",
        name="Deep Sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:sleep",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.deep_min if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_rem",
        name="REM Sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:sleep",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.rem_min if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_awake",
        name="Awake During Sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:sleep-off",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.last_night.awake_min if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_start",
        name="Fell Asleep",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:weather-night",
        requires_auth=True,
        value_fn=lambda s: s.last_night.start if s.last_night else None,
    ),
    HelioSensorDescription(
        key="sleep_end",
        name="Woke Up",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:weather-sunset-up",
        requires_auth=True,
        value_fn=lambda s: s.last_night.end if s.last_night else None,
    ),
    HelioSensorDescription(
        key="night_skin_temperature",
        name="Sleep Skin Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        icon="mdi:thermometer",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.night_skin_temperature_c,
    ),
    HelioSensorDescription(
        key="night_breathing_rate",
        name="Sleep Breathing Rate",
        native_unit_of_measurement="br/min",
        icon="mdi:lungs",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.night_breathing_rate,
    ),
    HelioSensorDescription(
        key="night_hrv",
        name="Sleep HRV",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        icon="mdi:waveform",
        state_class=SensorStateClass.MEASUREMENT,
        requires_auth=True,
        value_fn=lambda s: s.night_hrv_ms,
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


_NOW: Any = object()


class HelioBleSensor(HelioBleEntity, SensorEntity):
    """Representation of an Amazfit Helio Strap telemetry sensor."""

    entity_description: HelioSensorDescription
    # Up to a hundred entries a night: shown, but not written to the recorder.
    _unrecorded_attributes = frozenset({"stages"})

    def __init__(self, coordinator: HelioBleCoordinator, desc: HelioSensorDescription) -> None:
        super().__init__(coordinator, desc.key)
        self.entity_description = desc
        # In place of a past value: the sensor shows what the strap says now
        self._past: Any = _NOW

    async def async_added_to_hass(self) -> None:
        """Have the history of the sensor filled from the strap's logs."""
        await super().async_added_to_hass()
        fill = self.coordinator.fill
        key = self.entity_description.key
        if fill is not None and key in SENSOR_KEYS:
            self.async_on_remove(fill.async_add_sink(key, self))

    @property
    def native_value(self) -> Any:
        if self._past is not _NOW:
            return self._past
        return self.entity_description.value_fn(self.coordinator.state)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs_fn = self.entity_description.attrs_fn
        return attrs_fn(self.coordinator.state) if attrs_fn is not None else None

    def past_state(self, value: PastValue) -> str | None:
        """Return the state the sensor would have with a value from the past.

        Home Assistant works it out as it does for the value of now, in the unit the sensor is
        set to, so that a past state reads like the ones next to it.
        """
        self._past = value
        try:
            state = self.state
        except ValueError:
            # Not a value this sensor can have, as a label it does not list
            return None
        finally:
            self._past = _NOW
        if state is None:
            return STATE_UNKNOWN
        if isinstance(state, float):
            return f"{state:.{FLOAT_PRECISION}}"
        return str(state)

    def past_attributes(self, attributes: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return the attributes of now without those that only describe now."""
        of_now = self.extra_state_attributes
        if not of_now:
            return attributes
        return {key: value for key, value in attributes.items() if key not in of_now}
