"""Constants for the Amazfit Helio Strap BLE integration."""
from __future__ import annotations

DOMAIN = "amazfit_helio_ble"

CONF_AUTH_KEY = "auth_key"
CONF_CONTINUOUS_HR = "continuous_hr"
CONF_POLL_INTERVAL = "poll_interval"

DEFAULT_NAME = "Amazfit Helio Strap"
DEFAULT_POLL_INTERVAL = 180
MIN_POLL_INTERVAL = 30
MAX_POLL_INTERVAL = 3600

LEFT_TO_PHONE = "The strap is left to your phone right now. Turn off Pause for Phone App first."

UUID_CHAR_HW_REV = "00002a27-0000-1000-8000-00805f9b34fb"
UUID_CHAR_FW_REV = "00002a28-0000-1000-8000-00805f9b34fb"
