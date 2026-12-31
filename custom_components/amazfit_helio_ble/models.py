"""State model for the Amazfit Helio Strap BLE integration."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .protocol import HelioSleepNight, ZeppSetting


@dataclass
class HelioStrapState:
    """Live telemetry state for an Amazfit Helio Strap (Model A2445)."""

    address: str
    name: str = "Amazfit Helio Strap"
    manufacturer: str = "Amazfit"
    model: str = "A2445"
    hw_version: str | None = None
    fw_version: str | None = None

    rssi: int | None = None
    in_range: bool = False
    authenticated: bool = False
    # Time of the last successful read from the strap (poll or live stream session).
    last_sync: dt.datetime | None = None
    continuous_hr_enabled: bool = False

    heart_rate_bpm: int | None = None
    hrv_rmssd_ms: float | None = None
    resting_hr_bpm: int | None = None
    max_hr_bpm: int | None = None
    stress_score: int | None = None
    exertion_score: float | None = None
    aerobic_exertion: float | None = None
    anaerobic_exertion: float | None = None
    week_exertion_score: float | None = None

    steps: int | None = None
    distance_m: int | None = None
    calories_kcal: int | None = None
    movement_intensity: int | None = None
    activity_state: str | None = None
    minute_category: int | None = None
    worn_on_wrist: bool | None = None

    battery_pct: int | None = None
    is_charging: bool | None = None
    last_charge_pct: int | None = None
    is_asleep: bool | None = None

    skin_temperature_c: float | None = None
    # Newest reading of the blood oxygen log; read only while its sensor is enabled
    blood_oxygen_pct: int | None = None
    # The strap's own settings by group and code, as it reported them last. Only those the integration
    # can change are kept, and only if the strap gave them the type they are known to have.
    strap_settings: dict[tuple[int, int], ZeppSetting] = field(default_factory=dict)
    # The newest night the strap has analysed, and the averages of its other logs over that night.
    last_night: HelioSleepNight | None = None
    night_skin_temperature_c: float | None = None
    night_breathing_rate: float | None = None
    night_hrv_ms: float | None = None
    supported_endpoints: int = 0
