"""Pause for Phone App: Home Assistant lets go of the strap, stays away for a while and comes back by itself.

The strap takes one session with its key at a time, so while Home Assistant has it the phone app cannot sync.
Nothing here is connected to anything, and every address is invented.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from homeassistant.core import is_callback  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from custom_components.amazfit_helio_ble import button, switch  # noqa: E402
from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble.const import DOMAIN  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"


class Timers:
    """Home Assistant's timers, by hand."""

    def __init__(self) -> None:
        self.running: list[tuple[float, object]] = []

    def call_later(self, _hass, delay, action):
        timer = (delay, action)
        self.running.append(timer)
        return lambda: self.running.remove(timer) if timer in self.running else None

    def ring(self) -> None:
        [(_, action)] = self.running
        self.running.clear()
        action(None)


@pytest.fixture
def timers(monkeypatch: pytest.MonkeyPatch) -> Timers:
    timers = Timers()
    monkeypatch.setattr(co, "async_call_later", timers.call_later)
    return timers


class Strap:
    """A connection to the strap, as far as it matters here."""

    def __init__(self) -> None:
        self.is_connected = True
        self.dropped = asyncio.Event()
        self.read_gatt_char = AsyncMock(return_value=b"\x50")

    async def disconnect(self) -> None:
        self.is_connected = False
        self.dropped.set()


def _coordinator(*, streaming: bool = False) -> co.HelioBleCoordinator:
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord.state = HelioStrapState(address=FAKE_ADDRESS, name="Strap", in_range=True, continuous_hr_enabled=streaming)
    coord.address = FAKE_ADDRESS
    coord.hass = MagicMock()
    coord.hass.async_create_task = lambda work: asyncio.get_running_loop().create_task(work)
    coord.hass.async_create_background_task = lambda work, name: asyncio.get_running_loop().create_task(work)
    coord._auth_key = b"\x00" * 16
    coord._stopping = False
    coord._active_client = coord._active_codec = coord._stream_task = None
    coord._unsub_adv = coord._unsub_unavail = None
    coord._lock = asyncio.Lock()
    coord._get_ble_device = lambda: object()
    coord._read_device_info_once = AsyncMock()
    coord.async_update_listeners = MagicMock()
    coord.async_request_refresh = AsyncMock()
    return coord


@pytest.mark.parametrize("trouble", ["not connected", "Characteristic 00000016-0000-3512-2118-0009af100700 was not found!"])
async def test_it_lets_go_in_the_middle_of_a_read(trouble: str, monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    """After an update a read can take minutes: nobody waits for the end of it with the phone in hand."""
    coord, strap, reading = _coordinator(), Strap(), asyncio.Event()
    strap.clear_cache = AsyncMock()

    async def session(client, **_):
        reading.set()
        await client.dropped.wait()
        raise co.BleakError(trouble)

    coord._setup_zepp_session = session
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=strap))
    poll = asyncio.create_task(coord._async_update_data())
    await reading.wait()
    await coord.async_pause_for_phone()
    assert not strap.is_connected and coord.paused_for_phone
    await asyncio.wait_for(poll, 1)
    assert coord._poll_client is None and coord.state.last_sync is None
    assert not strap.clear_cache.called  # a cut connection says nothing about the stored services


async def test_a_connection_that_comes_too_late_is_dropped_at_once(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, strap, there = _coordinator(), Strap(), asyncio.Event()
    coord._setup_zepp_session = AsyncMock()

    async def connect(*_):
        await there.wait()
        return strap

    monkeypatch.setattr(co, "establish_connection", connect)
    poll = asyncio.create_task(coord._async_update_data())
    await asyncio.sleep(0)
    await coord.async_pause_for_phone()
    there.set()
    await asyncio.wait_for(poll, 1)
    coord._setup_zepp_session.assert_not_called()
    assert not strap.is_connected


async def test_a_read_that_waits_for_its_turn_does_not_begin(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    """Something else, a buzz on the wrist for example, has the strap when the pause begins."""
    coord, connect = _coordinator(), AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    async with coord._lock:
        poll = asyncio.create_task(coord._async_update_data())
        await asyncio.sleep(0)
        await coord.async_pause_for_phone()
    await asyncio.wait_for(poll, 1)
    connect.assert_not_called()


async def test_it_stays_away_meanwhile(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, connect = _coordinator(streaming=True), AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    await coord.async_pause_for_phone()
    await asyncio.wait_for(coord._async_update_data(), 1)  # without waiting for a stream that is not coming
    coord._ensure_stream_task()  # what turning the live stream on does
    coord.state.continuous_hr_enabled = False
    await coord._async_update_data()
    connect.assert_not_called()
    assert coord._stream_task is None


async def test_it_lets_go_of_the_live_stream_and_takes_it_up_again(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, streams = _coordinator(streaming=True), []

    async def stream():
        streams.append("on")
        try:
            await asyncio.Event().wait()
        finally:
            streams.append("off")

    coord._run_continuous_stream = stream
    coord._ensure_stream_task()
    await asyncio.sleep(0)
    await coord.async_pause_for_phone()
    assert streams == ["on", "off"]
    assert [delay for delay, _ in timers.running] == [15 * 60]
    assert coord.async_update_listeners.call_count == 1  # the switch shows it
    assert is_callback(coord.async_resume_after_phone)  # the timer calls it in the event loop
    timers.ring()
    await asyncio.sleep(0)
    assert streams == ["on", "off", "on"] and not coord.paused_for_phone
    assert coord.async_update_listeners.call_count == 2
    coord.async_request_refresh.assert_awaited_once()
    await coord._stop_stream_task()


async def test_the_live_stream_closes_its_connection(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, strap, live = _coordinator(streaming=True), Strap(), asyncio.Event()

    async def session(client, **_):
        live.set()
        await asyncio.Event().wait()

    coord._setup_zepp_session = session
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=strap))
    coord._ensure_stream_task()
    await asyncio.wait_for(live.wait(), 1)
    await coord.async_pause_for_phone()
    assert not strap.is_connected


async def test_it_can_be_ended_early_and_begun_anew(timers: Timers) -> None:
    coord = _coordinator()
    await coord.async_pause_for_phone()
    await coord.async_pause_for_phone()
    assert len(timers.running) == 1
    coord.async_resume_after_phone()
    assert not timers.running and not coord.paused_for_phone
    await asyncio.sleep(0)
    coord.async_request_refresh.assert_awaited_once()


async def test_it_ends_with_the_integration(timers: Timers) -> None:
    coord = _coordinator()
    await coord.async_pause_for_phone()
    await coord.async_stop()
    assert not timers.running and not coord.paused_for_phone


async def test_the_switch_and_the_button_beside_it(timers: Timers) -> None:
    coord = _coordinator()
    pause, sync = switch.HelioPhonePauseSwitch(coord), button.HelioRefreshButton(coord)
    assert not pause.is_on
    await pause.async_turn_on()
    assert pause.is_on
    with pytest.raises(HomeAssistantError, match="Pause for Phone App"):
        await sync.async_press()
    await pause.async_turn_off()
    assert not pause.is_on
    await asyncio.sleep(0)
    await sync.async_press()
    assert coord.async_request_refresh.await_count == 2


@pytest.mark.parametrize("key", [b"\x00" * 16, None])
async def test_only_with_a_key_there_is_something_to_let_go_of(key: bytes | None) -> None:
    coord, added = _coordinator(), []
    coord._auth_key = key
    coord.async_add_listener = MagicMock()
    entry = SimpleNamespace(entry_id="one", async_on_unload=MagicMock())
    await switch.async_setup_entry(SimpleNamespace(data={DOMAIN: {"one": coord}}), entry, added.extend)
    with_a_key = [switch.HelioPhonePauseSwitch]
    assert [type(entity) for entity in added] == [switch.HelioContinuousHeartRateSwitch] + with_a_key * bool(key)


async def test_a_buzz_does_not_take_the_strap_from_the_phone(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, connect = _coordinator(), AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    async with coord._lock:  # a read has the strap when the buzz comes, then the pause begins
        buzz = asyncio.create_task(coord.async_vibrate_wrist(0))
        await asyncio.sleep(0)
        await coord.async_pause_for_phone()
    with pytest.raises(HomeAssistantError, match="Pause for Phone App"):
        await asyncio.wait_for(buzz, 1)
    connect.assert_not_called()


async def test_a_buzz_that_is_still_connecting_lets_go(monkeypatch: pytest.MonkeyPatch, timers: Timers) -> None:
    coord, strap = _coordinator(), Strap()
    coord._setup_zepp_session = AsyncMock()

    async def connect(*_):
        await coord.async_pause_for_phone()
        return strap

    monkeypatch.setattr(co, "establish_connection", connect)
    with pytest.raises(HomeAssistantError, match="Pause for Phone App"):
        await coord.async_vibrate_wrist(0)
    coord._setup_zepp_session.assert_not_called()
    assert not strap.is_connected


@pytest.mark.parametrize("turns", range(1, 5))
async def test_it_can_be_ended_while_the_stream_still_lets_go(turns: int, timers: Timers) -> None:
    """On and off again at once: one live stream is left, and it is the one that is stopped the next time."""
    coord, running = _coordinator(streaming=True), set()

    async def stream():
        running.add(asyncio.current_task())
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)  # the connection takes a moment to go down
            running.discard(asyncio.current_task())

    coord._run_continuous_stream = stream
    coord._ensure_stream_task()
    await asyncio.sleep(0)
    pause = asyncio.create_task(coord.async_pause_for_phone())
    for _ in range(turns):
        await asyncio.sleep(0)
    coord.async_resume_after_phone()
    await pause
    await asyncio.sleep(0)
    assert running == {coord._stream_task}
    await coord._stop_stream_task()


async def test_a_connection_that_fails_to_close_does_not_fail_the_switch(timers: Timers) -> None:
    coord = _coordinator()
    coord._poll_client = SimpleNamespace(disconnect=AsyncMock(side_effect=co.BleakError("gone already")))
    await coord.async_pause_for_phone()
    assert coord.paused_for_phone


@pytest.mark.parametrize(("since_last_look", "asked"), [(60, False), (1800, True)])
async def test_a_reconnect_reads_the_night_only_when_a_look_is_due(
    since_last_look: int, asked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Links that drop within minutes never reach the periodic refresh, and the night stayed as first read."""
    coord, seen = _coordinator(streaming=True), []
    coord.state.last_night = object()
    coord._last_night_check = co.time.time() - since_last_look
    coord._async_handle_session_error = AsyncMock(return_value=5.0)

    async def session(client, **options):
        seen.append(options["night_logs"])
        coord._stopping = True
        raise co.BleakError("not connected")

    coord._setup_zepp_session = session
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=Strap()))
    monkeypatch.setattr(co.asyncio, "sleep", AsyncMock())
    async with asyncio.timeout(5):
        await coord._run_continuous_stream()
    assert seen == [asked]
