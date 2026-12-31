"""Blood Oxygen Monitoring: the switch for the strap's own setting.

The strap takes blood oxygen readings through the day only while that setting is on.
The requests and answers are the ones exchanged with a Helio Strap with firmware
3.3.6.5, unless a test says they are made up. Nothing here is connected to anything,
and every address and key is invented.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from custom_components.amazfit_helio_ble import coordinator as co
from custom_components.amazfit_helio_ble import protocol as pr
from custom_components.amazfit_helio_ble import switch
from custom_components.amazfit_helio_ble.const import DOMAIN
from custom_components.amazfit_helio_ble.models import HelioStrapState

COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
FAKE_ADDRESS = "AA:BB:CC:00:11:22"
FAKE_KEY = bytes(range(16))

READ = bytes.fromhex("03 00 08 02 31 32")
SAYS_OFF = bytes.fromhex("04 01 08 03 00 02 31 0b 00 32 10 00")
SAYS_ON = bytes.fromhex("04 01 08 03 00 02 31 0b 01 32 10 00")
TURN_ON = bytes.fromhex("05 08 03 00 01 31 0b 01")
TURN_OFF = bytes.fromhex("05 08 03 00 01 31 0b 00")
TAKEN = bytes.fromhex("06 01")
REFUSED = bytes.fromhex("06 00")
# Made up: an answer that holds the low alert only
ONLY_THE_LOW_ALERT = bytes.fromhex("04 01 08 03 00 01 32 10 00")

SETTINGS, BUZZ = pr.ENDPOINT_CONFIG, pr.ENDPOINT_FIND_DEVICE


class Strap:
    """The settings endpoint of a strap: every request is kept, and answered as the strap would."""

    def __init__(self, coord: co.HelioBleCoordinator) -> None:
        self.coord = coord
        self.monitoring = False
        self.version = 3
        self.requests: list[bytes] = []
        # In place of the strap's own answer to a read, if set
        self.says: bytes | None = None
        # The answer to a write; None for no answer
        self.to_a_write: bytes | None = TAKEN
        # False: it acknowledges a write and keeps its setting
        self.keeps_what_is_written = True
        # No answers at all from here on
        self.silent = False
        self.link_error: Exception | None = None

    def answer_to_a_read(self) -> bytes:
        head = bytes([0x04, 0x01, 0x08, self.version, 0x00, 0x02])
        return head + bytes([0x31, 0x0B, self.monitoring, 0x32, 0x10, 0x00])

    async def send(
        self, _client: Any, _codec: Any, endpoint: int, payload: bytes, encrypt=None
    ) -> None:
        if endpoint != SETTINGS:
            return
        self.requests.append(payload)
        if self.link_error is not None:
            raise self.link_error
        if self.silent:
            return
        answer: bytes | None = None
        if payload[0] == 0x03:
            answer = self.says or self.answer_to_a_read()
        elif payload[0] == 0x05:
            answer = self.to_a_write
            if answer == TAKEN and self.keeps_what_is_written:
                self.monitoring = bool(payload[-1])
        if answer is not None:
            self.coord._on_settings_payload(answer)


class Connection:
    """A Bluetooth connection, as far as it matters to a switch that opens one."""

    def __init__(self) -> None:
        self.is_connected = True

    async def disconnect(self) -> None:
        self.is_connected = False


def _coordinator(*, live: bool = True) -> tuple[co.HelioBleCoordinator, Strap]:
    """A coordinator whose strap lists the settings endpoint, with or without a live session."""
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord.state = HelioStrapState(address=FAKE_ADDRESS, name="Strap", in_range=True)
    coord.address = FAKE_ADDRESS
    coord.hass = MagicMock()
    coord.entry = MagicMock()
    coord._auth_key = FAKE_KEY
    coord._stopping = False
    coord._lock = asyncio.Lock()
    coord._settings_lock = asyncio.Lock()
    coord._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES, SETTINGS, BUZZ})
    coord._active_client = MagicMock(is_connected=True) if live else None
    coord._active_codec = MagicMock() if live else None
    coord._get_ble_device = lambda: object()
    coord.async_update_listeners = MagicMock()
    coord.last_update_success = True
    strap = Strap(coord)
    coord._send_zepp = strap.send
    return coord, strap


async def _read(coord: co.HelioBleCoordinator) -> bool | None:
    """What a session does when it begins."""
    client = MagicMock(is_connected=True)
    return await coord._read_blood_oxygen_monitoring(client, MagicMock())


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """A strap that does not answer is given up on at once."""
    monkeypatch.setattr(co, "_SETTINGS_ANSWER_TIMEOUT_S", 0.02)


# --- what the switch shows ------------------------------------------------------------------------


async def test_it_shows_what_the_strap_says() -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    assert strap.answer_to_a_read() == SAYS_OFF
    assert await _read(coord) is False
    assert entity.available and entity.is_on is False
    strap.monitoring = True
    assert strap.answer_to_a_read() == SAYS_ON
    assert await _read(coord) is True
    assert entity.available and entity.is_on is True
    assert strap.requests == [READ, READ]
    # Home Assistant hears of each change, and of nothing else
    assert coord.async_update_listeners.call_count == 2
    await _read(coord)
    assert coord.async_update_listeners.call_count == 2


async def test_it_is_unavailable_until_the_strap_has_said() -> None:
    coord, _ = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    assert not entity.available and entity.is_on is None
    await _read(coord)
    assert entity.available
    coord.last_update_success = False
    assert not entity.available


async def test_a_strap_without_the_settings_endpoint_is_not_asked() -> None:
    coord, strap = _coordinator()
    coord._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES, BUZZ})
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    assert await _read(coord) is None
    assert not entity.available
    with pytest.raises(HomeAssistantError, match="did not report a blood oxygen"):
        await entity.async_turn_on()
    assert strap.requests == []


@pytest.mark.parametrize(
    "says",
    [
        pytest.param(ONLY_THE_LOW_ALERT, id="the setting is missing"),
        pytest.param(bytes.fromhex("04 01 08 03 00 00"), id="no settings"),
        pytest.param(b"\x04\x00" + SAYS_ON[2:], id="status not ok"),
        pytest.param(b"\x04\x01\x09" + SAYS_ON[3:], id="another group"),
        pytest.param(bytes.fromhex("04 01 08 03 00 01 31 10 01"), id="not a bool"),
        pytest.param(SAYS_ON[:8], id="cut before the value"),
    ],
)
async def test_an_answer_without_the_setting_leaves_it_unavailable(says: bytes) -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    await _read(coord)
    assert entity.available
    strap.says = says
    assert await _read(coord) is None
    assert not entity.available and entity.is_on is None
    with pytest.raises(HomeAssistantError, match="nothing was changed"):
        await entity.async_turn_on()
    assert all(request == READ for request in strap.requests)


async def test_a_strap_that_gives_no_answer_keeps_what_it_said_last(impatient) -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    strap.monitoring = True
    await _read(coord)
    strap.silent = True
    assert await _read(coord) is None
    assert entity.available and entity.is_on is True
    assert coord._settings_waiter is None


async def test_an_answer_of_another_kind_is_not_taken_for_the_one_waited_for() -> None:
    coord, strap = _coordinator()
    send = strap.send

    async def with_a_stray_answer(*args: Any, **kwargs: Any) -> None:
        coord._on_settings_payload(TAKEN)
        coord._on_settings_payload(b"")
        await send(*args, **kwargs)
        coord._on_settings_payload(SAYS_ON)  # late, after the answer that counted

    coord._send_zepp = with_a_stray_answer
    assert await _read(coord) is False
    coord._on_settings_payload(SAYS_ON)  # nobody is waiting
    assert coord.state.blood_oxygen_monitoring is False


# --- turning it on and off ------------------------------------------------------------------------


async def test_turning_it_on_writes_the_setting_and_reads_it_back() -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    await _read(coord)
    strap.requests.clear()
    await entity.async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ]
    assert entity.is_on is True
    strap.requests.clear()
    await entity.async_turn_off()
    assert strap.requests == [READ, TURN_OFF, READ]
    assert entity.is_on is False


@pytest.mark.parametrize("version", [1, 4, 0x7F])
async def test_the_write_carries_the_version_the_strap_reported(version: int) -> None:
    coord, strap = _coordinator()
    strap.version = version
    await coord.async_set_blood_oxygen_monitoring(True)
    assert strap.requests[1] == TURN_ON[:2] + bytes([version]) + TURN_ON[3:]
    assert coord.state.blood_oxygen_monitoring is True


async def test_the_version_is_the_one_of_the_newest_answer() -> None:
    coord, strap = _coordinator()
    await _read(coord)  # version 3, when the session began
    strap.version = 5  # made up: the strap answers with another version from here on
    await coord.async_set_blood_oxygen_monitoring(True)
    assert strap.requests[2][:3] == bytes([0x05, 0x08, 0x05])


async def test_a_strap_that_already_has_it_is_not_written_to() -> None:
    coord, strap = _coordinator()
    strap.monitoring = True
    await coord.async_set_blood_oxygen_monitoring(True)
    assert strap.requests == [READ]
    assert coord.state.blood_oxygen_monitoring is True


async def test_a_write_that_is_not_acknowledged_is_an_error(impatient) -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    strap.to_a_write = None
    with pytest.raises(HomeAssistantError, match="did not acknowledge"):
        await entity.async_turn_on()
    assert strap.requests == [READ, TURN_ON]
    assert entity.is_on is False


@pytest.mark.parametrize("answer", [REFUSED, bytes.fromhex("06 02")])
async def test_a_write_that_the_strap_refuses_is_an_error(answer: bytes) -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    strap.to_a_write = answer
    with pytest.raises(HomeAssistantError, match="did not accept") as raised:
        await entity.async_turn_on()
    assert answer.hex(" ") in str(raised.value)
    assert strap.requests == [READ, TURN_ON]
    assert entity.available and entity.is_on is False


async def test_a_read_back_that_disagrees_is_an_error() -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    strap.keeps_what_is_written = False
    with pytest.raises(HomeAssistantError, match="still reports .* monitoring off"):
        await entity.async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ]
    assert entity.available and entity.is_on is False
    strap.monitoring = True
    with pytest.raises(HomeAssistantError, match="still reports .* monitoring on"):
        await entity.async_turn_off()
    assert entity.is_on is True


async def test_a_read_back_that_gets_no_answer_is_an_error(impatient) -> None:
    coord, strap = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    send = strap.send

    async def silent_after_the_write(*args: Any, **kwargs: Any) -> None:
        await send(*args, **kwargs)
        strap.silent = strap.requests[-1] == TURN_ON

    coord._send_zepp = silent_after_the_write
    with pytest.raises(HomeAssistantError, match="could not be read back"):
        await entity.async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ]
    # Written, and not known to have been taken: neither on nor off is shown
    assert not entity.available


# --- the way to the strap -------------------------------------------------------------------------


async def test_with_the_live_stream_on_it_uses_that_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, strap = _coordinator(live=True)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    await coord.async_set_blood_oxygen_monitoring(True)
    connect.assert_not_called()
    assert strap.requests == [READ, TURN_ON, READ]


async def test_with_the_live_stream_off_it_opens_a_session_and_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, strap = _coordinator(live=False)
    connection, codec = Connection(), MagicMock()
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._setup_zepp_session = AsyncMock(return_value=codec)
    await coord.async_set_blood_oxygen_monitoring(True)
    connect.assert_awaited_once()
    # The short session a wrist buzz opens: no poll of everything else comes with it
    coord._setup_zepp_session.assert_awaited_once_with(connection, full_poll=False)
    assert strap.requests == [READ, TURN_ON, READ]
    assert coord.state.blood_oxygen_monitoring is True
    assert not connection.is_connected


async def test_a_session_of_its_own_is_closed_after_an_error_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, strap = _coordinator(live=False)
    connection = Connection()
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=connection))
    coord._setup_zepp_session = AsyncMock(return_value=MagicMock())
    strap.to_a_write = REFUSED
    with pytest.raises(HomeAssistantError, match="did not accept"):
        await coord.async_set_blood_oxygen_monitoring(True)
    assert not connection.is_connected


async def test_it_does_not_take_the_strap_from_the_phone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, strap = _coordinator(live=False)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._end_phone_pause = lambda: None  # Pause for Phone App is on
    with pytest.raises(HomeAssistantError, match="Pause for Phone App"):
        await coord.async_set_blood_oxygen_monitoring(True)
    connect.assert_not_called()
    assert strap.requests == []


async def test_a_strap_out_of_range_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, strap = _coordinator(live=False)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._get_ble_device = lambda: None
    with pytest.raises(HomeAssistantError, match="not currently in BLE range"):
        await coord.async_set_blood_oxygen_monitoring(True)
    connect.assert_not_called()
    assert strap.requests == []


@pytest.mark.parametrize("live", [True, False])
async def test_a_link_that_fails_is_an_error(
    live: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord, strap = _coordinator(live=live)
    connection = Connection()
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=connection))
    coord._setup_zepp_session = AsyncMock(return_value=MagicMock())
    strap.link_error = co.BleakError("not connected")
    failed = "Changing blood oxygen monitoring failed: not connected"
    with pytest.raises(HomeAssistantError, match=failed):
        await coord.async_set_blood_oxygen_monitoring(True)
    assert not connection.is_connected or live
    assert coord._settings_waiter is None


async def test_without_a_key_there_is_no_way_to_the_settings() -> None:
    coord, strap = _coordinator()
    coord._auth_key = None
    with pytest.raises(HomeAssistantError, match="need the strap's key"):
        await coord.async_set_blood_oxygen_monitoring(True)
    assert strap.requests == []
    added: list[Any] = []
    hass = SimpleNamespace(data={DOMAIN: {"one": coord}})
    await switch.async_setup_entry(hass, SimpleNamespace(entry_id="one"), added.extend)
    assert switch.HelioBloodOxygenMonitoringSwitch not in [type(e) for e in added]


# --- when it is read ------------------------------------------------------------------------------


def _streaming(coord: co.HelioBleCoordinator) -> None:
    """The Continuous 1 Hz Stream is on and its session is up."""
    coord.state.continuous_hr_enabled = True
    coord._ensure_stream_task = MagicMock()
    coord._poll_extended_zepp_metrics = AsyncMock()


async def test_the_live_stream_asks_again_while_it_does_not_know(impatient) -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.silent = True  # no answer when the session began, and none now
    await coord._async_update_data()
    assert strap.requests == [READ]
    strap.silent = False
    await coord._async_update_data()
    assert strap.requests == [READ, READ]
    assert coord.state.blood_oxygen_monitoring is False
    await coord._async_update_data()
    await coord._async_update_data()
    assert strap.requests == [READ, READ]
    assert coord._poll_extended_zepp_metrics.await_count == 4


async def test_a_read_that_fails_does_not_hold_up_the_poll() -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.link_error = co.BleakError("write failed")
    await coord._async_update_data()
    assert strap.requests == [READ]
    coord._poll_extended_zepp_metrics.assert_awaited_once()
    assert coord.state.last_sync is not None


class Link:
    """The strap's end of a connection, chunk by chunk: the key, the directory, the settings."""

    def __init__(self, endpoints: dict[int, bool]) -> None:
        self.is_connected = True
        self.endpoints = endpoints  # endpoint -> whether its messages are encrypted
        self.monitoring = False
        self.codec = pr.ZeppChunkCodec(mtu=23, extended_flags=True)
        self.notify: dict[str, Any] = {}
        # Every whole message that arrived: endpoint, payload, whether it was encrypted
        self.arrived: list[tuple[int, bytes, bool]] = []

    async def start_notify(self, uuid: str, heard: Any, **_: Any) -> None:
        self.notify[uuid] = heard

    async def disconnect(self) -> None:
        self.is_connected = False

    async def write_gatt_char(
        self, uuid: str, data: bytes, response: bool = False
    ) -> None:
        if uuid != pr.UUID_CHAR_CHUNKED_WRITE:
            return  # the other side acknowledging a message
        message = self.codec.decode_chunk(bytes(data))
        if message is None:
            return
        endpoint, payload = message.endpoint, message.payload
        self.arrived.append((endpoint, payload, message.encrypted))
        answer = self._answer(endpoint, payload)
        if answer is not None:
            encrypt = self.endpoints.get(endpoint, False)
            for chunk in self.codec.encode_message(endpoint, answer, encrypt=encrypt):
                self.notify[pr.UUID_CHAR_CHUNKED_READ](None, bytearray(chunk))

    def _answer(self, endpoint: int, payload: bytes) -> bytes | None:
        if endpoint == pr.ENDPOINT_AUTH and payload[0] == 0x04:
            private, public = pr.b163_generate_keypair()
            shared = pr.b163_shared_secret(private, payload[4:])
            session_key = bytes(shared[8 + i] ^ FAKE_KEY[i] for i in range(16))
            sequence = int.from_bytes(shared[:4], "little")
            self.codec.set_session_encryption(sequence, session_key)
            return b"\x10\x04\x01" + os.urandom(16) + public
        if endpoint == pr.ENDPOINT_AUTH:
            return b"\x10\x05\x01"
        if endpoint == pr.ENDPOINT_SERVICES:
            listed = b"".join(
                number.to_bytes(2, "little") + bytes([encrypted])
                for number, encrypted in self.endpoints.items()
            )
            return b"\x04" + len(self.endpoints).to_bytes(2, "little") + listed
        if endpoint == pr.ENDPOINT_BATTERY:
            return bytes([0x04, 0x0F, 80, 0]) + bytes(17)
        if endpoint == SETTINGS and payload[0] == 0x03:
            return SAYS_ON if self.monitoring else SAYS_OFF
        if endpoint == SETTINGS and payload[0] == 0x05:
            self.monitoring = bool(payload[-1])
            return TAKEN
        return None

    def asked(self, endpoint: int) -> list[tuple[bytes, bool]]:
        return [
            (payload, encrypted)
            for number, payload, encrypted in self.arrived
            if number == endpoint
        ]


WITH_SETTINGS = {
    pr.ENDPOINT_SERVICES: False,
    SETTINGS: True,
    BUZZ: True,
    pr.ENDPOINT_BATTERY: False,
}
WITHOUT_SETTINGS = {pr.ENDPOINT_SERVICES: False, BUZZ: True, pr.ENDPOINT_BATTERY: False}


def _real_session(coord: co.HelioBleCoordinator) -> None:
    """Have the coordinator speak to its strap for real, down to the chunks."""

    async def at_once(work: Any, *args: Any) -> Any:
        return work(*args)

    del coord._send_zepp, coord._listed_endpoints
    coord.hass.async_add_executor_job = at_once
    coord.hass.async_create_task = lambda work: asyncio.ensure_future(work)
    coord._write_lock = asyncio.Lock()
    coord._encrypted_eps = {BUZZ: True}
    coord._4b_packets = []
    coord._poll_extended_zepp_metrics = AsyncMock()


@pytest.mark.parametrize("monitoring", [False, True])
async def test_a_session_reads_the_setting_when_it_begins(monitoring: bool) -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITH_SETTINGS)
    link.monitoring = monitoring
    known_before_the_poll: list[bool | None] = []

    def poll(*_: Any, **__: Any) -> None:
        known_before_the_poll.append(coord.state.blood_oxygen_monitoring)

    coord._poll_extended_zepp_metrics.side_effect = poll
    await coord._setup_zepp_session(link, full_poll=True)
    # Encrypted, as the strap's directory lists the endpoint, and asked once
    assert link.asked(SETTINGS) == [(READ, True)]
    assert coord.state.blood_oxygen_monitoring is monitoring
    assert known_before_the_poll == [monitoring]
    assert coord._health_settings_version == 3


async def test_a_session_asks_nothing_of_a_strap_without_the_endpoint() -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITHOUT_SETTINGS)
    await coord._setup_zepp_session(link, full_poll=True)
    assert link.asked(SETTINGS) == []
    assert coord.state.blood_oxygen_monitoring is None
    coord._poll_extended_zepp_metrics.assert_awaited_once()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    assert not entity.available


async def test_the_short_session_of_a_wrist_buzz_does_not_read_it() -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITH_SETTINGS)
    await coord._setup_zepp_session(link, full_poll=False)
    assert link.asked(SETTINGS) == []
    assert link.asked(BUZZ) == [(b"\x01", True)]


async def test_turning_it_on_with_the_live_stream_off_down_to_the_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITH_SETTINGS)
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=link))
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    # A poll has read the setting before, and has gone again
    await coord._setup_zepp_session(link, full_poll=True)
    link.arrived.clear()
    assert entity.available and entity.is_on is False
    await entity.async_turn_on()
    assert link.asked(SETTINGS) == [(READ, True), (TURN_ON, True), (READ, True)]
    assert link.monitoring is True and entity.is_on is True
    assert not link.is_connected


# --- the entity -----------------------------------------------------------------------------------


def test_the_switch_is_a_setting_of_the_strap() -> None:
    coord, _ = _coordinator()
    entity = switch.HelioBloodOxygenMonitoringSwitch(coord)
    assert entity.unique_id == f"{FAKE_ADDRESS}_blood_oxygen_monitoring"
    assert entity.translation_key == "blood_oxygen_monitoring"
    assert entity.name == "Blood Oxygen Monitoring"
    assert entity.entity_category is EntityCategory.CONFIG
    assert entity.entity_registry_enabled_default is True


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json"])
def test_the_switch_has_a_name(path: str) -> None:
    names = json.loads((COMPONENT / path).read_text())["entity"]["switch"]
    assert names["blood_oxygen_monitoring"]["name"] == "Blood Oxygen Monitoring"
