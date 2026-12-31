"""The strap's settings service, endpoint 0x000A: its messages, and the action that lists the settings.

The messages marked as the strap's own are what a Helio Strap with firmware 3.3.6.5
answered. The others are made up, to show where decoding stops. Nothing here is
connected to anything, and every address and key is invented.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

import voluptuous as vol
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

import custom_components.amazfit_helio_ble as integration
from custom_components.amazfit_helio_ble import coordinator as co
from custom_components.amazfit_helio_ble import protocol as pr
from custom_components.amazfit_helio_ble.const import DOMAIN
from custom_components.amazfit_helio_ble.models import HelioStrapState

COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
FAKE_ADDRESS = "AA:BB:CC:00:11:22"
ACTION = "read_strap_settings"

BOOL, BYTE, SHORT, INT, TIME = 0x0B, 0x10, 0x01, 0x03, 0x30
SHORT_LIST, BYTE_LIST, STRING = 0x02, 0x11, 0x20


def _hex(text: str) -> bytes:
    return bytes.fromhex(text)


# --- the strap's own answers ----------------------------------------------------------------------

GROUPS = _hex("02 03 05 00 0b 08 09 0a")
# Blood oxygen monitoring and its low alert, before and after the monitoring was turned on
BLOOD_OXYGEN_OFF = _hex("04 01 08 03 00 02 31 0b 00 32 10 00")
BLOOD_OXYGEN_ON = _hex("04 01 08 03 00 02 31 0b 01 32 10 00")
ACTIVITY_AND_BLOOD_OXYGEN = _hex("04 01 08 03 00 02 04 0b 00 31 0b 01")
TURN_ON = _hex("05 08 03 00 01 31 0b 01")

# The health group, every setting, without constraints
HEALTH = _hex(
    "04 01 08 03 00 1f"
    " 01 10 fe"
    " 02 10 00"
    " 03 10 00"
    " 04 0b 00"
    " 83 0b 01"
    " 11 0b 01"
    " 12 0b 01"
    " 13 0b 01"
    " 14 0b 00"
    " 15 0b 00"
    " 16 0b 01"
    " 17 0b 00"
    " 18 10 01"
    " 31 0b 00"
    " 32 10 00"
    " 41 0b 01"
    " 42 30 08 00"
    " 43 30 15 00"
    " 44 0b 01"
    " 45 30 0c 00"
    " 46 30 0e 00"
    " 51 0b 01"
    " 52 03 40 1f 00 00"
    " 53 01 2c 01"
    " 54 03 58 02 00 00"
    " 55 01 e0 01"
    " 56 01 0c 00"
    " 57 01 1e 00"
    " 71 10 00"
    " 21 0b 00"
    " 22 0b 00"
)
HEALTH_VALUES = [
    (0x01, BYTE, 254),
    (0x02, BYTE, 0),
    (0x03, BYTE, 0),
    (0x04, BOOL, False),
    (0x83, BOOL, True),
    (0x11, BOOL, True),
    (0x12, BOOL, True),
    (0x13, BOOL, True),
    (0x14, BOOL, False),
    (0x15, BOOL, False),
    (0x16, BOOL, True),
    (0x17, BOOL, False),
    (0x18, BYTE, 1),
    (0x31, BOOL, False),
    (0x32, BYTE, 0),
    (0x41, BOOL, True),
    (0x42, TIME, "08:00"),
    (0x43, TIME, "21:00"),
    (0x44, BOOL, True),
    (0x45, TIME, "12:00"),
    (0x46, TIME, "14:00"),
    (0x51, BOOL, True),
    (0x52, INT, 8000),
    (0x53, SHORT, 300),
    (0x54, INT, 600),
    (0x55, SHORT, 480),
    (0x56, SHORT, 12),
    (0x57, SHORT, 30),
    (0x71, BYTE, 0),
    (0x21, BOOL, False),
    (0x22, BOOL, False),
]

# The same group with constraints, read after the monitoring was turned on
HEALTH_WITH_CONSTRAINTS = _hex(
    "04 01 08 03 01 1f"
    " 01 10 fe 06 00 fe 01 05 0a 1e"
    " 02 10 00 07 00 64 6e 78 82 8c 96"
    " 03 10 00 04 00 28 2d 32"
    " 04 0b 00"
    " 83 0b 01"
    " 11 0b 01"
    " 12 0b 01"
    " 13 0b 01"
    " 14 0b 00"
    " 15 0b 00"
    " 16 0b 01"
    " 17 0b 00"
    " 18 10 01 06 00 01 05 0a 0f 1e"
    " 31 0b 01"
    " 32 10 00 04 00 50 55 5a"
    " 41 0b 01"
    " 42 30 08 00"
    " 43 30 15 00"
    " 44 0b 01"
    " 45 30 0c 00"
    " 46 30 0e 00"
    " 51 0b 01"
    " 52 03 40 1f 00 00 d0 07 00 00 30 75 00 00"
    " 53 01 2c 01 c8 00 b8 0b"
    " 54 03 58 02 00 00 58 02 00 00 a0 8c 00 00"
    " 55 01 e0 01 00 00 a0 05"
    " 56 01 0c 00 06 00 10 00"
    " 57 01 1e 00 05 00 5a 00"
    " 71 10 00 02 00 01"
    " 21 0b 00"
    " 22 0b 00"
)
ALLOWED = {
    0x01: (0, 254, 1, 5, 10, 30),
    0x02: (0, 100, 110, 120, 130, 140, 150),
    0x03: (0, 40, 45, 50),
    0x18: (0, 1, 5, 10, 15, 30),
    0x32: (0, 80, 85, 90),
    0x71: (0, 1),
}
RANGES = {
    0x52: (2000, 30000),
    0x53: (200, 3000),
    0x54: (600, 36000),
    0x55: (0, 1440),
    0x56: (6, 16),
    0x57: (5, 90),
}

# The other groups, every setting, without constraints
GROUP_09 = _hex(
    "04 01 09 01 00 0b"
    " 04 10 01"
    " 05 02 06 50 00 64 00 78 00 8c 00 a0 00 b4 00"
    " 06 02 06 62 00 76 00 89 00 9d 00 b1 00 c5 00"
    " 07 01 41 00"
    " 20 10 00"
    " 30 0b 00"
    " 31 30 11 00"
    " 40 11 00"
    " 42 10 01"
    " 50 10 00"
    " 51 10 00"
)
GROUP_0A = _hex("04 01 0a 01 00 03 09 0b 01 2c 0b 01 2d 0b 00")
GROUP_0B = _hex("04 01 0b 01 00 03 01 0b 00 02 0b 00 03 0b 00")
GROUP_00 = _hex("04 01 00 01 00 03 0b 0b 01 0c 0b 00 10 0b 01")


def _values(group: pr.ZeppSettingsGroup | None) -> list[tuple[int, int, object]]:
    assert group is not None
    return [(setting.code, setting.type, setting.value) for setting in group.settings]


def _head(group: pr.ZeppSettingsGroup | None) -> tuple[int, int, bool, int]:
    """Group, version, whether constraints are included, and the announced count."""
    assert group is not None
    return group.group, group.version, group.with_constraints, group.announced


# --- asking ---------------------------------------------------------------------------------------


def test_the_endpoint_and_its_name() -> None:
    assert pr.ENDPOINT_CONFIG == 0x000A
    assert pr.KNOWN_ENDPOINT_NAMES[pr.ENDPOINT_CONFIG] == "strap_settings"


def test_the_groups_are_asked_for_and_listed() -> None:
    assert pr.build_config_capabilities_000a() == _hex("01")
    assert pr.parse_config_capabilities_000a(GROUPS) == (0x00, 0x0B, 0x08, 0x09, 0x0A)


@pytest.mark.parametrize("answer", ["", "02", "02 03", "04 01 08 03 00 00", "06 01"])
def test_what_is_not_a_list_of_groups_is_not_read_as_one(answer: str) -> None:
    assert pr.parse_config_capabilities_000a(_hex(answer)) is None


def test_a_list_of_groups_that_is_cut_short_gives_the_groups_that_arrived() -> None:
    assert pr.parse_config_capabilities_000a(GROUPS[:-2]) == (0x00, 0x0B, 0x08)
    assert pr.parse_config_capabilities_000a(_hex("02 03 00")) == ()


@pytest.mark.parametrize(
    ("group", "codes", "constraints", "sent"),
    [
        (0x08, (0x31, 0x32), False, "03 00 08 02 31 32"),
        (0x08, (0x04, 0x31), False, "03 00 08 02 04 31"),
        (0x08, (), False, "03 00 08 00"),
        (0x08, (), True, "03 01 08 00"),
        (0x09, (), False, "03 00 09 00"),
        (0x0A, (), False, "03 00 0a 00"),
        (0x0B, (), False, "03 00 0b 00"),
        (0x00, (), False, "03 00 00 00"),
    ],
)
def test_a_read_is_built_as_it_was_sent_to_the_strap(
    group: int, codes: tuple[int, ...], constraints: bool, sent: str
) -> None:
    built = pr.build_config_read_000a(group, codes, with_constraints=constraints)
    assert built == _hex(sent)


def test_a_write_is_built_as_it_was_sent_to_the_strap() -> None:
    health, monitoring = pr.CONFIG_GROUP_HEALTH, pr.HEALTH_SPO2_ALL_DAY_MONITORING
    assert (health, monitoring, pr.HEALTH_SPO2_LOW_ALERT) == (0x08, 0x31, 0x32)
    assert pr.build_config_write_000a(health, 3, [(monitoring, BOOL, True)]) == TURN_ON
    turn_off = pr.build_config_write_000a(health, 3, [(monitoring, BOOL, False)])
    assert turn_off == _hex("05 08 03 00 01 31 0b 00")


def test_a_write_carries_the_version_it_is_given_and_every_setting() -> None:
    # Made up: no such write has been sent to a strap
    settings = [
        (0x31, BOOL, 7),
        (0x32, BYTE, 90),
        (0x53, SHORT, 300),
        (0x52, INT, 8000),
    ]
    assert pr.build_config_write_000a(0x08, 4, settings) == _hex(
        "05 08 04 00 04  31 0b 01  32 10 5a  53 01 2c 01  52 03 40 1f 00 00"
    )


@pytest.mark.parametrize(
    "kind", [TIME, SHORT_LIST, BYTE_LIST, STRING, 0x21, 0x40, 0x50]
)
def test_only_a_value_of_a_fixed_width_can_be_written(kind: int) -> None:
    with pytest.raises(ValueError, match="cannot be written"):
        pr.build_config_write_000a(0x08, 3, [(0x42, kind, 8)])


@pytest.mark.parametrize(
    ("kind", "value"), [(BYTE, 256), (BYTE, -1), (SHORT, 65536), (INT, 2**32)]
)
def test_a_value_that_does_not_fit_its_type_is_not_written(
    kind: int, value: int
) -> None:
    with pytest.raises(ValueError, match="does not fit"):
        pr.build_config_write_000a(0x08, 3, [(0x32, kind, value)])


# --- the answer to a write ------------------------------------------------------------------------


def test_the_strap_says_whether_it_took_a_write() -> None:
    assert pr.parse_config_ack_000a(_hex("06 01")) is True
    assert pr.parse_config_ack_000a(_hex("06 00")) is False
    assert pr.parse_config_ack_000a(_hex("06 02")) is False


@pytest.mark.parametrize("answer", ["", "06", "04 01", "02 03 05 00 0b 08 09 0a"])
def test_what_is_not_an_answer_to_a_write_is_not_read_as_one(answer: str) -> None:
    assert pr.parse_config_ack_000a(_hex(answer)) is None
    assert pr.parse_config_ack_000a(BLOOD_OXYGEN_ON) is None


# --- the answer to a read -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "monitoring"), [(BLOOD_OXYGEN_OFF, False), (BLOOD_OXYGEN_ON, True)]
)
def test_the_blood_oxygen_settings_are_decoded(answer: bytes, monitoring: bool) -> None:
    group = pr.parse_config_response_000a(answer)
    assert group is not None and group.complete
    assert _head(group) == (0x08, 3, False, 2)
    assert _values(group) == [(0x31, BOOL, monitoring), (0x32, BYTE, 0)]
    assert group.get(0x31) == pr.ZeppSetting(0x31, BOOL, monitoring)
    assert group.get(0x33) is None


def test_two_settings_that_were_asked_for_by_code_are_decoded() -> None:
    group = pr.parse_config_response_000a(ACTIVITY_AND_BLOOD_OXYGEN)
    assert group is not None and group.complete
    assert _values(group) == [(0x04, BOOL, False), (0x31, BOOL, True)]


def test_the_whole_health_group_is_decoded() -> None:
    assert len(HEALTH) == 113
    group = pr.parse_config_response_000a(HEALTH)
    assert group is not None and group.complete and group.undecoded == b""
    assert _head(group) == (0x08, 3, False, 31)
    assert _values(group) == HEALTH_VALUES
    for setting in group.settings:
        assert (setting.allowed, setting.minimum, setting.maximum) == (None, None, None)


def test_the_whole_health_group_is_decoded_with_its_constraints() -> None:
    assert len(HEALTH_WITH_CONSTRAINTS) == 180
    group = pr.parse_config_response_000a(HEALTH_WITH_CONSTRAINTS)
    assert group is not None and group.complete and group.undecoded == b""
    assert _head(group) == (0x08, 3, True, 31)
    # The same values, but for the monitoring that had been turned on in between
    assert _values(group) == [
        (code, kind, True if code == 0x31 else value)
        for code, kind, value in HEALTH_VALUES
    ]
    allowed = {s.code: s.allowed for s in group.settings if s.allowed is not None}
    ranges = {
        s.code: (s.minimum, s.maximum) for s in group.settings if s.maximum is not None
    }
    assert allowed == ALLOWED
    assert ranges == RANGES
    # A bool and a time come without constraints, everything else with them
    for setting in group.settings:
        constrained = setting.allowed is not None or setting.minimum is not None
        assert constrained is (setting.type not in (BOOL, TIME)), hex(setting.code)


def test_the_group_of_eleven_is_decoded_with_its_lists() -> None:
    group = pr.parse_config_response_000a(GROUP_09)
    assert group is not None and group.complete
    assert _head(group) == (0x09, 1, False, 11)
    assert _values(group) == [
        (0x04, BYTE, 1),
        (0x05, SHORT_LIST, (80, 100, 120, 140, 160, 180)),
        (0x06, SHORT_LIST, (98, 118, 137, 157, 177, 197)),
        (0x07, SHORT, 65),
        (0x20, BYTE, 0),
        (0x30, BOOL, False),
        (0x31, TIME, "17:00"),
        (0x40, BYTE_LIST, ()),
        (0x42, BYTE, 1),
        (0x50, BYTE, 0),
        (0x51, BYTE, 0),
    ]


@pytest.mark.parametrize(
    ("answer", "number", "values"),
    [
        (GROUP_0A, 0x0A, [(0x09, True), (0x2C, True), (0x2D, False)]),
        (GROUP_0B, 0x0B, [(0x01, False), (0x02, False), (0x03, False)]),
        (GROUP_00, 0x00, [(0x0B, True), (0x0C, False), (0x10, True)]),
    ],
)
def test_the_groups_of_three_switches_are_decoded(
    answer: bytes, number: int, values: list[tuple[int, bool]]
) -> None:
    group = pr.parse_config_response_000a(answer)
    assert group is not None and group.complete
    assert _head(group) == (number, 1, False, 3)
    assert _values(group) == [(code, BOOL, value) for code, value in values]


@pytest.mark.parametrize("status", [0x00, 0x02, 0xFF])
def test_an_answer_with_a_status_other_than_ok_is_not_read(status: int) -> None:
    refused = bytes([0x04, status]) + BLOOD_OXYGEN_ON[2:]
    assert pr.parse_config_response_000a(refused) is None


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "04",
        "04 01 08 03 00",
        "06 01",
        "02 03 05 00 0b 08 09 0a",
        "03 00 08 02 31 32",
    ],
)
def test_what_is_not_an_answer_to_a_read_is_not_read_as_one(answer: str) -> None:
    assert pr.parse_config_response_000a(_hex(answer)) is None


@pytest.mark.parametrize("kind", [0x50, 0x21, 0x40, 0x7F])
def test_decoding_stops_at_a_type_it_does_not_know(kind: int) -> None:
    # The strap's answer with a made-up setting of another type between its two settings
    made_up = bytes([0x77, kind, 0xAA, 0xBB])
    answer = _hex("04 01 08 03 00 03  31 0b 01") + made_up + _hex("32 10 00")
    group = pr.parse_config_response_000a(answer)
    assert group is not None and not group.complete
    assert _head(group) == (0x08, 3, False, 3)
    assert _values(group) == [(0x31, BOOL, True)]
    assert group.undecoded == made_up + _hex("32 10 00")
    assert group.get(0x32) is None


def test_an_answer_that_is_cut_short_gives_the_settings_that_arrived_whole() -> None:
    whole = pr.parse_config_response_000a(HEALTH)
    assert whole is not None
    for length in range(6, len(HEALTH)):
        group = pr.parse_config_response_000a(HEALTH[:length])
        assert group is not None and not group.complete, length
        assert group.settings == whole.settings[: len(group.settings)], length
        assert len(group.settings) < 31
        # Nothing of the answer is lost: what was not decoded is kept as it came
        assert HEALTH[:length].endswith(group.undecoded)
    # Cut in the middle of the four bytes of an int: everything before it is there
    middle = HEALTH.index(_hex("52 03 40 1f")) + 4
    cut = pr.parse_config_response_000a(HEALTH[:middle])
    assert cut is not None and [s.code for s in cut.settings][-1] == 0x51
    assert cut.undecoded == _hex("52 03 40 1f")


def test_an_answer_with_constraints_that_is_cut_short_stops_cleanly_too() -> None:
    whole = pr.parse_config_response_000a(HEALTH_WITH_CONSTRAINTS)
    assert whole is not None
    for length in range(6, len(HEALTH_WITH_CONSTRAINTS)):
        group = pr.parse_config_response_000a(HEALTH_WITH_CONSTRAINTS[:length])
        assert group is not None and not group.complete, length
        assert group.settings == whole.settings[: len(group.settings)], length


def test_the_blood_oxygen_answer_cut_before_its_value_has_no_setting() -> None:
    group = pr.parse_config_response_000a(BLOOD_OXYGEN_ON[:8])
    assert group is not None and group.settings == () and group.get(0x31) is None
    assert group.undecoded == _hex("31 0b")


def test_bytes_after_the_announced_settings_are_not_decoded() -> None:
    group = pr.parse_config_response_000a(BLOOD_OXYGEN_ON + _hex("33 0b 01"))
    assert group is not None and not group.complete
    assert _values(group) == [(0x31, BOOL, True), (0x32, BYTE, 0)]
    assert group.undecoded == _hex("33 0b 01")


def test_an_answer_that_announces_more_than_it_holds_is_not_complete() -> None:
    group = pr.parse_config_response_000a(_hex("04 01 08 03 00 03  31 0b 01  32 10 00"))
    assert group is not None and not group.complete
    assert len(group.settings) == 2 and group.undecoded == b""


@pytest.mark.parametrize("flag", [0x02, 0xFF])
def test_a_constraints_flag_that_is_neither_0_nor_1_decodes_nothing(flag: int) -> None:
    answer = BLOOD_OXYGEN_ON[:4] + bytes([flag]) + BLOOD_OXYGEN_ON[5:]
    group = pr.parse_config_response_000a(answer)
    assert group is not None and group.settings == ()
    assert group.undecoded == BLOOD_OXYGEN_ON[6:]


@pytest.mark.parametrize(
    "setting",
    [
        "05 02 02 50 00 64 00  01 02 00 00",  # a short list
        "40 11 02 01 02  01 00",  # a byte list
        "60 20 68 69 00  08 00 00 00",  # a string
    ],
)
def test_decoding_stops_at_a_list_or_a_string_with_constraints(setting: str) -> None:
    # Made up: how these are laid out with constraints is not known
    answer = _hex("04 01 09 01 01 02  04 10 01 02 00 01") + _hex(setting)
    group = pr.parse_config_response_000a(answer)
    assert group is not None and not group.complete
    assert group.settings == (pr.ZeppSetting(0x04, BYTE, 1, allowed=(0, 1)),)
    assert group.undecoded == _hex(setting)


def test_a_string_without_constraints_is_decoded() -> None:
    # Made up: the strap sent no string
    answer = _hex("04 01 07 01 00 02  60 20 68 65 6c 69 6f 00  61 0b 01")
    group = pr.parse_config_response_000a(answer)
    assert group is not None and group.complete
    assert _values(group) == [(0x60, STRING, "helio"), (0x61, BOOL, True)]
    unfinished = pr.parse_config_response_000a(_hex("04 01 07 01 00 01  60 20 68 69"))
    assert unfinished is not None and unfinished.settings == ()
    assert unfinished.undecoded == _hex("60 20 68 69")


def test_decoding_stops_at_a_list_that_is_cut_short() -> None:
    answer = GROUP_09[: GROUP_09.index(_hex("06 02 06")) + 8]
    group = pr.parse_config_response_000a(answer)
    assert group is not None
    assert [s.code for s in group.settings] == [0x04, 0x05]
    assert group.undecoded == _hex("06 02 06 62 00 76 00 89")


# --- names ----------------------------------------------------------------------------------------


def test_only_what_is_identified_has_a_name() -> None:
    names = pr.CONFIG_SETTING_NAMES[pr.CONFIG_GROUP_HEALTH]
    codes = {code for code, _, _ in HEALTH_VALUES}
    assert codes - set(names) == {0x15, 0x16, 0x17, 0x18, 0x21, 0x22, 0x71, 0x83}
    assert set(names) <= codes
    assert names[0x31] == "spo2_all_day_monitoring"
    assert names[0x32] == "spo2_low_alert"
    assert {names[code] for code in range(0x41, 0x47)} == {"inactivity_warnings"}
    assert {names[code] for code in range(0x51, 0x58)} == {"goals"}
    assert pr.CONFIG_GROUP_NAMES == {0x08: "health"}
    assert set(pr.CONFIG_SETTING_NAMES) == {0x08}


def test_every_type_the_strap_sent_has_a_name() -> None:
    answers = (HEALTH, GROUP_09)
    sent = {
        kind
        for answer in answers
        for _, kind, _ in _values(pr.parse_config_response_000a(answer))
    }
    assert sent == {BOOL, BYTE, SHORT, INT, TIME, SHORT_LIST, BYTE_LIST}
    assert {pr.CONFIG_TYPE_NAMES[kind] for kind in sent} == {
        "bool",
        "byte",
        "short",
        "int",
        "time",
        "short_list",
        "byte_list",
    }
    assert 0x50 not in pr.CONFIG_TYPE_NAMES


# --- the action that lists the settings -----------------------------------------------------------


# What the strap answered to each request. The other groups were not read with constraints
ANSWERS = {
    "01": GROUPS,
    "03 00 00 00": GROUP_00,
    "03 00 0b 00": GROUP_0B,
    "03 00 08 00": HEALTH,
    "03 01 08 00": HEALTH_WITH_CONSTRAINTS,
    "03 00 09 00": GROUP_09,
    "03 00 0a 00": GROUP_0A,
}
GROUP_KEYS = {"group", "name", "version", "announced", "complete", "settings"} | {
    "undecoded_hex",
    "answer_hex",
    "answer_with_allowed_values_hex",
}
SETTING_KEYS = {"code", "name", "type", "value"}
LIMIT_KEYS = {"allowed", "min", "max"}


class Strap:
    """A strap that answers what the real one answered, and nothing where that is not known."""

    def __init__(self, coord: co.HelioBleCoordinator) -> None:
        self.coord = coord
        self.answers = {_hex(asked): answer for asked, answer in ANSWERS.items()}
        self.requests: list[bytes] = []

    async def send(
        self, _client: Any, _codec: Any, endpoint: int, payload: bytes, encrypt=None
    ) -> None:
        assert endpoint == pr.ENDPOINT_CONFIG
        self.requests.append(payload)
        answer = self.answers.get(payload)
        if answer is not None:
            self.coord._on_settings_payload(answer)


@pytest.fixture
def coord(monkeypatch: pytest.MonkeyPatch) -> co.HelioBleCoordinator:
    """A coordinator with a live session to a strap that lists the settings endpoint."""
    # A request the strap leaves unanswered is given up on at once
    monkeypatch.setattr(co, "_SETTINGS_ANSWER_TIMEOUT_S", 0.02)
    c = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    c.state = HelioStrapState(address=FAKE_ADDRESS, name="Strap", fw_version="3.3.6.5")
    c.address = FAKE_ADDRESS
    c.hass = MagicMock()
    c._auth_key = bytes(16)
    c._lock = asyncio.Lock()
    c._settings_lock = asyncio.Lock()
    c._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES, pr.ENDPOINT_CONFIG})
    c._active_client = MagicMock(is_connected=True)
    c._active_codec = MagicMock()
    c.async_update_listeners = MagicMock()
    c.strap = Strap(c)
    c._send_zepp = c.strap.send
    return c


async def test_the_action_returns_every_group_the_strap_lists(coord) -> None:
    result = await coord.async_read_strap_settings()
    assert json.loads(json.dumps(result)) == result  # it can be given back as an answer
    assert set(result) == {"firmware", "groups_hex", "groups"}
    assert result["firmware"] == "3.3.6.5"
    assert result["groups_hex"] == GROUPS.hex()
    listed = [group["group"] for group in result["groups"]]
    assert listed == ["0x00", "0x0B", "0x08", "0x09", "0x0A"]
    for group in result["groups"]:
        assert set(group) == GROUP_KEYS
        assert group["complete"] is True and group["undecoded_hex"] == ""
        assert len(group["settings"]) == group["announced"]
        for setting in group["settings"]:
            assert SETTING_KEYS <= set(setting) <= SETTING_KEYS | LIMIT_KEYS


async def test_the_action_only_reads(coord) -> None:
    await coord.async_read_strap_settings()
    groups = (0x00, 0x0B, 0x08, 0x09, 0x0A)
    reads = [bytes([0x03, flag, group, 0x00]) for group in groups for flag in (0, 1)]
    assert coord.strap.requests == [_hex("01"), *reads]
    assert {request[0] for request in coord.strap.requests} == {0x01, 0x03}
    # What the strap holds is not shown on the switch by this, and not changed
    assert coord.state.blood_oxygen_monitoring is None
    coord.async_update_listeners.assert_not_called()


async def test_the_health_group_comes_with_names_and_allowed_values(coord) -> None:
    result = await coord.async_read_strap_settings()
    health = result["groups"][2]
    assert (health["group"], health["name"], health["version"]) == ("0x08", "health", 3)
    assert health["announced"] == 31
    assert health["answer_hex"] == HEALTH.hex()
    assert health["answer_with_allowed_values_hex"] == HEALTH_WITH_CONSTRAINTS.hex()
    by_code = {setting["code"]: setting for setting in health["settings"]}
    assert list(by_code) == [f"0x{code:02X}" for code, _, _ in HEALTH_VALUES]
    # The values are the ones of the answer without constraints
    assert by_code["0x31"] == {
        "code": "0x31",
        "name": "spo2_all_day_monitoring",
        "type": "bool",
        "value": False,
    }
    assert by_code["0x32"] == {
        "code": "0x32",
        "name": "spo2_low_alert",
        "type": "byte",
        "value": 0,
        "allowed": [0, 80, 85, 90],
    }
    assert by_code["0x52"] == {
        "code": "0x52",
        "name": "goals",
        "type": "int",
        "value": 8000,
        "min": 2000,
        "max": 30000,
    }
    assert by_code["0x55"]["min"] == 0 and by_code["0x55"]["max"] == 1440
    assert by_code["0x42"] == {
        "code": "0x42",
        "name": "inactivity_warnings",
        "type": "time",
        "value": "08:00",
    }
    # What is not identified is listed without a name
    unnamed = [code for code, setting in by_code.items() if setting["name"] is None]
    assert unnamed == ["0x83", "0x15", "0x16", "0x17", "0x18", "0x71", "0x21", "0x22"]
    assert by_code["0x18"]["allowed"] == [0, 1, 5, 10, 15, 30]


async def test_a_group_that_was_read_without_constraints_only_is_still_listed(
    coord,
) -> None:
    result = await coord.async_read_strap_settings()
    other = result["groups"][3]
    assert (other["group"], other["name"], other["version"]) == ("0x09", None, 1)
    assert other["answer_hex"] == GROUP_09.hex()
    assert other["answer_with_allowed_values_hex"] is None
    assert [s["name"] for s in other["settings"]] == [None] * 11
    assert other["settings"][1] == {
        "code": "0x05",
        "name": None,
        "type": "short_list",
        "value": [80, 100, 120, 140, 160, 180],
    }
    assert other["settings"][7]["value"] == []


async def test_a_group_the_strap_does_not_answer_for_is_listed_empty(coord) -> None:
    del coord.strap.answers[_hex("03 00 0a 00")]
    result = await coord.async_read_strap_settings()
    assert result["groups"][4] == {
        "group": "0x0A",
        "name": None,
        "version": None,
        "announced": None,
        "complete": False,
        "settings": [],
        "undecoded_hex": "",
        "answer_hex": None,
        "answer_with_allowed_values_hex": None,
    }


async def test_what_the_action_cannot_decode_is_given_as_it_came(coord) -> None:
    # Made up: the strap's answer with a setting of an unknown type between its two
    made_up = _hex("04 01 0a 01 00 03  09 0b 01  77 50 aa  2d 0b 00")
    coord.strap.answers[_hex("03 00 0a 00")] = made_up
    # Made up too: an answer for another group than the one asked for is not decoded
    coord.strap.answers[_hex("03 01 0a 00")] = HEALTH_WITH_CONSTRAINTS
    group = (await coord.async_read_strap_settings())["groups"][4]
    assert group["complete"] is False and group["announced"] == 3
    assert [setting["code"] for setting in group["settings"]] == ["0x09"]
    assert group["undecoded_hex"] == "7750aa2d0b00"
    assert group["answer_hex"] == made_up.hex()
    assert group["answer_with_allowed_values_hex"] == HEALTH_WITH_CONSTRAINTS.hex()
    assert "allowed" not in group["settings"][0]


async def test_the_action_says_why_it_has_nothing(coord) -> None:
    del coord.strap.answers[_hex("01")]
    with pytest.raises(HomeAssistantError, match="did not list its groups"):
        await coord.async_read_strap_settings()
    coord._listed_endpoints = frozenset({pr.ENDPOINT_SERVICES})
    with pytest.raises(HomeAssistantError, match="no settings endpoint"):
        await coord.async_read_strap_settings()
    coord._auth_key = None
    with pytest.raises(HomeAssistantError, match="need the strap's key"):
        await coord.async_read_strap_settings()
    assert coord.strap.requests == [_hex("01")]


def _registered() -> tuple[MagicMock, Any, dict[str, Any]]:
    """Set the integration up and return the action as Home Assistant was given it."""
    hass = MagicMock()
    hass.data = {}
    assert asyncio.run(integration.async_setup(hass, {})) is True
    for call in hass.services.async_register.call_args_list:
        domain, name, handler = call.args
        if (domain, name) == (DOMAIN, ACTION):
            return hass, handler, call.kwargs
    raise AssertionError(f"{ACTION} is not registered")


def test_the_action_answers_and_takes_no_data() -> None:
    _, _, registered = _registered()
    assert registered["supports_response"] is SupportsResponse.ONLY
    assert registered["schema"]({}) == {}
    with pytest.raises(vol.Invalid):
        registered["schema"]({"payload": "05 08"})


def test_the_action_reads_the_strap_that_has_its_key_and_a_session() -> None:
    hass, handler, _ = _registered()
    with pytest.raises(ServiceValidationError, match="No Amazfit Helio Strap"):
        asyncio.run(handler(MagicMock(data={})))

    def strap(*, key: bool, live: bool) -> MagicMock:
        answer = AsyncMock(return_value={"groups": []})
        return MagicMock(
            has_auth_key=key, has_live_session=live, async_read_strap_settings=answer
        )

    without_key = strap(key=False, live=False)
    with_key = strap(key=True, live=False)
    live = strap(key=True, live=True)
    hass.data[DOMAIN] = {"a": without_key, "b": with_key}
    assert asyncio.run(handler(MagicMock(data={}))) == {"groups": []}
    with_key.async_read_strap_settings.assert_awaited_once()
    hass.data[DOMAIN]["c"] = live
    asyncio.run(handler(MagicMock(data={})))
    live.async_read_strap_settings.assert_awaited_once()
    with_key.async_read_strap_settings.assert_awaited_once()
    without_key.async_read_strap_settings.assert_not_called()


def test_the_action_is_described_where_home_assistant_looks_for_it() -> None:
    services = (COMPONENT / "services.yaml").read_text().splitlines()
    assert f"{ACTION}:" in services
    for path in ("strings.json", "translations/en.json"):
        text = json.loads((COMPONENT / path).read_text())["services"][ACTION]
        assert text["name"] == "Read strap settings"
        assert "only reads" in text["description"]
    icons = json.loads((COMPONENT / "icons.json").read_text())["services"]
    assert icons[ACTION]["service"].startswith("mdi:")
