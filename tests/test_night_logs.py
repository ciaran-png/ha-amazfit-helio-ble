"""The nightly sleep record and the logs that go with it: decoding, and when they are read.

The records are built here from made-up values in the layout docs/01 describes, and a simulated
strap answers each read the way the strap does: with the records from the requested time on.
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

from bleak.exc import BleakError  # noqa: E402

from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble import protocol as pr  # noqa: E402
from custom_components.amazfit_helio_ble import sensor as sensor_module  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402

COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
EASTERN = dt.timezone(dt.timedelta(hours=-5))
MINUTE = dt.timedelta(minutes=1)
# The record is filed under this day; its minutes count from midnight a day earlier.
MIDNIGHT = dt.datetime(2026, 3, 10, tzinfo=EASTERN)
NOW = MIDNIGHT + dt.timedelta(hours=9)
START, END = 1380, 1860  # 23:00 to 07:00
# (first minute, last minute, code): 60 light, 90 deep, 30 awake, 120 REM, 180 light
STAGES = [(1380, 1439, 4), (1440, 1529, 5), (1530, 1559, 7), (1560, 1679, 8), (1680, 1859, 4)]
NIGHT_START = MIDNIGHT - dt.timedelta(hours=1)
NIGHT_END = MIDNIGHT + dt.timedelta(hours=7)

SKIN, BREATHING, SLEEP, HRV = (
    pr.FETCH_SKIN_TEMPERATURE,
    pr.FETCH_BREATHING_RATE,
    pr.FETCH_SLEEP_SESSION,
    pr.FETCH_SLEEP_HRV,
)
ALL_LOGS = [SLEEP, SKIN, BREATHING, HRV]


def _record(
    stages=STAGES, start=START, end=END, score=81, totals=(120, 240, 90, 30), midnight=MIDNIGHT, saved=None
) -> bytes:
    rec = bytearray(594)
    saved = midnight + dt.timedelta(minutes=end - 1440) if saved is None else saved
    struct.pack_into("<IIBBHH", rec, 0, int(saved.timestamp()), int(midnight.timestamp()), 1, 1, start, end)
    rec[22], rec[84] = score, len(stages)
    for i, (first, last, code) in enumerate(stages):
        struct.pack_into("<HHB", rec, 86 + 5 * i, first, last, code)
    struct.pack_into("<4H", rec, 586, *totals)
    return bytes(rec)


NO_MAIN_SLEEP = _record(stages=[], start=0, end=0xFFFF, score=0, totals=(0, 0, 0, 0))


# --- decoding -------------------------------------------------------------------------------------


def test_a_night_is_decoded() -> None:
    (night,) = pr.parse_sleep_sessions_48(_record())
    assert (night.start, night.end) == (NIGHT_START, NIGHT_END)
    assert (night.score, night.asleep_min) == (81, 450)
    assert (night.light_min, night.deep_min, night.rem_min, night.awake_min) == (240, 90, 120, 30)
    assert [s.stage for s in night.stages] == ["light", "deep", "awake", "rem", "light"]
    assert night.stages[0].start == night.start and night.stages[-1].end == night.end
    assert all(a.end == b.start for a, b in zip(night.stages, night.stages[1:]))
    minutes = {name: 0.0 for name in ("light", "deep", "rem", "awake")}
    for stage in night.stages:
        minutes[stage.stage] += (stage.end - stage.start).total_seconds() / 60
    assert minutes == {"light": 240, "deep": 90, "rem": 120, "awake": 30}


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(NO_MAIN_SLEEP, id="no main sleep"),
        pytest.param(bytes(594), id="all zero"),
        pytest.param(b"\xff" * 594, id="all ff"),
        pytest.param(_record(start=1900), id="ends before it starts"),
        pytest.param(_record(start=100, end=1600), id="longer than a day"),
        pytest.param(_record(stages=[(1440, 1529, 5), (1380, 1439, 4)]), id="stages out of order"),
        pytest.param(_record(stages=[(1380, 1379, 4)]), id="a stage that ends before it starts"),
        pytest.param(_record(stages=[]), id="no stages"),
        pytest.param(_record()[:593], id="cut short"),
    ],
)
def test_a_record_that_makes_no_sense_is_left_out(bad: bytes) -> None:
    assert pr.parse_sleep_sessions_48(bad) == []
    if len(bad) == 594:
        assert len(pr.parse_sleep_sessions_48(bad + _record())) == 1


def test_a_record_left_out_for_its_contents_says_why(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger=pr.__name__)
    pr.parse_sleep_sessions_48(NO_MAIN_SLEEP)
    assert caplog.text == ""  # an ordinary day without a main sleep is not worth a line
    pr.parse_sleep_sessions_48(_record(stages=[(1440, 1529, 5), (1380, 1439, 4)]))
    assert "left out" in caplog.text and "stage 2 of 2" in caplog.text


def test_a_night_whose_totals_or_stages_overrun_it_is_still_shown() -> None:
    # Whether the strap ever counts a minute outside the window is not known; such a night is not dropped
    (night,) = pr.parse_sleep_sessions_48(_record(totals=(121, 240, 90, 30)))
    assert night.rem_min == 121
    (night,) = pr.parse_sleep_sessions_48(_record(stages=[(1370, 1860, 4)]))
    assert night.stages[0].start == NIGHT_START - 10 * MINUTE and night.stages[0].end == NIGHT_END + MINUTE


def test_missing_score_and_unlisted_stage() -> None:
    (night,) = pr.parse_sleep_sessions_48(_record(score=0, stages=[(1380, 1859, 9)]))
    assert night.score is None
    assert night.stages[0].stage == "unknown"


def test_temperature_log_is_one_reading_a_minute() -> None:
    minute = struct.Struct("<hh4B")
    raw = b"".join(minute.pack(0x7FFF, v, 90, 90, 90, 90) for v in (3481, 0x7FFF, -5, 2125))
    assert pr.parse_skin_temperature_2e(raw + b"\x01") == [34.81, None, None, 21.25]


def test_timed_logs_have_their_own_record_sizes() -> None:
    breathing = b"".join(struct.pack("<IbBBB", 1000 + 60 * i, -20, v, 0, 1) for i, v in enumerate((17, 0, 15, 12)))
    assert pr.parse_breathing_rate_38(breathing) == [(1000, 17), (1120, 15), (1180, 12)]
    hrv = b"".join(struct.pack("<IbB", 1000 + 300 * i, -20, v) for i, v in enumerate((42, 255, 61, 38)))
    assert pr.parse_sleep_hrv_49(hrv) == [(1000, 42), (1600, 61), (1900, 38)]
    assert pr.parse_sleep_hrv_49(hrv + b"\x01\x02\x03") == [(1000, 42), (1600, 61), (1900, 38)]


# --- a simulated strap ----------------------------------------------------------------------------


def _header(count: int, first: dt.datetime, tz: dt.tzinfo) -> bytes:
    local = first.astimezone(tz)
    quarters = int(local.utcoffset().total_seconds() // 900)
    return b"\x10\x01\x01" + struct.pack(
        "<IHBBBBBb", count, local.year, local.month, local.day, local.hour, local.minute, local.second, quarters
    ) + b"\x00"


class Strap:
    """Canned logs in place of the strap; every read is recorded.

    The readings differ from minute to minute and from record to record, so that a figure taken
    from the wrong minutes, or averaged the wrong way, comes out different:
    skin temperature in the night repeats 34.0, 34.0, 34.0, 34.5, 36.0 (median 34.0, mean 34.5),
    with one unmeasured minute, and is 25.0 outside it; breathing rate repeats 14, 15, 16 every
    five minutes of the night (mean 15.0) and is 40 afterwards; HRV repeats 40, 45, 50, 55, 60
    (mean 50) and is 200 afterwards.
    """

    def __init__(self) -> None:
        self.sleep = _record()
        self.log_end = NOW  # the logs run up to this minute
        self.temperature_gaps: set[dt.datetime] = set()  # minutes missing from the temperature log
        self.without: set[int] = set()  # logs with nothing in them
        self.broken: set[int] = set()  # logs whose transfer arrives damaged
        self.cut_short: dict[int, int] = {}  # log -> bytes that arrive before the strap stops
        self.raises: set[int] = set()  # logs during which the link drops
        self.answers_for: dict[int, dt.datetime] = {}  # log -> the time a late reply to another read names
        self.reads: list[int] = []

    def _temperature(self, at: dt.datetime) -> int:
        if not NIGHT_START <= at < NIGHT_END:
            return 2500
        i = int((at - NIGHT_START).total_seconds() // 60)
        return 0x7FFF if i == 7 else (3400, 3400, 3400, 3450, 3600)[i % 5]

    def _records(self, dtype: int, since: dt.datetime) -> tuple[bytes, dt.datetime]:
        if dtype == SLEEP:
            return self.sleep, since + dt.timedelta(hours=8)
        if dtype == SKIN:
            at = since.replace(second=0, microsecond=0)
            while at in self.temperature_gaps:
                at += MINUTE
            first, out = at, b""
            while at < self.log_end and at not in self.temperature_gaps:
                out += struct.pack("<hh4B", 0x7FFF, self._temperature(at), 90, 90, 90, 90)
                at += MINUTE
            return out, first
        out, first = b"", None
        at = NIGHT_START
        k = 0
        while at < min(self.log_end, NIGHT_END + dt.timedelta(hours=1, minutes=5)):
            inside = at < NIGHT_END
            if at >= since:
                first = first or at
                if dtype == BREATHING:
                    out += struct.pack("<IbBBB", int(at.timestamp()), -20, 14 + k % 3 if inside else 40, 0, 1)
                else:
                    out += struct.pack("<IbB", int(at.timestamp()), -20, 40 + 5 * (k % 5) if inside else 200)
            at += 5 * MINUTE
            k += 1
        return out, first or since

    async def fetch(self, _client, _codec, dtype, since, **_kw):
        self.reads.append(dtype)
        if dtype in self.raises:
            raise BleakError("Not connected")
        raw, first = (b"", since) if dtype in self.without else self._records(dtype, since)
        failed = dtype in self.broken or dtype in self.cut_short
        return {
            "declared_units": len(raw),
            "raw": b"" if failed else raw,
            "partial": raw[: self.cut_short.get(dtype, 0)],
            # An empty log is announced with no start time, as the strap does
            "start_header": _header(len(raw), self.answers_for.get(dtype, first), since.tzinfo)
            if raw
            else b"\x10\x01\x01" + bytes(13),
            "done_header": None,
            "packets": [],
            "error": "sequence mismatch" if failed else None,
        }


@pytest.fixture
def strap() -> Strap:
    return Strap()


@pytest.fixture
def coord(strap: Strap, monkeypatch: pytest.MonkeyPatch) -> co.HelioBleCoordinator:
    c = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    c.state = HelioStrapState(address="AA:BB:CC:00:11:22")
    c._last_night_check, c._night_attempts = float("-inf"), 0
    c._night, c._night_values, c._night_logs_due = None, {}, set()
    c._skin_temperature = None
    c._4b_unsettled = False
    c._active_client = None
    c.async_update_listeners = MagicMock()
    c._fetch_4b_transaction = strap.fetch
    c.clock = 10_000.0
    monkeypatch.setattr(co.time, "time", lambda: c.clock)
    # A computer that sleeps: this clock stands still meanwhile
    monkeypatch.setattr(co.time, "monotonic", lambda: 10_000.0)
    return c


def _poll(coord: co.HelioBleCoordinator, after: float = 0.0, *, now: dt.datetime = NOW) -> None:
    """One poll, `after` seconds after the one before it."""
    coord.clock += after
    asyncio.run(coord._poll_last_night(MagicMock(), MagicMock(), now))


def _figures(coord: co.HelioBleCoordinator) -> tuple:
    s = coord.state
    return s.night_skin_temperature_c, s.night_breathing_rate, s.night_hrv_ms


# --- reading a night ------------------------------------------------------------------------------


def test_a_night_is_read_once_and_its_figures_come_from_the_night_only(coord, strap) -> None:
    _poll(coord)
    assert coord.state.last_night.score == 81
    # The median of the night's minutes, not their mean, and none of the minutes after it
    assert _figures(coord) == (34.0, 15.0, 50)
    assert strap.reads == ALL_LOGS
    _poll(coord, 180)
    assert strap.reads == ALL_LOGS  # nothing within the half hour
    _poll(coord, 1800)
    assert strap.reads == [*ALL_LOGS, SLEEP]  # unchanged night: only the record itself


def test_the_next_look_is_due_by_wall_time(coord) -> None:
    assert coord._night_check_due()
    _poll(coord)
    assert not coord._night_check_due()
    coord.clock += 1799
    assert not coord._night_check_due()
    coord.clock += 1
    assert coord._night_check_due()
    coord.clock = 5_000.0  # the clock was set back
    assert coord._night_check_due()


def test_only_the_damaged_log_is_read_again(coord, strap) -> None:
    strap.broken = {SKIN}
    _poll(coord)
    assert _figures(coord) == (None, 15.0, 50)
    strap.broken, strap.reads = set(), []
    _poll(coord, 180)
    assert strap.reads == [SLEEP, SKIN]
    assert _figures(coord) == (34.0, 15.0, 50)


def test_a_temperature_log_cut_short_after_the_night_is_enough(coord, strap) -> None:
    # The night is 480 minutes; the log runs on for two more hours and the transfer stops in that tail
    strap.cut_short = {SKIN: 8 * 480}
    _poll(coord)
    assert coord.state.night_skin_temperature_c == 34.0
    assert strap.reads == ALL_LOGS
    _poll(coord, 180)
    assert strap.reads == ALL_LOGS


def test_a_temperature_log_cut_short_inside_the_night_is_read_again(coord, strap) -> None:
    strap.cut_short = {SKIN: 8 * 479}
    _poll(coord)
    assert coord.state.night_skin_temperature_c is None
    strap.cut_short = {}
    _poll(coord, 180)
    assert coord.state.night_skin_temperature_c == 34.0


@pytest.mark.parametrize("dtype", [BREATHING, HRV])
def test_a_log_of_timed_records_is_used_only_when_every_byte_arrived(coord, strap, dtype) -> None:
    whole = len(strap._records(dtype, NIGHT_START)[0])
    strap.cut_short = {dtype: whole - 1}
    _poll(coord)
    assert coord.state.last_night is not None
    assert _figures(coord)[ALL_LOGS.index(dtype) - 1] is None and dtype in coord._night_logs_due
    # All of it, in order, but closed without the strap's checksum: as on a weak link
    strap.cut_short = {dtype: whole}
    _poll(coord, 180)
    assert _figures(coord) == (34.0, 15.0, 50)


def test_a_sleep_record_is_used_only_when_every_byte_arrived(coord, strap) -> None:
    strap.cut_short = {SLEEP: 593}
    _poll(coord)
    assert coord.state.last_night is None and strap.reads == [SLEEP]
    strap.cut_short = {SLEEP: 594}
    _poll(coord, 180)
    assert coord.state.last_night.score == 81


def test_a_transfer_with_a_wrong_checksum_is_never_used(coord, strap) -> None:
    strap.broken = {SLEEP}  # nothing is kept of a transfer the checksum rejects
    _poll(coord)
    assert coord.state.last_night is None


def test_a_gap_in_the_temperature_log_is_read_past(coord, strap) -> None:
    # A reply is one unbroken run: the log has to be asked for again from the far side of the gap
    strap.temperature_gaps = {NIGHT_START + 100 * MINUTE, NIGHT_START + 101 * MINUTE}
    _poll(coord)
    assert strap.reads == [SLEEP, SKIN, SKIN, BREATHING, HRV]
    assert coord.state.night_skin_temperature_c == 34.0
    assert len(coord._night_logs_due) == 0


def test_a_temperature_log_that_starts_after_the_night_gives_no_figure(coord, strap) -> None:
    strap.temperature_gaps = {NIGHT_START + i * MINUTE for i in range(-5, 500)}
    _poll(coord)
    assert _figures(coord) == (None, 15.0, 50)


def test_a_log_that_keeps_failing_is_given_a_rest(coord, strap) -> None:
    strap.broken = {SKIN}
    for _ in range(3):
        _poll(coord, 180)
    assert strap.reads.count(SKIN) == 3
    _poll(coord, 180)
    assert strap.reads.count(SKIN) == 3
    _poll(coord, 1800)
    assert strap.reads.count(SKIN) == 4


def test_a_link_that_drops_during_the_read_is_given_the_same_rest(coord, strap) -> None:
    strap.raises = {BREATHING}
    for _ in range(3):
        coord.clock += 180
        with pytest.raises(BleakError):
            asyncio.run(coord._poll_last_night(MagicMock(), MagicMock(), NOW))
    # What was read before the drop is on show
    assert coord.state.last_night.score == 81 and _figures(coord) == (34.0, None, None)
    reads = len(strap.reads)
    _poll(coord, 180)
    assert len(strap.reads) == reads
    strap.raises = set()
    _poll(coord, 1800)
    assert _figures(coord) == (34.0, 15.0, 50)


def test_a_revised_night_is_read_again(coord, strap) -> None:
    _poll(coord)
    strap.reads, strap.sleep = [], _record(score=85)
    _poll(coord, 1801)
    assert strap.reads == ALL_LOGS and coord.state.last_night.score == 85
    assert _figures(coord) == (34.0, 15.0, 50)


def test_a_day_without_a_main_sleep_keeps_the_night_before(coord, strap) -> None:
    _poll(coord)
    strap.sleep += NO_MAIN_SLEEP
    _poll(coord, 1801)
    assert coord.state.last_night.score == 81 and _figures(coord) == (34.0, 15.0, 50)


def test_a_new_night_never_shows_the_figures_of_the_one_before(coord, strap) -> None:
    _poll(coord)
    strap.sleep = _record(start=1390, stages=[(1390, 1859, 4)], totals=(0, 470, 0, 0))
    strap.broken = {SKIN, BREATHING, HRV}
    _poll(coord, 1801)
    assert coord.state.last_night.light_min == 470
    assert _figures(coord) == (None, None, None)


def test_the_newest_night_is_the_one_that_ended_last_wherever_it_is_listed(coord, strap) -> None:
    earlier = _record(midnight=MIDNIGHT - dt.timedelta(days=1), score=55)
    strap.sleep = _record(score=81) + earlier
    _poll(coord)
    assert coord.state.last_night.score == 81


@pytest.mark.parametrize(
    "midnight",
    [
        pytest.param(MIDNIGHT + dt.timedelta(days=40), id="in the future"),
        pytest.param(MIDNIGHT - dt.timedelta(days=30), id="a month old"),
        pytest.param(dt.datetime(1970, 1, 3, tzinfo=dt.timezone.utc), id="1970"),
    ],
)
def test_a_night_from_an_impossible_date_is_ignored(coord, strap, midnight) -> None:
    strap.sleep = _record(midnight=midnight, score=99)
    _poll(coord)
    assert coord.state.last_night is None and strap.reads == [SLEEP]
    strap.sleep += _record()
    _poll(coord, 1801)
    assert coord.state.last_night.score == 81


def test_a_log_still_empty_soon_after_waking_is_asked_for_again(coord, strap) -> None:
    woke = NIGHT_END + dt.timedelta(minutes=20)
    strap.log_end, strap.without = woke, {HRV}
    _poll(coord, now=woke)
    assert _figures(coord) == (34.0, 15.0, None)
    strap.without, strap.reads = set(), []
    strap.log_end = woke + 3 * MINUTE
    _poll(coord, 180, now=woke + 3 * MINUTE)
    assert strap.reads == [SLEEP, HRV]
    assert _figures(coord) == (34.0, 15.0, 50)


def test_a_log_that_is_empty_long_after_waking_is_not_asked_for_again(coord, strap) -> None:
    strap.without = {HRV}
    _poll(coord)  # two hours after waking
    assert _figures(coord) == (34.0, 15.0, None)
    _poll(coord, 1801)
    assert strap.reads == [*ALL_LOGS, SLEEP]


def test_a_revised_night_whose_log_is_now_empty_loses_that_figure(coord, strap) -> None:
    _poll(coord)
    strap.sleep, strap.without = _record(score=85), {HRV}
    _poll(coord, 1801)
    assert _figures(coord) == (34.0, 15.0, None)


@pytest.mark.parametrize("dtype", [SLEEP, SKIN, BREATHING, HRV])
def test_a_reply_to_another_read_is_not_taken_for_this_one(coord, strap, dtype) -> None:
    # The late answer to an earlier request names records from before the time this one asked for
    strap.answers_for = {dtype: NIGHT_START - dt.timedelta(days=4)}
    _poll(coord)
    assert coord._4b_unsettled is True
    if dtype == SLEEP:
        assert coord.state.last_night is None
    else:
        assert _figures(coord)[ALL_LOGS.index(dtype) - 1] is None and dtype in coord._night_logs_due


def test_a_temperature_reply_with_more_minutes_than_have_passed_is_not_used(coord, strap) -> None:
    strap.log_end = NOW + dt.timedelta(hours=3)
    _poll(coord)
    assert coord.state.night_skin_temperature_c is None and coord._4b_unsettled is True


# --- the current skin temperature -----------------------------------------------------------------


def _skin(coord: co.HelioBleCoordinator, strap: Strap, minutes: int, *, logging_on: bool = True) -> float | None:
    now = NOW + dt.timedelta(minutes=minutes)
    if logging_on:
        strap.log_end = now
    asyncio.run(coord._poll_skin_temperature(MagicMock(), MagicMock(), now))
    return coord.state.skin_temperature_c


@pytest.mark.parametrize(("worn", "expected"), [(True, 25.0), (False, None), (None, None)])
def test_skin_temperature_only_while_worn(coord, strap, worn, expected) -> None:
    coord.state.worn_on_wrist, coord.state.skin_temperature_c = worn, 33.0
    assert _skin(coord, strap, 0) == expected
    assert strap.reads == ([SKIN] if worn else [])


def test_the_newest_minute_is_the_one_shown(coord, strap, monkeypatch) -> None:
    coord.state.worn_on_wrist = True
    monkeypatch.setattr(strap, "_temperature", lambda at: 3000 + at.minute)
    assert _skin(coord, strap, 0) == 30.59  # 08:59, the last whole minute before 09:00


def test_an_unmeasured_newest_minute_falls_back_to_the_one_before(coord, strap, monkeypatch) -> None:
    coord.state.worn_on_wrist = True
    monkeypatch.setattr(strap, "_temperature", lambda at: 0x7FFF if at.minute == 59 else 3000 + at.minute)
    assert _skin(coord, strap, 0) == 30.58


def test_a_reading_from_a_log_that_stopped_goes_stale(coord, strap) -> None:
    coord.state.worn_on_wrist = True
    strap.log_end = NOW - 8 * MINUTE
    assert _skin(coord, strap, 0, logging_on=False) == 25.0  # nine minutes old
    assert _skin(coord, strap, 3, logging_on=False) is None


def test_a_failed_read_keeps_the_reading_only_while_it_is_recent(coord, strap) -> None:
    coord.state.worn_on_wrist = True
    assert _skin(coord, strap, 0) == 25.0
    strap.broken = {SKIN}
    assert [_skin(coord, strap, m) for m in (3, 6, 9, 12)] == [25.0, 25.0, 25.0, None]
    strap.broken = set()
    assert _skin(coord, strap, 15) == 25.0
    coord.state.worn_on_wrist = False
    assert _skin(coord, strap, 18) is None
    strap.broken, coord.state.worn_on_wrist = {SKIN}, True
    assert _skin(coord, strap, 19) is None  # nothing is kept from before it came off


def test_a_reading_stamped_far_ahead_of_the_clock_goes_stale_too(coord, strap) -> None:
    coord.state.worn_on_wrist = True
    coord._skin_temperature = (NOW + dt.timedelta(minutes=30), 31.0)
    strap.broken = {SKIN}
    assert _skin(coord, strap, 0) is None


@pytest.mark.parametrize(
    "answers_for",
    [
        pytest.param(NOW - dt.timedelta(minutes=15), id="a reply that starts before the request"),
        pytest.param(NOW + dt.timedelta(minutes=30), id="a reply from the future"),
    ],
)
def test_a_skin_temperature_reply_to_another_read_is_not_shown(coord, strap, answers_for) -> None:
    coord.state.worn_on_wrist = True
    strap.answers_for = {SKIN: answers_for}
    assert _skin(coord, strap, 0) is None
    assert coord._4b_unsettled is True


def test_a_skin_temperature_reply_of_the_wrong_length_is_not_shown(coord, strap) -> None:
    coord.state.worn_on_wrist = True
    strap.log_end = NOW + dt.timedelta(hours=1)  # seventy minutes in answer to a ten-minute request
    assert _skin(coord, strap, 0, logging_on=False) is None


def test_a_strap_that_goes_out_of_reach_shows_no_skin_temperature(coord, strap) -> None:
    coord.state.worn_on_wrist = True
    assert _skin(coord, strap, 0) == 25.0
    coord._async_on_unavailable(MagicMock())
    assert coord.state.skin_temperature_c is None and coord.state.in_range is False
    strap.broken = {SKIN}
    assert _skin(coord, strap, 1) is None  # and the old reading does not come back


# --- the sensors ----------------------------------------------------------------------------------

NEW_SENSORS = {
    "skin_temperature": 31.5,
    "sleep_score": 81,
    "sleep_duration": 450,
    "sleep_light": 240,
    "sleep_deep": 90,
    "sleep_rem": 120,
    "sleep_awake": 30,
    "sleep_start": NIGHT_START,
    "sleep_end": NIGHT_END,
    "night_skin_temperature": 34.0,
    "night_breathing_rate": 15.0,
    "night_hrv": 50,
}


def test_every_sensor_shows_its_own_figure(coord) -> None:
    sensors = {d.key: d for d in sensor_module.SENSORS if d.key in NEW_SENSORS}
    assert set(sensors) == set(NEW_SENSORS) and all(d.requires_auth for d in sensors.values())
    assert all(d.value_fn(coord.state) is None for d in sensors.values())
    assert sensor_module._stage_attributes(coord.state) is None
    _poll(coord)
    coord.state.skin_temperature_c = 31.5
    assert {key: d.value_fn(coord.state) for key, d in sensors.items()} == NEW_SENSORS
    assert sensors["sleep_start"].value_fn(coord.state).tzinfo is not None
    stages = sensor_module._stage_attributes(coord.state)["stages"]
    assert [s["stage"] for s in stages] == ["light", "deep", "awake", "rem", "light"]
    assert stages[0]["start"] == NIGHT_START.astimezone(dt.timezone.utc).isoformat()
    assert sensors["sleep_duration"].attrs_fn is sensor_module._stage_attributes
    assert all(d.attrs_fn is None for key, d in sensors.items() if key != "sleep_duration")


def test_the_stage_list_is_kept_out_of_the_recorder() -> None:
    assert "stages" in sensor_module.HelioBleSensor._unrecorded_attributes


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json"])
def test_every_new_sensor_has_a_name(path: str) -> None:
    names = json.loads((COMPONENT / path).read_text())["entity"]["sensor"]
    for description in sensor_module.SENSORS:
        if description.key in NEW_SENSORS:
            assert names[description.translation_key or description.key]["name"]
