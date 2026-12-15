"""Recover when a connection comes back without the strap's Zepp characteristics.

Home Assistant keeps a device's GATT service table per Bluetooth adapter or proxy, and an
ESPHome proxy keeps its own copy as well. If that table is ever stored incomplete (for
example the link dropped while the services were being read), every later connection
through the same adapter "succeeds" and then fails on the first Zepp call with
"Characteristic ... was not found", until the strap happens to be picked up by another
adapter. Clearing the cached table makes the next connection read the services again.

This module has no Home Assistant or bleak imports so the decisions can be unit-tested.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

# After a cache reset the next connection re-reads the services, so retry soon.
CACHE_RESET_RETRY_S = 5.0
# If quick retries do not help, the cache was not the cause: go back to the normal backoff.
MAX_FAST_RETRIES = 3
CLEAR_CACHE_TIMEOUT_S = 10.0


def is_missing_characteristic(err: BaseException) -> bool:
    """True when a GATT call failed because the resolved service table lacks a characteristic."""
    if any(cls.__name__ == "BleakCharacteristicNotFoundError" for cls in type(err).__mro__):
        return True
    text = str(err)
    return "haracteristic" in text and "not found" in text


def plan_reconnect(err: BaseException, backoff_s: float, streak: int) -> tuple[bool, float, int]:
    """Decide what to do after a failed session.

    Returns (reset the cached service table, seconds to wait before the next attempt,
    new count of consecutive missing-characteristic failures).
    """
    if not is_missing_characteristic(err):
        return False, backoff_s, 0
    streak += 1
    delay = min(backoff_s, CACHE_RESET_RETRY_S) if streak <= MAX_FAST_RETRIES else backoff_s
    return True, delay, streak


def describe_services(client: Any) -> str:
    """Short, loggable summary of the service table a client resolved."""
    try:
        services = list(client.services or [])
    except Exception:  # noqa: BLE001 - a client without a resolved table raises here
        return "service table unavailable"
    uuids = sorted(str(getattr(service, "uuid", service)) for service in services)
    return f"{len(uuids)} services: {', '.join(uuids) or 'none'}"


def connection_carrier(client: Any) -> str | None:
    """Best effort: the adapter or proxy that carries this client's connection.

    Home Assistant's Bluetooth client wrapper keeps the scanner it connected through.
    The last advertisement's source is not the same thing: it only says who heard the
    strap last.
    """
    scanner = getattr(client, "_connected_scanner", None)
    if scanner is None:
        return None
    name = getattr(scanner, "name", None)
    source = getattr(scanner, "source", None)
    if name and source and str(source) not in str(name):
        return f"{name} [{source}]"
    return str(name or source) if (name or source) else None


async def async_reset_gatt_cache(client: Any) -> bool:
    """Clear the cached service table for this client's device. Best effort, never raises."""
    clear = getattr(client, "clear_cache", None)
    if clear is None:
        return False
    try:
        return bool(await asyncio.wait_for(clear(), timeout=CLEAR_CACHE_TIMEOUT_S))
    except Exception as err:  # noqa: BLE001 - reconnecting goes on whether or not this worked
        _LOGGER.debug("Clearing the cached GATT table failed: %s", err)
        return False
