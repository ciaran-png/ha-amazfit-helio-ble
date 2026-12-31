"""The strap's own settings as switches and selects.

The strap here answers with what a Helio Strap with firmware 3.3.6.5 answered, byte for byte, and
keeps what is written to it. What is made up is said to be. Nothing here is connected to anything,
and every address and key is invented.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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
from custom_components.amazfit_helio_ble import select, switch
from custom_components.amazfit_helio_ble.const import DOMAIN
from custom_components.amazfit_helio_ble.models import HelioStrapState

COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
FAKE_ADDRESS = "AA:BB:CC:00:11:22"
FAKE_KEY = bytes(range(16))
SETTINGS, BUZZ = pr.ENDPOINT_CONFIG, pr.ENDPOINT_FIND_DEVICE

# What a session asks when it begins, and the strap's answers. The one of the health group is shown
# with the blood oxygen monitoring still off (0x31), as it was before that was switched on
READ_HEALTH = bytes.fromhex("03 01 08 00")
READ_WORKOUT = bytes.fromhex("03 01 09 00")
READ_BOTH = [READ_HEALTH, READ_WORKOUT]
HEALTH = bytes.fromhex(
    "04010803011f0110fe0600fe01050a1e0210000700646e78828c960310000400282d32040b00830b01110b01"
    "120b01130b01140b00150b00160b01170b00181001060001050a0f1e310b00321000040050555a410b014230"
    "080043301500440b0145300c0046300e00510b015203401f0000d00700003075000053012c01c800b80b5403"
    "5802000058020000a08c00005501e0010000a00556010c000600100057011e0005005a007110000200012"
    "10b00220b00"
)
WORKOUT = bytes.fromhex(
    "04010901010b0410010200010502065000640078008c00a000b40006061e00dc000602066200760089009d00"
    "b100c50006061e00dc00070141001e00640020100000300b003130110040110001df42100103000102501000"
    "0300010251100006000102030405"
)
# The blood oxygen setting on its own
READ = bytes.fromhex("03 00 08 01 31")
SAYS_OFF = bytes.fromhex("04 01 08 03 00 01 31 0b 00")
SAYS_ON = bytes.fromhex("04 01 08 03 00 01 31 0b 01")
TURN_ON = bytes.fromhex("05 08 03 00 01 31 0b 01")
TURN_OFF = bytes.fromhex("05 08 03 00 01 31 0b 00")
TAKEN = bytes.fromhex("06 01")
REFUSED = bytes.fromhex("06 00")
OXYGEN = (0x08, 0x31)


class FakeSettings:
    """The settings a strap keeps, answered in its own bytes."""

    def __init__(self) -> None:
        self.groups: dict[int, bytes] = {0x08: HEALTH, 0x09: WORKOUT}
        # What was written, in place of what is in those answers
        self.written: dict[tuple[int, int], bytes] = {}
        # Settings this strap does not have, or not as the type they are known to have
        self.lacks: set[tuple[int, int]] = set()

    def _entries(self, number: int) -> list[tuple[int, bytes, bytes, bytes]]:
        """Each setting of a group: code, type, value, and the constraints after it."""
        data, idx, out = self.groups[number], 6, []
        while idx < len(data):
            setting, end = pr._parse_config_setting(data, idx, True)
            plain = idx + 3
            if setting.type == pr.CONFIG_TYPE_BYTE_LIST:
                plain += len(setting.value)
            elif setting.type == pr.CONFIG_TYPE_SHORT_LIST:
                plain += 2 * len(setting.value)
            elif setting.type in (pr.CONFIG_TYPE_SHORT, pr.CONFIG_TYPE_TIME):
                plain += 1
            elif setting.type == pr.CONFIG_TYPE_INT:
                plain += 3
            value = self.written.get((number, setting.code), data[idx + 2 : plain])
            if (number, setting.code) not in self.lacks:
                out.append((setting.code, data[idx + 1 : idx + 2], value, data[plain:end]))
            idx = end
        return out

    def answer(self, request: bytes) -> bytes | None:
        if request[0] == 0x05:
            assert request[4] == 1
            self.written[request[1], request[5]] = request[7:]
            return TAKEN
        assert request[0] == 0x03
        constraints, number, count, codes = request[1], request[2], request[3], request[4:]
        assert count == len(codes)
        entries = [e for e in self._entries(number) if not codes or e[0] in codes]
        head = bytes([0x04, 0x01, number, self.groups[number][3], constraints, len(entries)])
        return head + b"".join(
            bytes([code]) + kind + value + (tail if constraints else b"")
            for code, kind, value, tail in entries
        )


class Strap(FakeSettings):
    """The settings endpoint of a strap: every request is kept, and answered as the strap would."""

    def __init__(self, coord: co.HelioBleCoordinator) -> None:
        super().__init__()
        self.coord = coord
        self.requests: list[bytes] = []
        # In place of the strap's own answer to a request, if set. None for no answer
        self.instead: dict[bytes, bytes | None] = {}
        # The answer to a write; None for no answer
        self.to_a_write: bytes | None = TAKEN
        # False: it acknowledges a write and keeps its setting
        self.keeps_what_is_written = True
        # No answers at all from here on
        self.silent = False
        self.link_error: Exception | None = None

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
        if payload[0] == 0x05 and not (self.to_a_write == TAKEN and self.keeps_what_is_written):
            answer = self.to_a_write
        elif payload in self.instead:
            answer = self.instead[payload]
        else:
            answer = self.answer(payload)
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
    coord._settings_change_lock = asyncio.Lock()
    coord._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES, SETTINGS, BUZZ})
    coord._active_client = MagicMock(is_connected=True) if live else None
    coord._active_codec = MagicMock() if live else None
    coord._get_ble_device = lambda: object()
    coord.async_update_listeners = MagicMock()
    coord.last_update_success = True
    strap = Strap(coord)
    coord._send_zepp = strap.send
    return coord, strap


async def _read(coord: co.HelioBleCoordinator, client: Any = None) -> None:
    """What a session does when it begins."""
    client = client or MagicMock(is_connected=True)
    await coord._refresh_strap_settings(client, MagicMock(), co._SETTINGS_GROUPS)


def _switch(coord: co.HelioBleCoordinator, key: str) -> switch.HelioSettingSwitch:
    if key == switch.ACTIVITY_DETECTION.key:
        return switch.HelioActivityDetectionSwitch(coord)
    return switch.HelioSettingSwitch(coord, next(d for d in switch.SETTING_SWITCHES if d.key == key))


def _oxygen(coord: co.HelioBleCoordinator) -> switch.HelioSettingSwitch:
    return _switch(coord, "blood_oxygen_monitoring")


def _select(coord: co.HelioBleCoordinator, key: str) -> select.HelioSettingSelect:
    return select.HelioSettingSelect(coord, next(d for d in select.SETTING_SELECTS if d.key == key))


def _value(coord: co.HelioBleCoordinator, group: int, code: int) -> Any:
    setting = coord.state.strap_settings.get((group, code))
    return None if setting is None else setting.value


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """A strap that does not answer is given up on at once."""
    monkeypatch.setattr(co, "_SETTINGS_ANSWER_TIMEOUT_S", 0.02)
    monkeypatch.setattr(co, "_DIRECTORY_TIMEOUT_S", 0.02)


# --- what the entities show -----------------------------------------------------------------------


async def test_the_strap_here_answers_as_the_real_one() -> None:
    strap = FakeSettings()
    assert strap.answer(READ_HEALTH) == HEALTH and strap.answer(READ_WORKOUT) == WORKOUT
    assert strap.answer(READ) == SAYS_OFF
    both = bytes.fromhex("04 01 08 03 00 02 31 0b 00 32 10 00")
    assert strap.answer(bytes.fromhex("03 00 08 02 31 32")) == both


async def test_they_show_what_the_strap_says_after_one_request_a_group() -> None:
    coord, strap = _coordinator()
    await _read(coord)
    assert strap.requests == READ_BOTH
    shown = {d.key: _switch(coord, d.key).is_on for d in switch.SETTING_SWITCHES}
    assert shown == {
        "blood_oxygen_monitoring": False,
        "sleep_breathing_monitoring": True,
        "high_accuracy_sleep": True,
        "stress_monitoring": True,
        "activity_heart_rate": False,
        "heart_health_monitoring": False,
        "heart_health_quiet_in_sleep": False,
        "relaxation_reminder": False,
        "inactivity_reminder": True,
    }
    assert _switch(coord, "activity_detection").is_on is False
    options = {d.key: _select(coord, d.key).options for d in select.SETTING_SELECTS}
    assert options == {
        "heart_rate_interval": ["continuous", "every_minute", "every_5_minutes"]
        + ["every_10_minutes", "every_30_minutes", "off"],
        "high_heart_rate_alert": ["off", *(f"above_{n}" for n in range(100, 160, 10))],
        "low_heart_rate_alert": ["off", "below_40", "below_45", "below_50"],
        "low_blood_oxygen_alert": ["off", "below_80", "below_85", "below_90"],
    }
    current = [_select(coord, d.key).current_option for d in select.SETTING_SELECTS]
    assert current == ["continuous", "off", "off", "off"]
    # Goals and zones are not kept: only what can be changed here
    assert set(coord.state.strap_settings) == set(pr.WRITABLE_SETTINGS)


async def test_home_assistant_hears_of_each_change_and_of_nothing_else() -> None:
    coord, strap = _coordinator()
    await _read(coord)
    heard = coord.async_update_listeners.call_count
    await _read(coord)
    assert coord.async_update_listeners.call_count == heard
    strap.written[OXYGEN] = b"\x01"  # in the phone app
    await _read(coord)
    assert coord.async_update_listeners.call_count == heard + 1
    assert _oxygen(coord).is_on is True


async def test_they_are_unavailable_until_the_strap_has_said() -> None:
    coord, _ = _coordinator()
    entity, chooser = _oxygen(coord), _select(coord, "heart_rate_interval")
    assert not entity.available and entity.is_on is None
    assert not chooser.available and chooser.current_option is None and chooser.options == []
    await _read(coord)
    assert entity.available and chooser.available
    coord.last_update_success = False
    assert not entity.available and not chooser.available


async def test_a_strap_without_the_settings_endpoint_is_not_asked() -> None:
    coord, strap = _coordinator()
    coord._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES, BUZZ})
    await _read(coord)
    assert coord.state.strap_settings == {}
    with pytest.raises(HomeAssistantError, match="did not report its setting for Blood Oxygen"):
        await _oxygen(coord).async_turn_on()
    assert strap.requests == []


@pytest.mark.parametrize(
    "says",
    [
        pytest.param(HEALTH.replace(b"\x31\x0b\x00", b"").replace(b"\x01\x1f", b"\x01\x1e", 1), id="missing"),
        pytest.param(bytes.fromhex("04 01 08 03 01 00"), id="no settings"),
        pytest.param(b"\x04\x00" + HEALTH[2:], id="status not ok"),
        pytest.param(b"\x04\x02", id="refused"),
        pytest.param(HEALTH.replace(b"\x31\x0b\x00", b"\x31\x10\x00\x00"), id="not a bool"),
    ],
)
async def test_an_answer_without_the_setting_leaves_it_unavailable(says: bytes) -> None:
    coord, strap = _coordinator()
    await _read(coord)
    assert _oxygen(coord).available
    strap.instead[READ_HEALTH] = says
    await _read(coord)
    assert not _oxygen(coord).available and _oxygen(coord).is_on is None
    # The other group is asked for and shown all the same
    assert strap.requests[2:] == READ_BOTH
    assert _switch(coord, "activity_detection").available


async def test_a_type_that_is_not_known_does_not_hide_the_settings_after_it() -> None:
    coord, strap = _coordinator()
    # Made up: another firmware has a setting of an unknown type in second place
    odd = HEALTH[:5] + b"\x20" + HEALTH[6:15] + bytes.fromhex("77 50 aa bb") + HEALTH[15:]
    assert odd[15:17] == b"\x77\x50"
    strap.instead[READ_HEALTH] = odd
    await _read(coord)
    later = [code for group, code in pr.WRITABLE_SETTINGS if group == 0x08 and code != 0x01]
    assert strap.requests == [READ_HEALTH, bytes([3, 0, 8, len(later), *later]), READ_WORKOUT]
    assert _oxygen(coord).available and _oxygen(coord).is_on is False
    assert _select(coord, "heart_rate_interval").available
    # Without the values the strap allows there is nothing to choose from
    assert not _select(coord, "low_blood_oxygen_alert").available


async def test_a_strap_that_gives_no_answer_keeps_what_it_said_last(impatient) -> None:
    coord, strap = _coordinator()
    strap.written[OXYGEN] = b"\x01"
    await _read(coord)
    strap.silent = True
    await _read(coord)
    assert _oxygen(coord).available and _oxygen(coord).is_on is True
    assert coord._settings_waiter is None


async def test_a_strap_that_never_answers_is_soon_left_alone(
    impatient, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord, strap = _coordinator()
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    strap.instead = {READ_HEALTH: None}

    async def at_once(waiting: Any, timeout: float) -> None:
        now[0] += timeout

    monkeypatch.setattr(co, "time", clock)
    monkeypatch.setattr(co.asyncio, "wait", at_once)
    for _ in range(6):
        await _read(coord)
    # Two tries that each cost the poll its timeout; after that the other group has its turn
    assert strap.requests == [READ_HEALTH] * 2 + [READ_WORKOUT] * 4
    now[0] += 3601
    strap.instead = {}
    await _read(coord)
    await _read(coord)
    assert strap.requests[6:] == READ_BOTH * 2
    assert _oxygen(coord).available


async def test_a_link_that_dropped_is_not_held_against_the_strap(impatient) -> None:
    coord, strap = _coordinator()
    strap.silent = True
    for _ in range(4):
        await _read(coord, MagicMock(is_connected=False))
    assert strap.requests == [READ_HEALTH] * 4


async def test_an_answer_to_another_request_is_not_taken_for_the_one_waited_for() -> None:
    coord, strap = _coordinator()
    await _read(coord)
    send = strap.send

    async def with_stray_answers(*args: Any, **kwargs: Any) -> None:
        for stray in (TAKEN, b"", HEALTH, WORKOUT, bytes.fromhex("04 01 08 03 00 01 04 0b 01")):
            coord._on_settings_payload(stray)
        await send(*args, **kwargs)
        coord._on_settings_payload(SAYS_ON)  # late, after the answer that counted

    coord._send_zepp = with_stray_answers
    client = coord._active_client
    setting = await coord._read_one_setting(client, MagicMock(), *OXYGEN)
    assert setting == pr.ZeppSetting(0x31, pr.CONFIG_TYPE_BOOL, False)
    coord._on_settings_payload(SAYS_ON)  # nobody is waiting
    assert _oxygen(coord).is_on is False


# --- which entities there are ---------------------------------------------------------------------


async def _added(coord: co.HelioBleCoordinator, platform: Any) -> tuple[list[Any], Any]:
    """Set a platform up: the entities it added, and what it does when the coordinator has news."""
    added: list[Any] = []
    coord.async_add_listener = MagicMock()
    entry = SimpleNamespace(entry_id="one", async_on_unload=MagicMock())
    hass = SimpleNamespace(data={DOMAIN: {"one": coord}})
    await platform.async_setup_entry(hass, entry, added.extend)
    if not coord.async_add_listener.called:
        return added, None
    entry.async_on_unload.assert_called_once_with(coord.async_add_listener.return_value)
    return added, coord.async_add_listener.call_args.args[0]


def _setting_keys(added: list[Any]) -> list[str]:
    return [e.translation_key for e in added if hasattr(e, "setting")]


@pytest.mark.parametrize("platform", [switch, select])
async def test_an_entity_is_added_once_the_strap_has_listed_its_setting(platform: Any) -> None:
    coord, _ = _coordinator()
    added, news = await _added(coord, platform)
    assert _setting_keys(added) == []
    news()
    assert _setting_keys(added) == []
    await _read(coord)
    news()
    news()
    keys = [d.key for d in (*switch.SETTING_SWITCHES, switch.ACTIVITY_DETECTION)]
    if platform is select:
        keys = [d.key for d in select.SETTING_SELECTS]
    assert _setting_keys(added) == keys
    # After a reload the strap's settings may be known already
    again, _ = await _added(coord, platform)
    assert _setting_keys(again) == keys


async def test_a_setting_the_strap_does_not_have_gets_no_entity() -> None:
    coord, strap = _coordinator()
    strap.lacks = {(0x08, 0x21), (0x08, 0x32), (0x09, 0x40)}
    await _read(coord)
    keys = _setting_keys((await _added(coord, switch))[0] + (await _added(coord, select))[0])
    assert len(keys) == 14 - 3
    assert not {"heart_health_monitoring", "low_blood_oxygen_alert", "activity_detection"} & set(keys)


async def test_activity_detection_needs_exactly_the_one_entry_that_is_known() -> None:
    coord, strap = _coordinator()
    # Made up: a strap with a choice of activities, which a switch would overwrite
    several = WORKOUT.replace(b"\x40\x11\x00\x01\xdf", b"\x40\x11\x01\x05\x02\x05\xdf")
    strap.instead[READ_WORKOUT] = several
    await _read(coord)
    assert _value(coord, 0x09, 0x40) == (0x05,)
    assert "activity_detection" not in _setting_keys((await _added(coord, switch))[0])
    assert not _switch(coord, "activity_detection").available


async def test_without_a_key_there_are_none() -> None:
    coord, strap = _coordinator()
    coord._auth_key = None
    for platform in (switch, select):
        added, news = await _added(coord, platform)
        assert _setting_keys(added) == [] and news is None
    with pytest.raises(HomeAssistantError, match="need the strap's key"):
        await _oxygen(coord).async_turn_on()
    assert strap.requests == []


# --- changing a setting ---------------------------------------------------------------------------


async def test_turning_it_on_writes_the_setting_and_reads_it_back() -> None:
    coord, strap = _coordinator()
    entity = _oxygen(coord)
    await _read(coord)
    strap.requests.clear()
    await entity.async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ]
    assert entity.is_on is True
    strap.requests.clear()
    await entity.async_turn_off()
    assert strap.requests == [READ, TURN_OFF, READ]
    assert entity.is_on is False


@pytest.mark.parametrize(
    ("key", "code"),
    [
        ("activity_heart_rate", 0x04),
        ("high_accuracy_sleep", 0x11),
        ("sleep_breathing_monitoring", 0x12),
        ("stress_monitoring", 0x13),
        ("relaxation_reminder", 0x14),
        ("heart_health_monitoring", 0x21),
        ("heart_health_quiet_in_sleep", 0x22),
        ("inactivity_reminder", 0x41),
    ],
)
async def test_each_switch_writes_its_own_setting(key: str, code: int) -> None:
    coord, strap = _coordinator()
    await _read(coord)
    entity = _switch(coord, key)
    was_on = entity.is_on
    before = dict(coord.state.strap_settings)
    await (entity.async_turn_off() if was_on else entity.async_turn_on())
    writes = [request for request in strap.requests if request[0] == 0x05]
    assert writes == [bytes([0x05, 0x08, 0x03, 0x00, 0x01, code, 0x0B, not was_on])]
    assert entity.is_on is not was_on
    changed = {k for k, v in coord.state.strap_settings.items() if before[k] != v}
    assert changed == {(0x08, code)}


async def test_activity_detection_writes_its_list() -> None:
    coord, strap = _coordinator()
    await _read(coord)
    entity = _switch(coord, "activity_detection")
    read = bytes.fromhex("03 00 09 01 40")
    strap.requests.clear()
    await entity.async_turn_on()
    assert strap.requests == [read, bytes.fromhex("05 09 01 00 01 40 11 01 df"), read]
    assert entity.is_on is True and entity.available
    strap.requests.clear()
    await entity.async_turn_off()
    # The empty list has not been tried on a strap
    assert strap.requests == [read, bytes.fromhex("05 09 01 00 01 40 11 00"), read]
    assert entity.is_on is False and entity.available


@pytest.mark.parametrize(
    ("key", "option", "write"),
    [
        ("heart_rate_interval", "every_10_minutes", "05 08 03 00 01 01 10 0a"),
        ("heart_rate_interval", "off", "05 08 03 00 01 01 10 00"),
        ("high_heart_rate_alert", "above_150", "05 08 03 00 01 02 10 96"),
        ("low_heart_rate_alert", "below_40", "05 08 03 00 01 03 10 28"),
        ("low_blood_oxygen_alert", "below_90", "05 08 03 00 01 32 10 5a"),
    ],
)
async def test_a_select_writes_the_value_of_its_option(key: str, option: str, write: str) -> None:
    coord, strap = _coordinator()
    await _read(coord)
    entity = _select(coord, key)
    options = entity.options
    await entity.async_select_option(option)
    assert [r for r in strap.requests if r[0] == 0x05] == [bytes.fromhex(write)]
    # The read back comes without the allowed values: they are known already
    assert entity.current_option == option and entity.options == options


async def test_only_a_value_the_strap_lists_is_offered_and_written() -> None:
    coord, strap = _coordinator()
    # Made up: a strap without the continuous measurement, set to a value nobody knows
    strap.instead[READ_HEALTH] = HEALTH.replace(
        bytes.fromhex("01 10 fe 06 00 fe 01 05 0a 1e"), bytes.fromhex("01 10 07 04 00 01 05 07")
    )
    await _read(coord)
    entity = _select(coord, "heart_rate_interval")
    assert entity.options == ["every_minute", "every_5_minutes", "off"]
    assert entity.current_option is None
    strap.written[0x08, 0x01] = b"\x01"
    with pytest.raises(HomeAssistantError, match="does not list this value"):
        await entity.async_select_option("continuous")
    assert all(request[0] == 0x03 for request in strap.requests)


@pytest.mark.parametrize("version", [1, 4, 0x7F])
async def test_the_write_carries_the_version_of_the_newest_answer(version: int) -> None:
    coord, strap = _coordinator()
    await _read(coord)  # version 3, when the session began
    strap.groups[0x08] = HEALTH[:3] + bytes([version]) + HEALTH[4:]  # made up
    await _oxygen(coord).async_turn_on()
    assert strap.requests[3] == TURN_ON[:2] + bytes([version]) + TURN_ON[3:]
    assert _oxygen(coord).is_on is True


async def test_a_strap_that_already_has_it_is_not_written_to() -> None:
    coord, strap = _coordinator()
    strap.written[OXYGEN] = b"\x01"
    await _oxygen(coord).async_turn_on()
    assert strap.requests == [READ]
    assert _oxygen(coord).is_on is True


async def test_a_write_that_is_not_acknowledged_is_an_error(impatient) -> None:
    coord, strap = _coordinator()
    await _read(coord)
    strap.to_a_write = None
    with pytest.raises(HomeAssistantError, match="did not acknowledge"):
        await _oxygen(coord).async_turn_on()
    assert strap.requests[2:] == [READ, TURN_ON]
    # It may have been taken all the same: neither on nor off is shown, and it is asked for again
    assert not _oxygen(coord).available
    assert coord._settings_answered == {0x09}


@pytest.mark.parametrize("answer", [REFUSED, bytes.fromhex("06 02")])
async def test_a_write_that_the_strap_refuses_is_an_error(answer: bytes) -> None:
    coord, strap = _coordinator()
    strap.to_a_write = answer
    with pytest.raises(HomeAssistantError, match="did not accept") as raised:
        await _oxygen(coord).async_turn_on()
    assert answer.hex(" ") in str(raised.value)
    assert strap.requests == [READ, TURN_ON]
    assert _oxygen(coord).available and _oxygen(coord).is_on is False


async def test_a_read_back_that_disagrees_is_an_error() -> None:
    coord, strap = _coordinator()
    strap.keeps_what_is_written = False
    with pytest.raises(HomeAssistantError, match="kept its old setting for Blood Oxygen Monitoring"):
        await _oxygen(coord).async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ, READ]
    assert _oxygen(coord).available and _oxygen(coord).is_on is False


async def test_a_late_answer_to_an_earlier_read_is_not_the_last_word() -> None:
    coord, strap = _coordinator()
    send = strap.send

    async def late_after_the_write(*args: Any, **kwargs: Any) -> None:
        if strap.requests == [READ, TURN_ON]:
            coord._on_settings_payload(SAYS_OFF)
        await send(*args, **kwargs)

    coord._send_zepp = late_after_the_write
    await _oxygen(coord).async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ, READ]
    assert _oxygen(coord).is_on is True


async def test_a_read_back_that_gets_no_answer_is_an_error(impatient) -> None:
    coord, strap = _coordinator()
    send = strap.send

    async def silent_after_the_write(*args: Any, **kwargs: Any) -> None:
        await send(*args, **kwargs)
        strap.silent = strap.requests[-1] == TURN_ON

    coord._send_zepp = silent_after_the_write
    with pytest.raises(HomeAssistantError, match="could not be read back"):
        await _oxygen(coord).async_turn_on()
    assert strap.requests == [READ, TURN_ON, READ]
    # Written, and not known to have been taken: neither on nor off is shown
    assert not _oxygen(coord).available


async def test_two_changes_at_once_take_turns() -> None:
    coord, strap = _coordinator()
    send = strap.send

    async def slowly(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0)
        await send(*args, **kwargs)

    coord._send_zepp = slowly
    entity, other = _oxygen(coord), _switch(coord, "heart_health_monitoring")
    await asyncio.gather(entity.async_turn_on(), other.async_turn_on(), entity.async_turn_off())
    assert [request[0] for request in strap.requests] == [3, 5, 3] * 3
    assert strap.requests[1] == TURN_ON and strap.requests[7] == TURN_OFF
    assert entity.is_on is False and other.is_on is True


# --- the way to the strap -------------------------------------------------------------------------


async def test_with_the_live_stream_on_it_uses_that_session(monkeypatch: pytest.MonkeyPatch) -> None:
    coord, strap = _coordinator(live=True)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    await _oxygen(coord).async_turn_on()
    connect.assert_not_called()
    assert strap.requests == [READ, TURN_ON, READ]


@pytest.mark.parametrize("to_a_write", [TAKEN, REFUSED])
async def test_with_the_live_stream_off_it_opens_a_session_and_closes_it(
    to_a_write: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord, strap = _coordinator(live=False)
    connection, codec = Connection(), MagicMock()
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._setup_zepp_session = AsyncMock(return_value=codec)
    strap.to_a_write = to_a_write
    if to_a_write == TAKEN:
        await _oxygen(coord).async_turn_on()
        assert _oxygen(coord).is_on is True
    else:
        with pytest.raises(HomeAssistantError, match="did not accept"):
            await _oxygen(coord).async_turn_on()
    connect.assert_awaited_once()
    # The short session a wrist buzz opens: no poll of everything else comes with it
    coord._setup_zepp_session.assert_awaited_once_with(connection, full_poll=False)
    assert not connection.is_connected


async def test_it_does_not_take_the_strap_from_the_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    coord, strap = _coordinator(live=False)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._end_phone_pause = lambda: None  # Pause for Phone App is on
    with pytest.raises(HomeAssistantError, match="Pause for Phone App"):
        await _oxygen(coord).async_turn_on()
    connect.assert_not_called()
    assert strap.requests == []


async def test_a_strap_out_of_range_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    coord, strap = _coordinator(live=False)
    connect = AsyncMock()
    monkeypatch.setattr(co, "establish_connection", connect)
    coord._get_ble_device = lambda: None
    with pytest.raises(HomeAssistantError, match="not currently in BLE range"):
        await _oxygen(coord).async_turn_on()
    connect.assert_not_called()
    assert strap.requests == []


@pytest.mark.parametrize("live", [True, False])
async def test_a_link_that_fails_is_an_error(live: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    coord, strap = _coordinator(live=live)
    connection = Connection()
    monkeypatch.setattr(co, "establish_connection", AsyncMock(return_value=connection))
    coord._setup_zepp_session = AsyncMock(return_value=MagicMock())
    strap.link_error = co.BleakError("not connected")
    with pytest.raises(HomeAssistantError, match="Changing Blood Oxygen Monitoring failed: not connected"):
        await _oxygen(coord).async_turn_on()
    assert not connection.is_connected or live
    assert coord._settings_waiter is None and not coord._settings_change_lock.locked()


# --- when they are read ---------------------------------------------------------------------------


def _streaming(coord: co.HelioBleCoordinator) -> None:
    """The Continuous 1 Hz Stream is on and its session is up."""
    coord.state.continuous_hr_enabled = True
    coord._ensure_stream_task = MagicMock()
    coord._poll_extended_zepp_metrics = AsyncMock()


async def test_the_live_stream_asks_again_only_while_it_does_not_know(impatient) -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.silent = True  # no answer when the session began, and none now
    await coord._async_update_data()
    assert strap.requests == [READ_HEALTH]
    strap.silent = False
    await coord._async_update_data()
    assert strap.requests == [READ_HEALTH, *READ_BOTH]
    assert _oxygen(coord).is_on is False
    await coord._async_update_data()
    await coord._async_update_data()
    assert strap.requests == [READ_HEALTH, *READ_BOTH]
    assert coord._poll_extended_zepp_metrics.await_count == 4
    # A change that was not acknowledged is one more reason to ask
    strap.to_a_write = None
    with pytest.raises(HomeAssistantError):
        await _oxygen(coord).async_turn_on()
    strap.requests.clear()
    await coord._async_update_data()
    assert strap.requests == [READ_HEALTH] and _oxygen(coord).available


async def test_a_refusal_is_not_the_last_word_for_the_whole_live_session() -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.instead[READ_HEALTH] = b"\x04\x02"  # made up: refused once
    await coord._async_update_data()
    assert not _oxygen(coord).available
    strap.instead.clear()
    await coord._async_update_data()
    assert strap.requests == [*READ_BOTH, READ_HEALTH] and _oxygen(coord).available


async def test_a_group_that_is_always_refused_is_soon_left_alone() -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.instead[READ_WORKOUT] = b"\x04\x02"  # made up: a strap without this group
    for _ in range(5):
        await coord._async_update_data()
    assert strap.requests == [*READ_BOTH, READ_WORKOUT]
    assert _oxygen(coord).available


async def test_a_read_that_fails_does_not_hold_up_the_poll() -> None:
    coord, strap = _coordinator(live=True)
    _streaming(coord)
    strap.link_error = co.BleakError("write failed")
    await coord._async_update_data()
    assert strap.requests == [READ_HEALTH]
    coord._poll_extended_zepp_metrics.assert_awaited_once()
    assert coord.state.last_sync is not None


class Link:
    """The strap's end of a connection, chunk by chunk: the key, the directory, the settings."""

    def __init__(self, endpoints: dict[int, bool]) -> None:
        self.is_connected = True
        self.endpoints = endpoints  # endpoint -> whether its messages are encrypted
        self.strap = FakeSettings()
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
        if endpoint == SETTINGS:
            return self.strap.answer(payload)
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


async def test_a_session_reads_the_settings_when_it_begins() -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITH_SETTINGS)
    known_before_the_poll: list[bool | None] = []

    def poll(*_: Any, **__: Any) -> None:
        known_before_the_poll.append(_oxygen(coord).is_on)

    coord._poll_extended_zepp_metrics.side_effect = poll
    await coord._setup_zepp_session(link, full_poll=True)
    # Encrypted, as the strap's directory lists the endpoint, and each group asked for once
    assert link.asked(SETTINGS) == [(READ_HEALTH, True), (READ_WORKOUT, True)]
    assert known_before_the_poll == [False]
    assert coord._settings_versions == {0x08: 3, 0x09: 1}


async def test_a_session_asks_nothing_of_a_strap_without_the_endpoint() -> None:
    coord, _ = _coordinator(live=False)
    _real_session(coord)
    link = Link(WITHOUT_SETTINGS)
    await coord._setup_zepp_session(link, full_poll=True)
    assert link.asked(SETTINGS) == []
    assert coord.state.strap_settings == {}
    coord._poll_extended_zepp_metrics.assert_awaited_once()


async def test_the_short_session_of_a_wrist_buzz_does_not_read_them() -> None:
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
    entity = _oxygen(coord)
    # A poll has read the settings before, and has gone again
    await coord._setup_zepp_session(link, full_poll=True)
    link.arrived.clear()
    assert entity.available and entity.is_on is False
    await entity.async_turn_on()
    assert link.asked(SETTINGS) == [(READ, True), (TURN_ON, True), (READ, True)]
    assert link.strap.written == {OXYGEN: b"\x01"} and entity.is_on is True
    assert not link.is_connected


async def test_a_change_waits_for_a_directory_that_comes_late() -> None:
    coord, strap = _coordinator()
    coord._listed_endpoints = frozenset()
    change = asyncio.ensure_future(_oxygen(coord).async_turn_on())
    await asyncio.sleep(0.05)
    assert strap.requests == []
    coord._listed_endpoints = frozenset({SETTINGS})
    await asyncio.wait_for(change, 1)
    assert strap.requests == [READ, TURN_ON, READ]


# --- the entities ---------------------------------------------------------------------------------

ALL = [*switch.SETTING_SWITCHES, switch.ACTIVITY_DETECTION, *select.SETTING_SELECTS]


def test_only_what_does_not_vibrate_is_enabled_by_default() -> None:
    disabled = {d.key for d in ALL if not d.entity_registry_enabled_default}
    assert disabled == {
        "heart_health_quiet_in_sleep",
        "relaxation_reminder",
        "inactivity_reminder",
        "high_heart_rate_alert",
        "low_heart_rate_alert",
        "low_blood_oxygen_alert",
    }


def test_each_entity_has_its_own_setting_that_may_be_written() -> None:
    settings = [(d.group, d.code) for d in ALL]
    assert len(set(settings)) == len(settings) == 14
    assert set(settings) == set(pr.WRITABLE_SETTINGS)


def test_they_are_settings_of_the_strap() -> None:
    coord, _ = _coordinator()
    for desc in ALL:
        make = _select if desc in select.SETTING_SELECTS else _switch
        entity = make(coord, desc.key)
        assert entity.unique_id == f"{FAKE_ADDRESS}_{desc.key}"
        assert entity.translation_key == desc.key
        assert entity.entity_category is EntityCategory.CONFIG
        assert entity.entity_registry_enabled_default is desc.entity_registry_enabled_default


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json"])
def test_they_have_a_name_an_icon_and_a_text_for_every_option(path: str) -> None:
    texts = json.loads((COMPONENT / path).read_text())["entity"]
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    for desc in ALL:
        platform = "select" if desc in select.SETTING_SELECTS else "switch"
        text = texts[platform][desc.key]
        assert text["name"] == desc.name
        assert re.fullmatch(r"mdi:[a-z-]+", icons[platform][desc.key]["default"])
        if platform == "select":
            assert set(text["state"]) == set(desc.labels.values())
