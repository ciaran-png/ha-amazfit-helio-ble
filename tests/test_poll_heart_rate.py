"""In polling mode the heart rate comes from the strap's 1-second log only while it is current.

The log read looks back 15 minutes, so its newest sample can be the last one taken before the
strap came off. These tests run one poll with canned replies in place of the strap. Every address
here is invented.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import struct
import sys
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402
from custom_components.amazfit_helio_ble.protocol import parse_minute_records_01  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"
# Home Assistant's clock at the poll, in a zone that is not UTC.
NOW = dt.datetime(2026, 12, 20, 21, 30, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5)))

# Per-minute records as the strap sends them: category, intensity, steps, average heart rate, 4 more bytes.
MINUTE_WORN_64_BPM = "5000004005070000"
MINUTE_NOT_WORN = "530000ff05000000"
MINUTE_ON_CHARGER = "760000ff05000000"


@pytest.fixture(autouse=True)
def _fixed_clock_and_no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_pause(_delay: float) -> None:
        return None

    monkeypatch.setattr(co.dt_util, "now", lambda: NOW)
    monkeypatch.setattr(co.asyncio, "sleep", no_pause)


def _hr_log(*samples: tuple[float, int]) -> bytes:
    """A 0x4C reply: (seconds before the poll, bpm) pairs, oldest first."""
    at_poll = int(NOW.timestamp())
    return zlib.compress(b"".join(struct.pack("<IB", at_poll - int(age), bpm) for age, bpm in samples))


def _poll(state: HelioStrapState, minute_hex: str, hr_log: bytes, *, night_logs: bool = True) -> HelioStrapState:
    """Run one poll of the extended metrics against canned replies and return the state."""

    async def bucket(_client: object, _codec: object, dtype: int, _since: dt.datetime) -> bytes:
        return hr_log if dtype == 0x4C else b""

    async def go() -> None:
        coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
        coord.state = state
        coord._fetch_lock = asyncio.Lock()
        coord._last_sleep_push_mono = float("-inf")
        coord._send_zepp = AsyncMock()
        coord._fetch_latest_minute_records = AsyncMock(
            return_value=parse_minute_records_01(bytes.fromhex(minute_hex))
        )
        coord._fetch_4b_bucket = bucket
        coord._poll_skin_temperature = AsyncMock()
        coord._poll_last_night = AsyncMock()
        coord._poll_blood_oxygen = AsyncMock()
        coord.async_update_listeners = MagicMock()
        order: list[str] = []
        coord.async_update_listeners.side_effect = lambda: order.append("listeners")
        coord._poll_skin_temperature.side_effect = lambda *_: order.append("skin temperature")
        coord._poll_last_night.side_effect = lambda *_: order.append("night")
        coord._poll_blood_oxygen.side_effect = lambda *_: order.append("blood oxygen")
        await coord._poll_extended_zepp_metrics(MagicMock(), MagicMock(), night_logs=night_logs)
        # The live values go out first, then the slower logs, then the listeners hear of those too
        # Blood oxygen is optional and comes last, so that it cannot hold up the others
        assert order == [
            "listeners",
            "skin temperature",
            *(["night"] if night_logs else []),
            "blood oxygen",
            "listeners",
        ]
        assert coord._poll_skin_temperature.await_args.args[2] == NOW

    asyncio.run(go())
    return state


def _state(**fields: object) -> HelioStrapState:
    return HelioStrapState(address=FAKE_ADDRESS, **fields)


@pytest.mark.parametrize("minute_hex", [MINUTE_NOT_WORN, MINUTE_ON_CHARGER])
def test_strap_that_is_not_worn_shows_no_heart_rate(minute_hex: str) -> None:
    # Taken off 40 seconds ago: the log still ends with the last reading on the wrist.
    state = _poll(_state(heart_rate_bpm=71, worn_on_wrist=True), minute_hex, _hr_log((90, 70), (40, 71)))
    assert state.worn_on_wrist is False
    assert state.heart_rate_bpm is None


def test_not_worn_is_remembered_when_the_minute_log_cannot_be_read() -> None:
    state = _poll(_state(heart_rate_bpm=None, worn_on_wrist=False), "", _hr_log((40, 71)))
    assert state.heart_rate_bpm is None


def test_old_sample_is_not_shown_as_the_current_heart_rate() -> None:
    # Worn, but the log stopped ten minutes ago: the minute record is the newer reading.
    state = _poll(_state(), MINUTE_WORN_64_BPM, _hr_log((660, 118), (600, 120)))
    assert state.worn_on_wrist is True
    assert state.heart_rate_bpm == 64


def test_old_sample_leaves_the_heart_rate_alone_when_nothing_newer_was_read() -> None:
    state = _poll(_state(heart_rate_bpm=58), "", _hr_log((600, 120)))
    assert state.heart_rate_bpm == 58


@pytest.mark.parametrize("age_s", [200, 900, -200])
def test_sample_more_than_three_minutes_from_now_is_not_used(age_s: int) -> None:
    state = _poll(_state(), MINUTE_WORN_64_BPM, _hr_log((age_s, 120)))
    assert state.heart_rate_bpm == 64


@pytest.mark.parametrize("age_s", [0, 5, 170, -20])
def test_fresh_sample_on_a_worn_strap_is_the_heart_rate(age_s: int) -> None:
    state = _poll(_state(), MINUTE_WORN_64_BPM, _hr_log((age_s + 60, 75), (age_s, 77)))
    assert state.worn_on_wrist is True
    assert state.heart_rate_bpm == 77


def test_fresh_sample_is_used_while_the_wear_state_is_unknown() -> None:
    state = _poll(_state(), "", _hr_log((5, 77)))
    assert state.worn_on_wrist is None
    assert state.heart_rate_bpm == 77


def test_live_stream_keeps_its_own_heart_rate() -> None:
    state = _poll(
        _state(heart_rate_bpm=81, continuous_hr_enabled=True), MINUTE_WORN_64_BPM, _hr_log((5, 77))
    )
    assert state.heart_rate_bpm == 81


def test_the_night_logs_are_left_out_when_a_live_session_is_starting() -> None:
    state = _poll(_state(), MINUTE_WORN_64_BPM, _hr_log((30, 66)), night_logs=False)
    assert state.heart_rate_bpm == 66
