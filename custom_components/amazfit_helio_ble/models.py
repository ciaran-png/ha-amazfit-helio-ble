"""State model for the Amazfit Helio Strap BLE integration."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass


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
    supported_endpoints: int = 0
