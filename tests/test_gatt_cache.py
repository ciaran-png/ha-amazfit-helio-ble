from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "custom_components" / "amazfit_helio_ble"))

from gatt_cache import (  # noqa: E402
    CACHE_RESET_RETRY_S,
    MAX_FAST_RETRIES,
    async_reset_gatt_cache,
    connection_carrier,
    describe_services,
    is_missing_characteristic,
    plan_reconnect,
)

ZEPP_READ = "00000017-0000-3512-2118-0009af100700"


class BleakError(Exception):
    """Stand-in for bleak.exc.BleakError (bleak is not installed in CI)."""


class BleakCharacteristicNotFoundError(BleakError):
    """Stand-in with the real class name, which is what the helper matches on."""


class FakeService:
    def __init__(self, uuid: str) -> None:
        self.uuid = uuid


class FakeClient:
    """A connected client whose cached service table lacks the Zepp characteristics."""

    def __init__(self, *, clear_result=True, clear_raises=None, clear_hangs=False) -> None:
        self.services = [FakeService("0000180f-0000-1000-8000-00805f9b34fb"), FakeService("0000180a-0000-1000-8000-00805f9b34fb")]
        self.is_connected = True
        self.clear_calls = 0
        self._clear_result = clear_result
        self._clear_raises = clear_raises
        self._clear_hangs = clear_hangs

    async def clear_cache(self) -> bool:
        self.clear_calls += 1
        if self._clear_hangs:
            await asyncio.sleep(3600)
        if self._clear_raises is not None:
            raise self._clear_raises
        return self._clear_result


def test_missing_characteristic_is_recognised_by_class_and_by_message() -> None:
    assert is_missing_characteristic(BleakCharacteristicNotFoundError(ZEPP_READ))
    assert is_missing_characteristic(BleakError(f"Characteristic {ZEPP_READ} was not found!"))
    assert is_missing_characteristic(RuntimeError("characteristic 0x0017 not found"))


def test_other_failures_are_not_treated_as_a_stale_table() -> None:
    assert not is_missing_characteristic(TimeoutError())
    assert not is_missing_characteristic(BleakError("Not connected"))
    assert not is_missing_characteristic(BleakError("session stalled: nothing received from the strap for 420s"))
    assert not is_missing_characteristic(OSError("device not found"))


def test_plan_resets_the_cache_and_retries_soon_a_few_times() -> None:
    err = BleakCharacteristicNotFoundError(ZEPP_READ)
    streak = 0
    for attempt in range(1, MAX_FAST_RETRIES + 1):
        reset, delay, streak = plan_reconnect(err, 60.0, streak)
        assert reset is True and delay == CACHE_RESET_RETRY_S and streak == attempt


def test_plan_falls_back_to_the_normal_backoff_when_resets_do_not_help() -> None:
    err = BleakCharacteristicNotFoundError(ZEPP_READ)
    reset, delay, streak = plan_reconnect(err, 60.0, MAX_FAST_RETRIES)
    assert reset is True and delay == 60.0 and streak == MAX_FAST_RETRIES + 1


def test_plan_never_lengthens_a_short_backoff() -> None:
    reset, delay, streak = plan_reconnect(BleakCharacteristicNotFoundError(ZEPP_READ), 2.0, 0)
    assert (reset, delay, streak) == (True, 2.0, 1)


def test_plan_leaves_other_failures_alone_and_ends_the_streak() -> None:
    assert plan_reconnect(BleakError("Not connected"), 20.0, 2) == (False, 20.0, 0)
    assert plan_reconnect(TimeoutError(), 40.0, 0) == (False, 40.0, 0)


def test_reset_calls_clear_cache_once_and_reports_the_result() -> None:
    client = FakeClient()
    assert asyncio.run(async_reset_gatt_cache(client)) is True
    assert client.clear_calls == 1
    assert asyncio.run(async_reset_gatt_cache(FakeClient(clear_result=False))) is False


def test_reset_never_raises() -> None:
    assert asyncio.run(async_reset_gatt_cache(FakeClient(clear_raises=BleakError("Not connected")))) is False
    assert asyncio.run(async_reset_gatt_cache(object())) is False


def test_reset_gives_up_on_a_hung_clear(monkeypatch) -> None:
    import gatt_cache

    monkeypatch.setattr(gatt_cache, "CLEAR_CACHE_TIMEOUT_S", 0.05)
    client = FakeClient(clear_hangs=True)
    assert asyncio.run(async_reset_gatt_cache(client)) is False
    assert client.clear_calls == 1


def test_describe_services_lists_what_the_table_holds() -> None:
    text = describe_services(FakeClient())
    assert text.startswith("2 services: ") and "0000180f" in text and ZEPP_READ not in text
    assert describe_services(object()) == "service table unavailable"

    class Empty:
        services = None

    assert describe_services(Empty()) == "0 services: none"


def test_connection_carrier_names_the_scanner_that_holds_the_link() -> None:
    class Scanner:
        name = "hallway-proxy"
        source = "AA:BB:CC:DD:EE:FF".replace("AA:BB:CC:DD:EE:FF", "proxy-source-id")

    client = FakeClient()
    assert connection_carrier(client) is None                      # nothing to go on: the caller falls back
    client._connected_scanner = Scanner()
    assert connection_carrier(client) == "hallway-proxy [proxy-source-id]"
    Scanner.name = "hallway-proxy (proxy-source-id)"
    assert connection_carrier(client) == "hallway-proxy (proxy-source-id)"
