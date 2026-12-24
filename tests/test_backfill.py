"""What the strap logged while Home Assistant had no values of its own, in the history afterwards.

The strap writes a record a minute to its own memory wherever it is. These tests watch what the
integration makes of the minutes Home Assistant missed: which values it writes into the history
and at what times, that none of them goes through the state machine, what the statistics of an
hour that is over are taken from, and how far back a poll reads the logs.

The first part looks at the values alone, the second sets up a recorder and reads back what it
kept, and the third runs the reads of a poll against canned replies. Every address here is invented.
"""
from __future__ import annotations

import asyncio
import datetime as dt
from functools import partial
import struct
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")
pytest.importorskip("pytest_homeassistant")

from homeassistant.components.recorder import Recorder, get_instance, history  # noqa: E402
from homeassistant.components.recorder.statistics import statistics_during_period  # noqa: E402
from homeassistant.const import EVENT_STATE_CHANGED, UnitOfTemperature  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant.common import (  # noqa: E402
    MockConfigEntry,
    MockEntityPlatform,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.components.recorder.common import async_wait_recording_done  # noqa: E402

import custom_components.amazfit_helio_ble as integration  # noqa: E402
from custom_components.amazfit_helio_ble import backfill, coordinator as co  # noqa: E402
from custom_components.amazfit_helio_ble.backfill import (  # noqa: E402
    HOUR,
    MAX_FILL_S,
    MINUTES,
    SKIN_TEMPERATURE,
    STATISTICS_DELAY_S,
    STORE_DELAY_S,
    STRESS,
    LogFill,
    store_key,
)
from custom_components.amazfit_helio_ble.binary_sensor import (  # noqa: E402
    BINARY_SENSORS,
    HelioBleBinarySensor,
)
from custom_components.amazfit_helio_ble.const import DOMAIN  # noqa: E402
from custom_components.amazfit_helio_ble.models import HelioStrapState  # noqa: E402
from custom_components.amazfit_helio_ble.protocol import (  # noqa: E402
    FETCH_SKIN_TEMPERATURE,
    HelioMinuteSample,
    parse_minute_records_01,
)
from custom_components.amazfit_helio_ble.sensor import SENSORS, HelioBleSensor  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"

# Per-minute records as the strap sends them: category, intensity, steps, average heart rate, 4 more bytes.
WORN_64_BPM = "5000004005070000"
WORN_71_BPM = "5000004705070000"
ASLEEP_52_BPM = "7800003405070000"
NOT_WORN = "530000ff05000000"


def minute(heart_rate: int | None = 64, *, state: str = "resting_awake", worn: bool = True, intensity: int = 0) -> HelioMinuteSample:
    """Return one minute of the strap's log."""
    return HelioMinuteSample(
        category=0x50,
        activity_state=state,
        worn_on_wrist=worn,
        movement_intensity=intensity,
        steps_in_minute=0,
        heart_rate_bpm=heart_rate,
    )


def an_hour_ago(hours: int = 3) -> float:
    """Return a time in the past that starts an hour."""
    then = int(time.time()) - hours * HOUR
    return float(then - then % HOUR)


def filling(since: float) -> LogFill:
    """Return what fills the history, without a Home Assistant behind it, the history ending at ``since``."""
    fill = LogFill(None, None)  # type: ignore[arg-type]
    fill._looked_up = True
    for log in (MINUTES, SKIN_TEMPERATURE, STRESS):
        fill._until[log] = since
    return fill


def waiting(fill: LogFill, key: str) -> list[tuple[Any, float]]:
    """Return the values of one entity that wait to be written, with their times."""
    return [(value, at) for name, value, at in fill._waiting if name == key]


# --- The values -------------------------------------------------------------------------------------


def test_each_minute_is_written_when_it_says_something_new() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    rates = [64, 64, 71, 71, 71, None, 66]
    fill.add_minutes([(first, [minute(rate, worn=rate is not None) for rate in rates])], time.time())

    assert waiting(fill, "heart_rate") == [
        (64, first),
        (71, first + 120),
        # Off the wrist: no heart rate
        (None, first + 300),
        (66, first + 360),
    ]
    assert waiting(fill, "worn_on_wrist") == [(True, first), (False, first + 300), (True, first + 360)]
    assert waiting(fill, "activity_state") == [("resting_awake", first)]
    assert waiting(fill, "asleep") == [(False, first)]


def test_the_wear_and_sleep_flag_fills_the_binary_sensors() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    records = parse_minute_records_01(bytes.fromhex(WORN_64_BPM * 2 + ASLEEP_52_BPM * 3 + NOT_WORN + WORN_71_BPM))
    fill.add_minutes([(first, records)], time.time())

    assert waiting(fill, "asleep") == [(False, first), (True, first + 120), (False, first + 300)]
    assert waiting(fill, "worn_on_wrist") == [(True, first), (False, first + 300), (True, first + 360)]
    assert [value for value, _at in waiting(fill, "activity_state")] == [
        "resting_awake",
        "sleeping",
        "unworn",
        "resting_awake",
    ]
    assert waiting(fill, "heart_rate") == [
        (64, first),
        (52, first + 120),
        (None, first + 300),
        (71, first + 360),
    ]


def test_a_minute_that_is_in_the_history_is_not_written_again() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    run = (first, [minute(60 + index) for index in range(10)])
    fill.add_minutes([run], time.time())
    before = list(fill._waiting)
    # The next poll reads the same minutes again, and two more
    fill.add_minutes([(first, [*run[1], minute(80), minute(81)])], time.time())

    assert list(fill._waiting)[: len(before)] == before
    assert waiting(fill, "heart_rate")[-2:] == [(80, first + 600), (81, first + 660)]
    assert fill.until(MINUTES, time.time()) == first + 660


def test_the_minute_that_is_still_running_waits_for_the_next_read() -> None:
    now = time.time()
    first = now - now % 60 - 120
    fill = filling(first - 60)
    fill.add_minutes([(first, [minute(60), minute(61), minute(62)])], now)

    # The third minute started less than a minute ago
    assert waiting(fill, "heart_rate") == [(60, first), (61, first + 60)]
    assert fill.until(MINUTES, now) == first + 60


def test_after_a_hole_in_the_log_a_value_is_written_though_it_did_not_change() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    # The log has no records for ten minutes: the strap was restarted
    fill.add_minutes([(first, [minute(64)] * 3), (first + 780, [minute(64)] * 3)], time.time())

    assert waiting(fill, "heart_rate") == [(64, first), (64, first + 780)]


def test_a_heart_rate_home_assistant_heard_live_is_not_written_from_the_log() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    # The 1 Hz stream was on from the third to the fifth minute
    for second in range(120, 300):
        fill.note_live(first + second)
    fill.add_minutes([(first, [minute(64, intensity=index) for index in range(8)])], time.time())

    # Before the live stretch, and again after it though the value is the same
    assert waiting(fill, "heart_rate") == [(64, first), (64, first + 300)]
    # What only the log has is not held back
    assert [at for _value, at in waiting(fill, "movement_intensity")] == [first + 60 * index for index in range(8)]


def test_minutes_from_before_what_the_log_keeps_are_left_out() -> None:
    now = time.time()
    long_ago = now - MAX_FILL_S - 2 * HOUR
    fill = filling(long_ago - HOUR)
    fill.add_minutes([(long_ago, [minute(64)] * 30)], now)

    assert not fill._waiting
    # Where the history is taken to end moves up to what can be filled
    assert fill.until(MINUTES, now) == pytest.approx(now - MAX_FILL_S)


def test_skin_temperature_and_stress_have_their_own_logs() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    fill.add_skin_temperature([(first, [33.5, 33.5, None, 33.75])], time.time())
    fill.add_stress([(first, [0, 41, 41, 255, 38])], time.time())

    assert waiting(fill, SKIN_TEMPERATURE) == [
        (33.5, first),
        # A minute off the wrist has no reading
        (None, first + 120),
        (33.75, first + 180),
    ]
    # A minute without a score keeps the one before it
    assert waiting(fill, STRESS) == [(41, first + 60), (38, first + 240)]


def test_an_hour_gets_its_figures_once_it_is_over_and_the_recorder_has_written() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    fill._sinks = dict.fromkeys(("heart_rate", "movement_intensity", SKIN_TEMPERATURE))  # type: ignore[assignment]
    fill.add_minutes([(first, [minute(60 + index // 15, intensity=index) for index in range(60)])], time.time())
    fill.add_skin_temperature([(first, [33.0 + index // 15 * 0.5 for index in range(60)])], time.time())

    # No minute of a later hour is here: more of this one may be in the log
    assert fill._due_hours(time.time()) == {}

    fill.add_minutes([(first + HOUR, [minute(70)])], time.time())
    # The recorder writes its own row for the hour right after it. Before that, one must not be there.
    assert fill._due_hours(first + HOUR + STATISTICS_DELAY_S - 1) == {}

    due = fill._due_hours(first + HOUR + STATISTICS_DELAY_S)
    assert sorted(due) == ["heart_rate", "movement_intensity", SKIN_TEMPERATURE]
    ((start, figure),) = due["heart_rate"]
    assert start == first
    assert (figure.count, figure.low, figure.high, figure.total / figure.count) == (60, 60, 63, 61.5)
    ((_start, skin),) = due[SKIN_TEMPERATURE]
    assert (skin.low, skin.high, skin.total / skin.count) == (33.0, 34.5, 33.75)
    # Handed out once
    assert fill._due_hours(time.time()) == {}


def test_an_hour_with_minutes_missing_gets_no_figures() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    fill._sinks = dict.fromkeys(("heart_rate",))  # type: ignore[assignment]
    fill.add_minutes([(first + 600, [minute(64)] * 50), (first + HOUR, [minute(70)] * 61)], time.time())

    due = fill._due_hours(time.time())
    assert [start for start, _figure in due["heart_rate"]] == [first + HOUR]


def test_an_hour_with_a_live_heart_rate_keeps_home_assistants_own_figures() -> None:
    first = an_hour_ago()
    fill = filling(first - 60)
    fill._sinks = dict.fromkeys(("heart_rate", "movement_intensity"))  # type: ignore[assignment]
    fill.note_live(first + 30 * 60)
    fill.add_minutes([(first, [minute(64, intensity=5)] * 61)], time.time())

    due = fill._due_hours(time.time())
    # The log only has the average of each minute
    assert sorted(due) == ["movement_intensity"]


# --- The entities -----------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _storage_in_memory(hass_storage: dict[str, Any]) -> None:
    """Keep what Home Assistant stores in memory, not in a folder of the tests."""


@pytest.fixture
async def mock_recorder_before_hass(async_test_recorder: Any) -> None:
    """Have a recorder ready to be set up before Home Assistant is."""


class Strap:
    """Stands in for the coordinator of a strap: its state, and what fills its history."""

    def __init__(self, hass: HomeAssistant, fill: LogFill | None) -> None:
        self.hass = hass
        self.address = FAKE_ADDRESS
        self.state = HelioStrapState(address=FAKE_ADDRESS)
        self.fill = fill
        self.last_update_success = True
        self.has_auth_key = True

    def async_add_listener(self, update: Any, context: Any = None) -> Any:
        return lambda: None


async def entities(hass: HomeAssistant, strap: Strap) -> dict[str, Any]:
    """Add the sensors and binary sensors of a strap; return them by key."""
    sensors = [HelioBleSensor(strap, description) for description in SENSORS]  # type: ignore[arg-type]
    binary = [HelioBleBinarySensor(strap, description) for description in BINARY_SENSORS]  # type: ignore[arg-type]
    await MockEntityPlatform(hass, domain="sensor").async_add_entities(sensors)
    await MockEntityPlatform(hass, domain="binary_sensor").async_add_entities(binary)
    return {entity.entity_description.key: entity for entity in (*sensors, *binary)}


async def a_strap(hass: HomeAssistant) -> tuple[Strap, LogFill, dict[str, Any]]:
    entry = MockConfigEntry(domain=DOMAIN, data={"address": FAKE_ADDRESS})
    entry.add_to_hass(hass)
    fill = LogFill(hass, entry)
    strap = Strap(hass, fill)
    return strap, fill, await entities(hass, strap)


async def test_only_the_entities_the_logs_have_values_for_are_filled(hass: HomeAssistant) -> None:
    _strap, fill, _added = await a_strap(hass)

    assert sorted(fill._sinks) == [
        "activity_state",
        "asleep",
        "heart_rate",
        "movement_intensity",
        "skin_temperature",
        "stress_score",
        "worn_on_wrist",
    ]


async def test_a_past_value_reads_like_the_values_next_to_it(hass: HomeAssistant) -> None:
    strap, _fill, added = await a_strap(hass)
    strap.state.heart_rate_bpm = 88
    strap.state.activity_state = "active"
    strap.state.minute_category = 0x40

    assert added["heart_rate"].past_state(64) == "64"
    assert added["heart_rate"].past_state(None) == "unknown"
    assert added["skin_temperature"].past_state(33.5) == "33.5"
    assert added["activity_state"].past_state("sleeping") == "sleeping"
    # Not a state the sensor lists
    assert added["activity_state"].past_state("flying") is None
    assert added["worn_on_wrist"].past_state(True) == "on"
    assert added["asleep"].past_state(False) == "off"
    assert added["asleep"].past_state(None) == "unknown"
    # Working out a past state leaves the state of now alone
    assert added["heart_rate"].native_value == 88
    assert added["activity_state"].native_value == "active"

    # The category byte of the minute that is running says nothing about a past minute
    now_attributes = {"friendly_name": "Activity State", "options": ["active"], "raw_category": "0x40"}
    assert added["activity_state"].past_attributes(now_attributes) == {
        "friendly_name": "Activity State",
        "options": ["active"],
    }
    assert added["heart_rate"].past_attributes({"unit_of_measurement": "bpm"}) == {"unit_of_measurement": "bpm"}


async def test_a_temperature_shown_in_fahrenheit_is_worked_out_in_fahrenheit(hass: HomeAssistant) -> None:
    registry = er.async_get(hass)
    entity_id = registry.async_get_or_create("sensor", "test_platform", f"{FAKE_ADDRESS}_skin_temperature").entity_id
    registry.async_update_entity_options(entity_id, "sensor", {"unit_of_measurement": UnitOfTemperature.FAHRENHEIT})
    _strap, _fill, added = await a_strap(hass)

    assert added["skin_temperature"].entity_id == entity_id
    assert added["skin_temperature"].past_state(33.5) == "92.3"


# --- In the recorder --------------------------------------------------------------------------------


async def kept(hass: HomeAssistant, entity_id: str) -> list[tuple[int, str]]:
    """Return what the recorder kept of an entity: each state and its second."""
    await async_wait_recording_done(hass)
    found = await get_instance(hass).async_add_executor_job(
        partial(
            history.state_changes_during_period,
            hass,
            dt_util.utc_from_timestamp(0),
            dt_util.utcnow() + dt.timedelta(days=1),
            entity_id,
        )
    )
    return [(round(state.last_updated.timestamp()), state.state) for state in found.get(entity_id, [])]


async def figures(hass: HomeAssistant, entity_id: str, first: float) -> list[dict[str, Any]]:
    """Return the hourly statistics the recorder has of an entity."""
    await async_wait_recording_done(hass)
    found = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(first - HOUR),
        None,
        {entity_id},
        "hour",
        None,
        {"mean", "min", "max"},
    )
    return list(found.get(entity_id, []))


def show(strap: Strap, added: dict[str, Any], **values: Any) -> None:
    """Have the strap say something now, as a poll does."""
    for name, value in values.items():
        setattr(strap.state, name, value)
    for entity in added.values():
        # An entity that is disabled by default was not added
        if entity.hass is not None:
            entity.async_write_ha_state()


async def test_the_minutes_the_strap_logged_while_away_are_in_the_history_afterwards(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    strap, fill, added = await a_strap(hass)
    heart_rate = added["heart_rate"].entity_id
    show(strap, added, heart_rate_bpm=66, worn_on_wrist=True, is_asleep=False, activity_state="resting_awake")
    await async_wait_recording_done(hass)
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    # Two hours of the log, from before Home Assistant had anything: a walk in the second half hour
    first = an_hour_ago(3)
    now = time.time()
    fill._looked_up = True
    for log in (MINUTES, SKIN_TEMPERATURE, STRESS):
        fill._until[log] = first - 60
    minutes = [
        minute(110 + index % 3, state="active", intensity=60) if 30 <= index < 60 else minute(64 + index // 60)
        for index in range(120)
    ]
    assert await fill.async_ready(now)
    fill.add_minutes([(first, minutes)], now)
    fill.add_skin_temperature([(first, [33.5] * 60 + [34.0] * 60)], now)
    fill.add_stress([(first, [40] * 100 + [55] * 20)], now)
    fill.async_flush(now)
    await hass.async_block_till_done()

    rows = [row for row in await kept(hass, heart_rate) if row[0] < now - 60]
    assert rows[:4] == [(first, "64"), (first + 1800, "110"), (first + 1860, "111"), (first + 1920, "112")]
    assert rows[-2:] == [(first + 3540, "112"), (first + 3600, "65")]
    assert [row for row in await kept(hass, added["activity_state"].entity_id) if row[0] < now - 60] == [
        (first, "resting_awake"),
        (first + 1800, "active"),
        (first + 3600, "resting_awake"),
    ]
    assert [row for row in await kept(hass, added["worn_on_wrist"].entity_id) if row[0] < now - 60] == [(first, "on")]
    assert [row for row in await kept(hass, added["skin_temperature"].entity_id) if row[0] < now - 60] == [
        (first, "33.5"),
        (first + 3600, "34.0"),
    ]
    assert [row for row in await kept(hass, added["stress_score"].entity_id) if row[0] < now - 60] == [
        (first, "40"),
        (first + 6000, "55"),
    ]
    # None of it went through the state machine
    assert changes == []
    assert hass.states.get(heart_rate).state == "66"
    # The heart rate, and activity, wear, sleep, movement, skin temperature and stress when they changed
    assert fill.states_written == len(rows) + 3 + 1 + 1 + 3 + 2 + 2
    assert not fill._waiting


async def test_a_past_state_carries_what_the_entity_says_of_itself(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    strap, fill, added = await a_strap(hass)
    show(strap, added, activity_state="active", minute_category=0x40, heart_rate_bpm=90)
    first = an_hour_ago()
    now = time.time()
    fill._looked_up = True
    fill._until[MINUTES] = first - 60
    fill.add_minutes([(first, [minute(52, state="sleeping")])], now)
    fill.async_flush(now)
    await async_wait_recording_done(hass)

    entity_id = added["activity_state"].entity_id
    found = await get_instance(hass).async_add_executor_job(
        partial(
            history.state_changes_during_period,
            hass,
            dt_util.utc_from_timestamp(0),
            dt_util.utcnow(),
            entity_id,
        )
    )
    past = found[entity_id][0]
    assert (past.state, past.last_updated.timestamp()) == ("sleeping", first)
    assert past.attributes["friendly_name"] == hass.states.get(entity_id).attributes["friendly_name"]
    assert past.attributes["device_class"] == "enum"
    assert "raw_category" not in past.attributes
    assert hass.states.get(entity_id).attributes["raw_category"] == "0x40"


async def test_how_far_the_history_is_filled_is_kept_across_a_restart(
    recorder_mock: Recorder, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    strap, fill, added = await a_strap(hass)
    show(strap, added, heart_rate_bpm=None)
    first = an_hour_ago()
    now = time.time()
    assert await fill.async_ready(now)
    fill._until[MINUTES] = first - 60
    fill.add_minutes([(first, [minute(64)] * 20)], now)
    fill.async_flush(now)
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(seconds=STORE_DELAY_S + 1))
    await hass.async_block_till_done()

    key = store_key(fill._entry.entry_id)
    assert hass_storage[key]["data"][MINUTES] == first + 19 * 60

    # After a restart the next poll reads on from there, whatever the strap says now: off the
    # wrist it has no heart rate, and the history still ends where it was filled to.
    again = LogFill(hass, fill._entry)
    again.async_add_sink("heart_rate", added["heart_rate"])
    later = now + 3 * HOUR
    assert await again.async_ready(later)
    assert again.until(MINUTES, later) == first + 19 * 60
    # A log that had nothing new is read from where it was
    assert again.until(STRESS, later) == fill.until(STRESS, later)


async def test_a_strap_that_is_new_here_is_filled_as_far_back_as_its_logs_go(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    _strap, fill, _added = await a_strap(hass)
    now = time.time()

    assert await fill.async_ready(now)
    for log in (MINUTES, SKIN_TEMPERATURE, STRESS):
        assert fill.until(log, now) == now - MAX_FILL_S


async def test_removing_the_strap_forgets_how_far_its_history_was_filled(
    hass: HomeAssistant, hass_storage: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"address": FAKE_ADDRESS})
    entry.add_to_hass(hass)
    key = store_key(entry.entry_id)
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {MINUTES: 1.0}}
    monkeypatch.setattr(integration, "async_unregister_card", AsyncMock())

    await integration.async_remove_entry(hass, entry)

    assert key not in hass_storage


async def test_without_a_recorder_nothing_is_filled(hass: HomeAssistant) -> None:
    _strap, fill, _added = await a_strap(hass)

    assert "recorder" not in hass.config.components
    assert not await fill.async_ready(time.time())
    fill.add_minutes([(an_hour_ago(), [minute(64)])], time.time())
    fill.async_flush(time.time())
    assert not fill._waiting
    assert fill.states_written == 0


async def test_an_hour_that_is_over_gets_its_statistics_from_its_minutes(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    strap, fill, added = await a_strap(hass)
    show(strap, added, heart_rate_bpm=66, skin_temperature_c=33.0, stress_score=30, movement_intensity=1)
    first = an_hour_ago(2)
    now = time.time()
    fill._looked_up = True
    for log in (MINUTES, SKIN_TEMPERATURE, STRESS):
        fill._until[log] = first - 60
    fill.add_minutes([(first, [minute(60 + index // 15, intensity=index) for index in range(61)])], now)
    fill.add_skin_temperature([(first, [33.0 + index // 15 * 0.5 for index in range(61)])], now)
    fill.add_stress([(first, [20 + index // 30 * 10 for index in range(61)])], now)
    fill.async_flush(now)
    for _ in range(200):
        if fill.hours_written == 4:
            break
        await asyncio.sleep(0.01)

    (hour,) = await figures(hass, added["heart_rate"].entity_id, first)
    assert hour["start"] == first
    assert (hour["mean"], hour["min"], hour["max"]) == (pytest.approx(61.5), 60, 63)
    (hour,) = await figures(hass, added["skin_temperature"].entity_id, first)
    assert (hour["mean"], hour["min"], hour["max"]) == (pytest.approx(33.75), 33.0, 34.5)
    (hour,) = await figures(hass, added["stress_score"].entity_id, first)
    assert (hour["mean"], hour["min"], hour["max"]) == (pytest.approx(25.0), 20, 30)
    (hour,) = await figures(hass, added["movement_intensity"].entity_id, first)
    assert (hour["mean"], hour["min"], hour["max"]) == (pytest.approx(29.5), 0, 59)
    assert fill.hours_written == 4


async def test_a_recorder_that_takes_no_past_state_is_left_alone(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    strap, fill, added = await a_strap(hass)
    show(strap, added, heart_rate_bpm=66)
    record = MagicMock(side_effect=TypeError("the recorder has changed"))
    monkeypatch.setattr(backfill, "async_record_past_state", record)
    first = an_hour_ago()
    now = time.time()
    fill._looked_up = True
    fill._until[MINUTES] = first - 60
    fill.add_minutes([(first, [minute(60 + index) for index in range(10)])], now)
    fill.async_flush(now)
    fill.add_minutes([(first + 600, [minute(80 + index) for index in range(10)])], now)
    fill.async_flush(now)

    # Tried once, said once, and not again
    assert record.call_count == 1
    assert len([r for r in caplog.records if r.levelname == "ERROR" and r.name == backfill.__name__]) == 1
    assert fill.states_written == 0
    assert not fill._waiting
    # What the strap says now is untouched
    assert hass.states.get(added["heart_rate"].entity_id).state == "66"


# --- The reads of a poll ----------------------------------------------------------------------------

ZONE = dt.timezone(dt.timedelta(hours=-5))


def start_header(count: int, first: dt.datetime) -> bytes:
    """A 0x004B start reply: how many bytes follow, and when the first record was logged."""
    offset = first.utcoffset()
    assert offset is not None
    return (
        b"\x10\x01\x01"
        + struct.pack("<I", count)
        + struct.pack(
            "<HBBBBBb",
            first.year,
            first.month,
            first.day,
            first.hour,
            first.minute,
            first.second,
            int(offset.total_seconds() // 900),
        )
    )


def reply(first: dt.datetime, raw: bytes, *, announced: int | None = None) -> dict[str, Any]:
    """What a read of a log brings: a run of records, whole, or cut short of the bytes announced."""
    whole = announced is None
    return {
        "start_header": start_header(len(raw) if whole else announced, first),
        "declared_units": len(raw) if whole else announced,
        "raw": raw if whole else b"",
        "partial": raw,
        "error": None if whole else "timeout",
    }


NOTHING = {"start_header": b"", "declared_units": 0, "raw": b"", "partial": b"", "error": None}


class Reads:
    """Stands in for the strap's logs: answers each read with the next canned reply for its log."""

    def __init__(self, **replies: list[dict[str, Any]]) -> None:
        self.replies = {int(dtype.removeprefix("log_"), 16): list(queue) for dtype, queue in replies.items()}
        self.asked: list[tuple[int, dt.datetime]] = []

    async def __call__(self, _client: Any, _codec: Any, dtype: int, since: dt.datetime, **_: Any) -> dict[str, Any]:
        self.asked.append((dtype, since))
        queue = self.replies.get(dtype, [])
        return queue.pop(0) if queue else NOTHING


def poll_with(fill: LogFill, reads: Reads) -> co.HelioBleCoordinator:
    """Return a coordinator whose log reads are answered from canned replies."""
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord.fill = fill
    coord._4b_unsettled = False
    coord._minutes_read = []
    coord._skin_read = []
    coord._fetch_4b_transaction = reads  # type: ignore[method-assign]
    return coord


def ready(fill: LogFill) -> LogFill:
    fill.async_ready = AsyncMock(return_value=True)  # type: ignore[method-assign]
    fill.async_flush = MagicMock()  # type: ignore[method-assign]
    return fill


async def test_after_a_gap_the_logs_are_read_on_from_where_the_history_ends() -> None:
    now = dt.datetime.now(ZONE).replace(second=0, microsecond=0)
    ended = now - dt.timedelta(hours=2)
    fill = ready(filling(ended.timestamp()))
    asked_from = ended + dt.timedelta(minutes=1)
    reads = Reads(
        log_01=[reply(asked_from, bytes.fromhex(WORN_64_BPM * 100 + WORN_71_BPM * 19))],
        log_2e=[reply(asked_from, struct.pack("<hhhh", 0, 0, 3350, 0) * 119)],
        log_13=[reply(asked_from, bytes([40]) * 119)],
    )
    coord = poll_with(fill, reads)
    await coord._fill_history(MagicMock(), MagicMock(), now)

    # Each log is asked for once, from the minute after the last one the history has
    assert reads.asked == [(0x01, asked_from), (FETCH_SKIN_TEMPERATURE, asked_from), (0x13, asked_from)]
    first = asked_from.timestamp()
    assert waiting(fill, "heart_rate") == [(64, first), (71, first + 6000)]
    assert waiting(fill, STRESS) == [(40, first)]
    assert [at for _value, at in waiting(fill, SKIN_TEMPERATURE)] == [first]
    assert fill.until(MINUTES, now.timestamp()) == first + 118 * 60
    fill.async_flush.assert_called_once_with(now.timestamp())


async def test_a_long_log_that_is_cut_short_is_read_on_at_the_next_poll() -> None:
    now = dt.datetime.now(ZONE).replace(second=0, microsecond=0)
    ended = now - dt.timedelta(hours=10)
    fill = ready(filling(ended.timestamp()))
    asked_from = ended + dt.timedelta(minutes=1)
    reads = Reads(
        # Three hours of the ten arrive in order before the read has taken as long as it may,
        # and the last record is cut in the middle
        log_01=[reply(asked_from, bytes.fromhex(WORN_64_BPM * 180) + b"\x50\x00", announced=8 * 599)],
    )
    coord = poll_with(fill, reads)
    await coord._fill_history(MagicMock(), MagicMock(), now)

    assert [dtype for dtype, _since in reads.asked].count(0x01) == 1
    reached = asked_from.timestamp() + 179 * 60
    assert fill.until(MINUTES, now.timestamp()) == reached

    # The next poll asks for the minute after that
    again = Reads(log_01=[reply(asked_from + dt.timedelta(minutes=180), bytes.fromhex(WORN_71_BPM * 30))])
    coord._fetch_4b_transaction = again  # type: ignore[method-assign]
    await coord._fill_history(MagicMock(), MagicMock(), now)
    assert again.asked[0] == (0x01, asked_from + dt.timedelta(minutes=180))
    assert waiting(fill, "heart_rate") == [(64, asked_from.timestamp()), (71, reached + 60)]


async def test_a_log_with_a_hole_is_read_run_by_run() -> None:
    now = dt.datetime.now(ZONE).replace(second=0, microsecond=0)
    ended = now - dt.timedelta(hours=3)
    fill = ready(filling(ended.timestamp()))
    asked_from = ended + dt.timedelta(minutes=1)
    second_run = asked_from + dt.timedelta(minutes=90)
    reads = Reads(
        log_01=[
            reply(asked_from, bytes.fromhex(WORN_64_BPM * 60)),
            # Asked for the minute after the first run, the strap answers from where its log goes on
            reply(second_run, bytes.fromhex(WORN_64_BPM * 88)),
        ],
    )
    coord = poll_with(fill, reads)
    await coord._fill_history(MagicMock(), MagicMock(), now)

    assert [since for dtype, since in reads.asked if dtype == 0x01] == [
        asked_from,
        asked_from + dt.timedelta(minutes=60),
    ]
    assert waiting(fill, "heart_rate") == [(64, asked_from.timestamp()), (64, second_run.timestamp())]


async def test_within_reach_of_the_usual_reads_no_log_is_read_twice() -> None:
    now = dt.datetime.now(ZONE).replace(second=0, microsecond=0)
    ended = now - dt.timedelta(minutes=3)
    fill = ready(filling(ended.timestamp()))
    reads = Reads()
    coord = poll_with(fill, reads)
    # What the poll has just read for the values of now
    usual = (now - dt.timedelta(minutes=30)).timestamp()
    coord._minutes_read = [(usual, parse_minute_records_01(bytes.fromhex(WORN_64_BPM * 29 + WORN_71_BPM)))]
    coord._skin_read = [((now - dt.timedelta(minutes=10)).timestamp(), [33.5] * 10)]
    await coord._fill_history(MagicMock(), MagicMock(), now)

    assert reads.asked == []
    # The two minutes that have ended since
    assert waiting(fill, "heart_rate") == [(64, ended.timestamp() + 60), (71, ended.timestamp() + 120)]
    assert waiting(fill, SKIN_TEMPERATURE) == [(33.5, ended.timestamp() + 60)]
    # The stress sensor showed the newest score at every poll: nothing to fill
    assert waiting(fill, STRESS) == []
    assert fill.until(STRESS, now.timestamp()) == now.timestamp()


async def test_a_strap_without_an_auth_key_fills_nothing() -> None:
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord.fill = None
    coord._fetch_4b_transaction = AsyncMock()  # type: ignore[method-assign]
    await coord._fill_history(MagicMock(), MagicMock(), dt.datetime.now(ZONE))

    coord._fetch_4b_transaction.assert_not_awaited()
