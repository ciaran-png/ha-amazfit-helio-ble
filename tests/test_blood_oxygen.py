"""The blood oxygen log: decoding, and that it is read only for an enabled sensor.

The record layout is the one in a log a user shared from a strap with firmware 3.27.0.1: one
version byte, then 65-byte records. The times here are made up, unless a test says otherwise.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import struct
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble import protocol as pr  # noqa: E402
from custom_components.amazfit_helio_ble import sensor as sensor_module  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402

COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
MOSCOW = dt.timezone(dt.timedelta(hours=3))
NOW = dt.datetime(2026, 3, 10, 9, 0, tzinfo=MOSCOW)
MINUTE = dt.timedelta(minutes=1)
LOG = pr.FETCH_BLOOD_OXYGEN


def _record(at: dt.datetime, reading: int, *more: int) -> bytes:
    """One record: time, reading, then the few further bytes the strap fills, padded with zeros."""
    return struct.pack("<IB", int(at.timestamp()), reading) + bytes(more).ljust(60, b"\x00")


def _log(*records: bytes, version: int = 2) -> bytes:
    return bytes([version]) + b"".join(records)


def _header(count: int, first: dt.datetime, tz: dt.tzinfo) -> bytes:
    local = first.astimezone(tz)
    quarters = int(local.utcoffset().total_seconds() // 900)
    return b"\x10\x01\x01" + struct.pack(
        "<IHBBBBBb", count, local.year, local.month, local.day, local.hour, local.minute, local.second, quarters
    ) + b"\x00"


# --- decoding -------------------------------------------------------------------------------------


def test_the_shared_layout_is_decoded() -> None:
    # The first bytes of the three records in the shared log: 5e 5c 5e, 5e 5d 5e, 60 5e 60
    t = NOW - 30 * MINUTE
    log = _log(_record(t, 0x5E, 0x5C, 0x5E), _record(t + 10 * MINUTE, 0x5E, 0x5D, 0x5E), _record(t + 15 * MINUTE, 0x60, 0x5E, 0x60))
    assert len(log) == 1 + 3 * 65
    assert pr.parse_blood_oxygen_25(log) == [
        (int(t.timestamp()), 94),
        (int((t + 10 * MINUTE).timestamp()), 94),
        (int((t + 15 * MINUTE).timestamp()), 96),
    ]


def test_the_first_readings_of_firmware_3_3_6_5_have_that_layout_too() -> None:
    # As the strap sent them, soon after its blood oxygen monitoring was switched on
    readings = ("9be2356b 60 60 60", "c7e3356b 61 61 60", "4be7356b 61 61 56")
    log = b"\x02" + b"".join(bytes.fromhex(r).ljust(65, b"\x00") for r in readings)
    decoded = pr.parse_blood_oxygen_25(log)
    assert [percent for _, percent in decoded] == [96, 97, 97]
    first, second, third = (ts for ts, _ in decoded)
    assert (second - first, third - second) == (300, 900)


def test_the_top_bit_is_a_flag_and_not_part_of_the_reading() -> None:
    assert pr.parse_blood_oxygen_25(_log(_record(NOW, 0x80 | 97))) == [(int(NOW.timestamp()), 97)]


@pytest.mark.parametrize("reading", [0, 49, 101, 127, 0x80, 0xFF])
def test_a_reading_that_cannot_be_a_percentage_is_left_out(reading: int) -> None:
    log = _log(_record(NOW, reading), _record(NOW + MINUTE, 95))
    assert pr.parse_blood_oxygen_25(log) == [(int((NOW + MINUTE).timestamp()), 95)]


@pytest.mark.parametrize("reading", [50, 100])
def test_the_ends_of_the_range_are_readings(reading: int) -> None:
    assert pr.parse_blood_oxygen_25(_log(_record(NOW, reading))) == [(int(NOW.timestamp()), reading)]


@pytest.mark.parametrize(
    "log",
    [
        b"",
        _log(_record(NOW, 95), version=1),
        _log(_record(NOW, 95), version=3),
        _log(_record(NOW, 95))[:-1],
        _log(_record(NOW, 95)) + b"\x00",
        _record(NOW, 95),  # no version byte
    ],
)
def test_a_log_of_another_version_or_length_is_not_read(log: bytes) -> None:
    assert pr.parse_blood_oxygen_25(log) == []


def test_a_log_with_only_its_version_byte_is_empty() -> None:
    assert pr.parse_blood_oxygen_25(b"\x02") == []


def test_a_log_that_is_not_read_says_why(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=pr.__name__):
        pr.parse_blood_oxygen_25(_log(_record(NOW, 95), version=3))
    assert "version 3" in caplog.text


# --- reading --------------------------------------------------------------------------------------


class Strap:
    """Canned readings in place of the strap; every read is recorded."""

    def __init__(self) -> None:
        # (minutes before NOW, reading), as the strap would list them: oldest first
        self.readings: list[tuple[float, int]] = [(40, 93), (25, 95), (10, 96)]
        self.reads: list[tuple[int, dt.datetime]] = []
        self.error: str | None = None  # the transfer went wrong
        self.arrived: int | None = None  # bytes that arrived in order before the strap stopped
        self.answers_for: dt.datetime | None = None  # the time a late reply to another read names
        self.version = 2

    async def fetch(self, _client, _codec, dtype, since, **_kw):
        self.reads.append((dtype, since))
        records = [(NOW - m * MINUTE, v) for m, v in self.readings if NOW - m * MINUTE >= since]
        raw = _log(*(_record(at, v) for at, v in records), version=self.version) if records else b""
        failed = self.error is not None or self.arrived is not None
        first = self.answers_for or (records[0][0] if records else since)
        return {
            "declared_units": len(raw),
            "raw": b"" if failed else raw,
            # Nothing is kept of a transfer the checksum rejects; one that stops early leaves its start
            "partial": b"" if self.arrived is None else raw[: self.arrived],
            "start_header": _header(len(raw), first, since.tzinfo) if raw else b"\x10\x01\x01" + bytes(13),
            "done_header": None,
            "packets": [],
            "error": self.error or ("the strap ended the transfer early" if failed else None),
        }


@pytest.fixture
def strap() -> Strap:
    return Strap()


@pytest.fixture
def coord(strap: Strap) -> co.HelioBleCoordinator:
    c = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    c.state = HelioStrapState(address="AA:BB:CC:00:11:22")
    c._blood_oxygen = None
    c._skin_temperature = None
    c._4b_unsettled = False
    c._active_client = None
    c.async_update_listeners = MagicMock()
    c._fetch_4b_transaction = strap.fetch
    c.enabled = True
    c._blood_oxygen_enabled = lambda: c.enabled
    return c


def _poll(coord: co.HelioBleCoordinator, minutes: float = 0) -> int | None:
    """One poll, `minutes` after NOW."""
    asyncio.run(coord._poll_blood_oxygen(MagicMock(), MagicMock(), NOW + minutes * MINUTE))
    return coord.state.blood_oxygen_pct


def test_the_newest_reading_is_shown(coord, strap) -> None:
    assert _poll(coord) == 96
    assert strap.reads == [(LOG, NOW - dt.timedelta(hours=1))]


def test_the_newest_reading_is_the_latest_one_wherever_it_is_listed(coord, strap) -> None:
    strap.readings = [(10, 96), (40, 93), (25, 95)]
    assert _poll(coord) == 96


def test_a_disabled_sensor_reads_nothing(coord, strap) -> None:
    coord.enabled = False
    assert _poll(coord) is None
    assert strap.reads == []


def test_a_sensor_that_is_switched_off_stops_showing_its_reading(coord, strap) -> None:
    assert _poll(coord) == 96
    coord.enabled = False
    assert _poll(coord, 1) is None and len(strap.reads) == 1
    coord.enabled = True
    strap.error = "sequence mismatch"
    assert _poll(coord, 2) is None  # and the old reading does not come back


def test_an_empty_log_shows_nothing_and_is_not_a_failure(coord, strap, caplog) -> None:
    strap.readings = []
    with caplog.at_level(logging.DEBUG, logger=co.__name__):
        assert _poll(coord) is None
    assert "failed" not in caplog.text and coord._4b_unsettled is False


def test_a_reading_goes_stale_after_an_hour(coord, strap) -> None:
    assert _poll(coord, 0) == 96  # taken 10 minutes before NOW
    assert _poll(coord, 49) == 96
    assert _poll(coord, 51) is None


def test_a_failed_read_keeps_the_reading_only_while_it_is_recent(coord, strap, caplog) -> None:
    assert _poll(coord) == 96
    strap.error = "sequence mismatch"
    with caplog.at_level(logging.DEBUG, logger=co.__name__):
        assert _poll(coord, 30) == 96
    assert "Blood oxygen log read failed" in caplog.text
    assert _poll(coord, 51) is None
    strap.error = None
    strap.readings.append((-55, 98))  # a new reading 55 minutes after NOW
    assert _poll(coord, 56) == 98


def test_a_transfer_that_ended_without_its_checksum_is_used_when_every_byte_arrived(coord, strap) -> None:
    strap.arrived = 1 + 3 * 65
    assert _poll(coord) == 96


@pytest.mark.parametrize("arrived", [0, 1, 66, 3 * 65])
def test_a_transfer_that_stopped_part_way_is_not_used(coord, strap, arrived) -> None:
    strap.arrived = arrived
    assert _poll(coord) is None


def test_a_log_of_another_version_shows_nothing(coord, strap) -> None:
    strap.version = 3
    assert _poll(coord) is None


@pytest.mark.parametrize("hours", [-3, 2])
def test_a_reply_to_another_read_is_not_shown(coord, strap, hours) -> None:
    strap.answers_for = NOW + dt.timedelta(hours=hours)
    assert _poll(coord) is None
    assert coord._4b_unsettled is True  # the next read waits for the strap to fall quiet first


def test_a_reading_stamped_outside_the_hour_that_was_asked_for_is_not_shown(coord, strap) -> None:
    strap.readings = [(40, 93)]
    original = strap.fetch

    async def fetch(*args, **kwargs):
        result = await original(*args, **kwargs)
        # The same log, with a second record that claims a time three hours ahead
        result["raw"] = result["raw"] + _record(NOW + dt.timedelta(hours=3), 99)
        result["declared_units"] = len(result["raw"])
        return result

    coord._fetch_4b_transaction = fetch
    assert _poll(coord) == 93


def test_a_strap_that_goes_out_of_reach_shows_no_blood_oxygen(coord, strap) -> None:
    assert _poll(coord) == 96
    coord._async_on_unavailable(MagicMock())
    assert coord.state.blood_oxygen_pct is None
    strap.error = "sequence mismatch"
    assert _poll(coord, 1) is None  # and the old reading does not come back


# --- which straps are asked -----------------------------------------------------------------------


def _registry(monkeypatch: pytest.MonkeyPatch, entries: dict[str, object]) -> co.HelioBleCoordinator:
    """A coordinator whose entity registry holds `entries` (unique id -> registry entry)."""
    c = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    c.hass = MagicMock()
    c.address = "AA:BB:CC:00:11:22"
    registry = MagicMock()
    registry.async_get_entity_id.side_effect = lambda platform, domain, unique_id: (
        f"{platform}.{domain}.{unique_id}" if unique_id in entries else None
    )
    registry.async_get.side_effect = lambda entity_id: entries.get(entity_id.split(".", 2)[2])
    monkeypatch.setattr(co.er, "async_get", lambda hass: registry)
    return c


def test_the_log_is_read_only_while_the_sensor_is_enabled(monkeypatch) -> None:
    unique_id = "AA:BB:CC:00:11:22_blood_oxygen"
    assert _registry(monkeypatch, {})._blood_oxygen_enabled() is False  # not created yet
    assert _registry(monkeypatch, {unique_id: MagicMock(disabled_by=None)})._blood_oxygen_enabled() is True
    assert _registry(monkeypatch, {unique_id: MagicMock(disabled_by="integration")})._blood_oxygen_enabled() is False
    assert _registry(monkeypatch, {unique_id: MagicMock(disabled_by="user")})._blood_oxygen_enabled() is False
    # Another strap's sensor does not count
    other = {"AA:BB:CC:00:11:33_blood_oxygen": MagicMock(disabled_by=None)}
    assert _registry(monkeypatch, other)._blood_oxygen_enabled() is False


def test_the_sensor_asks_the_registry_under_its_own_unique_id(monkeypatch) -> None:
    c = _registry(monkeypatch, {})
    c._blood_oxygen_enabled()
    registry = co.er.async_get(c.hass)
    registry.async_get_entity_id.assert_called_once_with("sensor", co.DOMAIN, "AA:BB:CC:00:11:22_blood_oxygen")
    description = next(d for d in sensor_module.SENSORS if d.key == "blood_oxygen")
    entity = sensor_module.HelioBleSensor(MagicMock(address=c.address), description)
    assert entity.unique_id == "AA:BB:CC:00:11:22_blood_oxygen"


# --- the sensor -----------------------------------------------------------------------------------


def test_the_sensor_is_off_until_someone_turns_it_on() -> None:
    description = next(d for d in sensor_module.SENSORS if d.key == "blood_oxygen")
    assert description.entity_registry_enabled_default is False
    assert description.requires_auth is True
    assert description.native_unit_of_measurement == "%"
    state = HelioStrapState(address="AA:BB:CC:00:11:22")
    assert description.value_fn(state) is None
    state.blood_oxygen_pct = 96
    assert description.value_fn(state) == 96


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json"])
def test_the_sensor_has_a_name(path: str) -> None:
    names = json.loads((COMPONENT / path).read_text())["entity"]["sensor"]
    assert names["blood_oxygen"]["name"] == "Blood Oxygen"
