"""Filling Home Assistant's history from the strap's own logs.

The strap writes a record a minute to its own memory whether or not Home Assistant can hear it:
heart rate, movement, the wear and sleep flag, skin temperature and stress. Its logs can be read
again from any time on. When the strap is back, the minutes for which Home Assistant has no values
of its own are written into its history at the time they were logged, and every hour that has
passed gets its statistics from the minutes of that hour.

Neither goes through the state machine. Nothing changes state because of a value that is hours
old, so no automation runs on one.

Home Assistant gives integrations a way to add the statistics of a past hour, and that is what is
used for those. It gives them none to add a past state. A past state is handed to the recorder the
way the state machine hands it a new one, with the time of the record in place of now. If a release
changes how the recorder takes one in, the first failure is logged and no further past state is
written; everything else carries on.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
import logging
import math
import time
from typing import Any, Protocol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, EVENT_STATE_CHANGED
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .protocol import HelioMinuteSample

_LOGGER = logging.getLogger(__name__)

PastValue = float | int | str | bool | None

MINUTE = 60.0
HOUR = 3600
# How far back the history is filled. The log has been read back about two days.
MAX_FILL_S = 48 * 3600.0
# A minute further than this after the one before it follows a hole in the log: its values are
# written whether or not they changed.
HOLE_S = 90.0
# Two live heart rate readings at most this far apart belong to one stretch in which Home Assistant
# had the heart rate itself.
LIVE_GAP_S = 15.0
MAX_LIVE_STRETCHES = 512
# An hour's statistics are taken from its minutes only if nearly all of them are here.
MIN_HOUR_MINUTES = 57
# Seconds after the end of an hour before its statistics are written. The recorder writes its own
# row for the hour a few seconds after it has ended, and must have done so first: it does not
# expect to find one there.
STATISTICS_DELAY_S = 600.0
# The recorder stops recording when its queue grows too long. Past states wait here while it is busy.
MAX_BACKLOG = 20_000
MAX_WAITING = 20_000
# The logs, by the name their progress is kept under.
MINUTES = "minutes"
SKIN_TEMPERATURE = "skin_temperature"
STRESS = "stress_score"

# The entities whose history is filled, by their key.
SENSOR_KEYS = frozenset({"heart_rate", "activity_state", "movement_intensity", SKIN_TEMPERATURE, STRESS})
BINARY_SENSOR_KEYS = frozenset({"worn_on_wrist", "asleep"})
# The sensors whose hourly mean, minimum and maximum are taken from the logs, with the unit the
# logs have them in.
STATISTICS_UNITS: dict[str, str | None] = {
    "heart_rate": "bpm",
    SKIN_TEMPERATURE: "°C",
    STRESS: None,
    "movement_intensity": None,
}

STORE_VERSION = 1
# Seconds after which the progress is written down. A restart before that reads a few minutes twice.
STORE_DELAY_S = 30.0

_NOTHING: Any = object()


def store_key(entry_id: str) -> str:
    """Return where it is kept how far the history of one strap has been filled."""
    return f"amazfit_helio_ble.history.{entry_id}"


class PastSink(Protocol):
    """An entity whose history can be filled."""

    entity_id: str

    def past_state(self, value: PastValue) -> str | None:
        """Return the state the entity would have with ``value``."""

    def past_attributes(self, attributes: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return the attributes of now without those that only describe now."""


@dataclass
class _Figure:
    """The mean, minimum and maximum of one sensor over an hour of the log."""

    count: int = 0
    total: float = 0.0
    low: float = math.inf
    high: float = -math.inf

    def add(self, value: float) -> None:
        self.count += 1
        self.total += value
        self.low = min(self.low, value)
        self.high = max(self.high, value)


@dataclass
class _Hour:
    minutes: int = 0
    # Whether Home Assistant had a live heart rate at some time in the hour.
    live: bool = False
    figures: dict[str, _Figure] = field(default_factory=dict)


class LogFill:
    """Writes what the strap logged into the history of its entities."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._sinks: dict[str, PastSink] = {}
        # The time of the newest record of each log that has been taken in, in seconds
        self._until: dict[str, float] = {}
        self._looked_up = False
        # What was last written of each entity, so that a value is written when it changes
        self._written: dict[str, Any] = {}
        self._waiting: deque[tuple[str, PastValue, float]] = deque(maxlen=MAX_WAITING)
        self._hours: dict[int, _Hour] = {}
        # Stretches of time with a live heart rate, oldest first
        self._live: list[list[float]] = []
        self._states_off = False
        self._statistics_off = False
        self._importing = False
        self.states_written = 0
        self.hours_written = 0
        # How far the history has been filled from each log, kept across restarts
        self._store: Store[dict[str, float]] | None = None

    # --- The entities ----------------------------------------------------------------------------

    @callback
    def async_add_sink(self, key: str, sink: PastSink) -> CALLBACK_TYPE:
        """Fill the history of an entity from now on; return how to stop."""
        self._sinks[key] = sink

        @callback
        def _remove() -> None:
            if self._sinks.get(key) is sink:
                del self._sinks[key]

        return _remove

    # --- Where the history ends ------------------------------------------------------------------

    async def async_ready(self, now: float) -> bool:
        """Return whether there is a history to fill, once it is known how far it has been filled."""
        if not self._sinks or _recorder(self._hass) is None:
            return False
        if not self._looked_up:
            self._looked_up = True
            # Kept across restarts. A strap that is new here is filled as far back as its logs go.
            kept = await self._progress().async_load() or {}
            for log in (MINUTES, SKIN_TEMPERATURE, STRESS):
                try:
                    self._until[log] = float(kept.get(log, now - MAX_FILL_S))
                except (TypeError, ValueError):
                    self._until[log] = now - MAX_FILL_S
        return True

    def _progress(self) -> Store[dict[str, float]]:
        if self._store is None:
            self._store = Store(self._hass, STORE_VERSION, store_key(self._entry.entry_id))
        return self._store

    def until(self, log: str, now: float) -> float:
        """Return the time of the newest record of a log that is in the history, in seconds."""
        return max(self._until.get(log, now - MAX_FILL_S), now - MAX_FILL_S)

    def caught_up(self, log: str, now: float) -> None:
        """Note that the history has what a log holds up to now, from what the entity itself said."""
        self._until[log] = now

    def note_live(self, now: float) -> None:
        """Note that a live heart rate arrived at ``now``."""
        self._hours.setdefault(int(now // HOUR), _Hour()).live = True
        if self._live and now - self._live[-1][1] <= LIVE_GAP_S:
            self._live[-1][1] = now
            return
        self._live.append([now, now])
        if len(self._live) > MAX_LIVE_STRETCHES:
            del self._live[: len(self._live) - MAX_LIVE_STRETCHES]

    def _had_live(self, start: float, end: float) -> bool:
        for first, last in reversed(self._live):
            if last < start:
                return False
            if first <= end:
                return True
        return False

    # --- What the strap logged -------------------------------------------------------------------

    def _new_records(self, log: str, runs: Iterable[tuple[float, list[Any]]], now: float) -> Iterable[tuple[float, Any, bool]]:
        """Yield the records of a log that are not in the history yet: time, record, after a hole.

        The minute that is still running is left for the next read.
        """
        for first, records in runs:
            for index, record in enumerate(records):
                at = first + MINUTE * index
                before = self._until.get(log, now - MAX_FILL_S)
                if at <= before or at + MINUTE > now or at < now - MAX_FILL_S:
                    continue
                self._until[log] = at
                yield at, record, at - before > HOLE_S

    def add_minutes(self, runs: Iterable[tuple[float, list[HelioMinuteSample]]], now: float) -> None:
        """Take in runs of the per-minute log, each with the time of its first record."""
        for at, sample, hole in self._new_records(MINUTES, runs, now):
            hour = self._hours.setdefault(int(at // HOUR), _Hour())
            hour.minutes += 1
            self._write("activity_state", sample.activity_state, at, hole)
            self._write("worn_on_wrist", sample.worn_on_wrist, at, hole)
            self._write("asleep", sample.activity_state == "sleeping", at, hole)
            self._write("movement_intensity", sample.movement_intensity, at, hole)
            self._figure(hour, "movement_intensity", sample.movement_intensity)
            if self._had_live(at, at + MINUTE):
                # Home Assistant recorded this minute's heart rate itself. The first minute after
                # it is written whatever was written before it.
                self._written.pop("heart_rate", None)
                continue
            self._write("heart_rate", sample.heart_rate_bpm, at, hole)
            self._figure(hour, "heart_rate", sample.heart_rate_bpm)

    def add_skin_temperature(self, runs: Iterable[tuple[float, list[float | None]]], now: float) -> None:
        """Take in runs of the skin temperature log. A minute off the wrist has no reading."""
        for at, reading, hole in self._new_records(SKIN_TEMPERATURE, runs, now):
            self._write(SKIN_TEMPERATURE, reading, at, hole)
            self._figure(self._hours.setdefault(int(at // HOUR), _Hour()), SKIN_TEMPERATURE, reading)

    def add_stress(self, runs: Iterable[tuple[float, list[int]]], now: float) -> None:
        """Take in runs of the stress log. A minute without a score keeps the one before it."""
        for at, score, hole in self._new_records(STRESS, runs, now):
            if not 1 <= score <= 100:
                continue
            self._write(STRESS, score, at, hole)
            self._figure(self._hours.setdefault(int(at // HOUR), _Hour()), STRESS, score)

    @staticmethod
    def _figure(hour: _Hour, key: str, value: float | None) -> None:
        if value is not None:
            hour.figures.setdefault(key, _Figure()).add(float(value))

    def _write(self, key: str, value: PastValue, at: float, fresh: bool) -> None:
        """Queue a value for the history, if it says something new."""
        if not fresh and self._written.get(key, _NOTHING) == value:
            return
        self._written[key] = value
        self._waiting.append((key, value, at))

    # --- Into the recorder -----------------------------------------------------------------------

    @callback
    def async_flush(self, now: float) -> None:
        """Write what waits, and the statistics of the hours that are over."""
        self._async_write_states()
        if self._looked_up and self._until:
            self._progress().async_delay_save(lambda: dict(self._until), STORE_DELAY_S)
        if self._statistics_off or self._importing:
            return
        due = self._due_hours(now)
        if not due:
            return
        self._importing = True
        self._entry.async_create_background_task(
            self._hass, self._async_import(due), name=f"amazfit_helio_ble statistics {self._entry.entry_id}"
        )

    @callback
    def _async_write_states(self) -> None:
        if not self._waiting:
            return
        recorder = _recorder(self._hass)
        if recorder is None or self._states_off:
            self._waiting.clear()
            return
        try:
            while self._waiting and recorder.backlog < MAX_BACKLOG:
                key, value, at = self._waiting.popleft()
                sink = self._sinks.get(key)
                if sink is not None and async_record_past_state(self._hass, recorder, sink, value, at):
                    self.states_written += 1
        except Exception:
            # The recorder no longer takes a state in this way. Nothing else depends on it.
            _LOGGER.exception(
                "Past values could not be written into the history; "
                "no more will be written until Home Assistant restarts"
            )
            self._states_off = True
            self._waiting.clear()

    def _due_hours(self, now: float) -> dict[str, list[tuple[int, _Figure]]]:
        """Take out the hours that are over, per sensor, oldest first."""
        newest = self._until.get(MINUTES)
        if newest is None:
            return {}
        open_hour = int(newest // HOUR)
        due: dict[str, list[tuple[int, _Figure]]] = {}
        for index in sorted(self._hours):
            # An hour is over once a minute of a later one is here, and is written once the
            # recorder has written its own row for it.
            if index >= open_hour or (index + 1) * HOUR + STATISTICS_DELAY_S > now:
                break
            hour = self._hours.pop(index)
            if hour.minutes < MIN_HOUR_MINUTES:
                continue
            for key, figure in hour.figures.items():
                # Home Assistant's own figures for a heart rate it heard every second are the
                # better ones: the log only has the average of each minute.
                if key in self._sinks and not (key == "heart_rate" and hour.live):
                    due.setdefault(key, []).append((index * HOUR, figure))
        return due

    async def _async_import(self, due: dict[str, list[tuple[int, _Figure]]]) -> None:
        """Write the statistics of hours that are over."""
        try:
            for key, hours in due.items():
                sink = self._sinks.get(key)
                if sink is not None and await async_import_hours(
                    self._hass, sink.entity_id, STATISTICS_UNITS[key], hours
                ):
                    self.hours_written += len(hours)
        except HomeAssistantError as err:
            _LOGGER.debug("Statistics of past hours were not written: %s", err)
        except Exception:
            _LOGGER.exception(
                "Statistics of past hours could not be written; "
                "no more will be written until Home Assistant restarts"
            )
            self._statistics_off = True
        finally:
            self._importing = False


def _recorder(hass: HomeAssistant) -> Any:
    """Return the recorder, if Home Assistant has one running."""
    if "recorder" not in hass.config.components:
        return None
    # Imported here: an installation without the recorder may lack what it needs to be imported.
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415

    return get_instance(hass)


@callback
def async_record_past_state(
    hass: HomeAssistant, recorder: Any, sink: PastSink, value: PastValue, timestamp: float
) -> bool:
    """Hand the recorder a state an entity had at a time that is over."""
    entity_id = sink.entity_id
    # What the entity says about itself now: its unit, its classes, its name
    current = hass.states.get(entity_id)
    if current is None:
        return False
    if not recorder.enabled or EVENT_STATE_CHANGED in recorder.exclude_event_types:
        return False
    if (recorded := recorder.entity_filter) is not None and not recorded(entity_id):
        return False
    if timestamp < time.time() - recorder.keep_days * 86400.0:
        # The recorder would throw it out the next time it tidies up
        return False
    state = sink.past_state(value)
    if state is None:
        return False
    when = dt_util.utc_from_timestamp(timestamp)
    context = Context()
    past = State(
        entity_id,
        state,
        sink.past_attributes(current.attributes),
        last_changed=when,
        last_reported=when,
        last_updated=when,
        context=context,
        validate_entity_id=False,
        state_info=current.state_info,
        last_updated_timestamp=timestamp,
    )
    recorder.queue_task(
        Event(
            EVENT_STATE_CHANGED,
            {"entity_id": entity_id, "old_state": None, "new_state": past},
            time_fired_timestamp=timestamp,
            context=context,
        )
    )
    return True


def _in_unit(native: str | None, unit: str | None) -> Callable[[float], float] | None:
    """Return how to convert a value of the log to a statistics unit."""
    if unit == native:
        return lambda value: value
    if native == "°C" and unit in TemperatureConverter.VALID_UNITS:
        return partial(TemperatureConverter.convert, from_unit=native, to_unit=unit)
    return None


async def async_import_hours(
    hass: HomeAssistant, entity_id: str, native_unit: str | None, hours: list[tuple[int, _Figure]]
) -> bool:
    """Write the statistics of one entity for hours that are over."""
    recorder = _recorder(hass)
    if recorder is None:
        return False
    from homeassistant.components.recorder.models import (  # noqa: PLC0415
        StatisticData,
        StatisticMeanType,
        StatisticMetaData,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        STATISTIC_UNIT_TO_UNIT_CONVERTER,
        async_import_statistics,
        get_metadata,
    )

    known = await recorder.async_add_executor_job(partial(get_metadata, hass, statistic_ids={entity_id}))
    if entity_id in known:
        # The unit the entity's statistics are kept in, which is the one that counts: a row in
        # another would be read as one in this.
        existing = known[entity_id][1]
        if existing.get("mean_type") is not StatisticMeanType.ARITHMETIC:
            return False
        unit = existing["unit_of_measurement"]
        unit_class = existing["unit_class"]
        name = existing["name"]
    else:
        current = hass.states.get(entity_id)
        if current is None:
            return False
        unit = current.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        converter = STATISTIC_UNIT_TO_UNIT_CONVERTER.get(unit)
        unit_class = converter.UNIT_CLASS if converter is not None else None
        name = None
    convert = _in_unit(native_unit, unit)
    if convert is None:
        return False
    metadata = StatisticMetaData(
        mean_type=StatisticMeanType.ARITHMETIC,
        has_sum=False,
        name=name,
        source="recorder",
        statistic_id=entity_id,
        unit_class=unit_class,
        unit_of_measurement=unit,
    )
    statistics = [
        StatisticData(
            start=dt_util.utc_from_timestamp(start),
            mean=convert(figure.total / figure.count),
            min=convert(figure.low),
            max=convert(figure.high),
        )
        for start, figure in hours
        if figure.count
    ]
    if not statistics:
        return False
    async_import_statistics(hass, metadata, statistics)
    return True
