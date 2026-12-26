"""A strap that leaves while the live stream is on is shown as gone, without its last heart rate.

Home Assistant reports a strap it no longer hears as unavailable once. A strap that stops
advertising while it is connected is reported during the live session, when it is plainly still
there. If the link drops after that, no second report comes. Every address here is invented.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"


class Clock:
    """A clock that only moves when something sleeps, and ends the stream after a while."""

    def __init__(self, coordinator: co.HelioBleCoordinator, until: float) -> None:
        self.now = 1000.0
        self.end = self.now + until
        self.coordinator = coordinator

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay
        if self.now >= self.end:
            self.coordinator._stopping = True


def _coordinator(*, streaming: bool) -> co.HelioBleCoordinator:
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord.state = HelioStrapState(
        address=FAKE_ADDRESS,
        in_range=True,
        heart_rate_bpm=71,
        skin_temperature_c=33.1,
        blood_oxygen_pct=96,
        continuous_hr_enabled=streaming,
    )
    coord._stopping = False
    coord._skin_temperature = coord._blood_oxygen = None
    coord._active_client = MagicMock(is_connected=True)
    coord.async_update_listeners = MagicMock()
    # Reported while the link is up: the strap is still there
    coord._async_on_unavailable(MagicMock())
    assert coord.state.in_range is True
    assert coord.state.heart_rate_bpm == 71
    # Then the link drops, and nothing hears the strap
    coord._active_client = None
    coord._get_ble_device = lambda: None
    return coord


def _stream(monkeypatch: pytest.MonkeyPatch, coord: co.HelioBleCoordinator, seconds: float) -> None:
    clock = Clock(coord, seconds)
    monkeypatch.setattr(co.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(co.asyncio, "sleep", clock.sleep)
    asyncio.run(coord._run_continuous_stream())


def test_a_strap_that_left_during_the_live_stream_is_out_of_range(monkeypatch: pytest.MonkeyPatch) -> None:
    coord = _coordinator(streaming=True)
    _stream(monkeypatch, coord, 120)
    assert coord.state.in_range is False
    assert coord.state.heart_rate_bpm is None
    assert coord.state.skin_temperature_c is None
    assert coord.state.blood_oxygen_pct is None
    coord.async_update_listeners.assert_called_once()


def test_a_short_drop_does_not_show_the_strap_as_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    coord = _coordinator(streaming=True)
    _stream(monkeypatch, coord, 15)
    assert coord.state.in_range is True
    assert coord.state.heart_rate_bpm == 71


def test_a_poll_after_the_live_stream_shows_a_strap_that_left_as_gone() -> None:
    coord = _coordinator(streaming=False)
    asyncio.run(coord._async_update_data())
    assert coord.state.in_range is False
    assert coord.state.heart_rate_bpm is None
