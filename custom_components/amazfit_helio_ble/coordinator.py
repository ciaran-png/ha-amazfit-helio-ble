"""Bluetooth coordinator for Amazfit Helio Strap (Model A2445)."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
import datetime as dt
from datetime import timedelta
import logging
import statistics
import struct
import time
from types import MappingProxyType
from typing import Any
import zlib

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .backfill import MINUTES, SKIN_TEMPERATURE, STRESS, LogFill
from .const import (
    CONF_AUTH_KEY,
    CONF_CONTINUOUS_HR,
    CONF_POLL_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    LEFT_TO_PHONE,
    UUID_CHAR_FW_REV,
    UUID_CHAR_HW_REV,
)
from .gatt_cache import (
    async_reset_gatt_cache,
    connection_carrier,
    describe_services,
    is_missing_characteristic,
    plan_reconnect,
)
from .models import HelioStrapState
from .protocol import (
    CONFIG_CMD_CAPABILITIES_REPLY,
    CONFIG_CMD_READ_REPLY,
    CONFIG_CMD_WRITE_REPLY,
    CONFIG_GROUP_HEALTH,
    CONFIG_GROUP_NAMES,
    CONFIG_GROUP_WORKOUT,
    CONFIG_SETTING_NAMES,
    CONFIG_STATUS_OK,
    CONFIG_TYPE_BYTE,
    CONFIG_TYPE_BYTE_LIST,
    CONFIG_TYPE_NAMES,
    ENDPOINT_AUTH,
    ENDPOINT_BATTERY,
    ENDPOINT_CONFIG,
    ENDPOINT_EXERTION_SUMMARY,
    ENDPOINT_FIND_DEVICE,
    ENDPOINT_HEART_RATE,
    ENDPOINT_SENSOR_FETCH,
    ENDPOINT_SERVICES,
    ENDPOINT_STEPS,
    FETCH_BLOOD_OXYGEN,
    FETCH_BREATHING_RATE,
    FETCH_SKIN_TEMPERATURE,
    FETCH_SLEEP_HRV,
    FETCH_SLEEP_SESSION,
    SKIN_TEMPERATURE_RECORD_SIZE,
    HelioSleepNight,
    HELIO_DEFAULT_NAME,
    HUAMI_COMPANY_ID,
    HelioMinuteSample,
    UUID_CHAR_ACTIVITY_DATA,
    UUID_CHAR_BATTERY_LEVEL,
    UUID_CHAR_CHUNKED_READ,
    UUID_CHAR_CHUNKED_WRITE,
    UUID_CHAR_HEART_RATE_MEAS,
    UUID_SVC_HUAMI_FEE0,
    WRITABLE_SETTINGS,
    ZeppAuthError,
    ZeppAuthSession,
    ZeppChunkCodec,
    ZeppSetting,
    ZeppSettingsGroup,
    build_config_capabilities_000a,
    build_config_read_000a,
    build_config_write_000a,
    build_find_band_001a,
    check_config_request_000a,
    compute_rmssd_ms,
    parse_activity_0016,
    parse_4b_start_header,
    parse_auth_key_hex,
    parse_battery_0029,
    parse_blood_oxygen_25,
    parse_ble_heart_rate_measurement,
    parse_breathing_rate_38,
    parse_config_ack_000a,
    parse_config_capabilities_000a,
    parse_config_response_000a,
    parse_exertion_summary_0022,
    parse_latest_stress_13,
    parse_minute_records_01,
    parse_service_directory_0000,
    parse_skin_temperature_2e,
    parse_sleep_event_001d,
    parse_sleep_hrv_49,
    parse_sleep_sessions_48,
    parse_zlib_1s_hr_4c,
)

_LOGGER = logging.getLogger(__name__)

_RR_WINDOW_SECONDS = 120.0
# A GATT write that never returns (a proxy that lost the strap without reporting it) must not freeze
# the session: every write is bounded, and a session that hears nothing for this long is rebuilt.
_GATT_WRITE_TIMEOUT_S = 10.0
_STALL_FLOOR_S = 300.0
# The per-minute log is read in contiguous runs; follow at most this many runs to reach the newest minute.
_MINUTE_LOG_MAX_RUNS = 4
# The 1 s heart rate log is read 15 minutes back. Its newest sample is the current heart rate only
# while it is this close to now; an older one is the last reading before the strap stopped measuring.
_HR_LOG_MAX_AGE_S = 180.0
# The strap files one sleep record per day and may revise it, so it is looked at now and then, not on
# every poll. The logs that go with a night are read only when that record is new or has changed.
_NIGHT_CHECK_INTERVAL_S = 1800.0
_NIGHT_LOOK_BACK = timedelta(days=3)
_NIGHT_MAX_ATTEMPTS = 3
_NIGHT_FETCH_TIMEOUT_S = 20.0
# Through a proxy the last packets of a long log can land after the strap's closing reply.
_NIGHT_FETCH_DRAIN_S = 0.5
# A night's other logs can trail its sleep record: one that is still empty is asked for again
# until this long after waking.
_NIGHT_LOGS_LATE = timedelta(hours=2)
# A reply is one unbroken run of records, so the skin temperature log is read on from each gap,
# this many runs at most.
_NIGHT_MAX_RUNS = 4
# The newest minute of the skin temperature log counts as current only while it is this close to now.
# Long enough to ride out two failed reads at the default three-minute poll
_SKIN_TEMPERATURE_MAX_AGE = timedelta(minutes=10)
# Blood oxygen readings in the one log seen were five and ten minutes apart. A reading is shown
# for this long, and the log is read back this far.
_BLOOD_OXYGEN_MAX_AGE = timedelta(hours=1)
# After a transfer that went wrong the strap may still be sending. Before the next request it is
# given this long without a reply or a packet, within this limit.
_4B_SETTLE_QUIET_S = 1.0
_4B_SETTLE_MAX_S = 6.0
# The strap answers with records from the requested time on (a log of one record a minute starts at
# the top of that minute). Its clock may run a little ahead of this one.
_4B_REPLY_EARLY = timedelta(minutes=1)
_4B_CLOCK_AHEAD = timedelta(minutes=5)
# Filling the history: a log is read on from where the history ends when that is further back than
# the usual read of that log reaches, this many runs a poll at most. Otherwise the usual read is used.
_FILL_MAX_RUNS = 6
_FILL_MINUTES_REACH_S = 28 * 60.0
_FILL_SKIN_TEMPERATURE_REACH_S = 9 * 60.0
_FILL_STRESS_REACH_S = 30 * 60.0
# After a live link drops, how long no adapter may hear the strap before it counts as out of range.
_AWAY_AFTER_DROP_S = 30.0
# How long the strap is left to the phone app. Reading a day takes that a minute or two, finding the strap can take longer
_PHONE_PAUSE_S = 15 * 60
# How long the strap has to answer a request on its settings endpoint
_SETTINGS_ANSWER_TIMEOUT_S = 5.0
# The groups that hold the settings Home Assistant shows. Each is read whole, once per session
_SETTINGS_GROUPS = (CONFIG_GROUP_HEALTH, CONFIG_GROUP_WORKOUT)
# A group that got no answer this many times in a row is only asked for once an hour, so that a strap
# that never answers does not hold up every poll
_SETTINGS_MAX_MISSES = 2
_SETTINGS_RETRY_S = 3600.0
# How long a change waits for the strap's service directory in a session that has just begun
_DIRECTORY_TIMEOUT_S = 2.0
# Said in the answer of the research action itself, which people attach to public reports
_SETTINGS_ARE_PERSONAL = (
    "This holds personal settings: your goals, your heart rate zones and the times of your reminders, readable "
    "and in the hex. Look through it before you attach it to a public issue, and leave out what you would "
    "rather keep to yourself."
)


def _in_order_payload(packets: list[bytes]) -> bytes:
    """The payload of the 0x004B data packets that arrived in order from sequence 0, up to the first gap."""
    out = bytearray()
    expected_seq = 0
    prev_pkt: bytes | None = None
    for pkt in packets:
        if not pkt:
            break
        if prev_pkt is not None and pkt == prev_pkt:
            continue
        prev_pkt = pkt
        if pkt[0] != (expected_seq & 0xFF):
            break
        expected_seq += 1
        out.extend(pkt[1:])
    return bytes(out)


def _describe_failed_transfer(result: dict[str, Any]) -> str:
    """What a failed 0x004B transfer got as far as, for the debug log."""
    return (
        f"{result['error']}; start reply {bytes(result['start_header'][:7]).hex() or 'none'}, "
        f"{len(result['packets'])} packets, closing reply {bytes(result['done_header'] or b'').hex() or 'none'}"
    )


def _is_answer_of_kind(cmd: int) -> Callable[[bytes], bool]:
    """Whether an answer on the settings endpoint is of a kind, by its first byte."""
    return lambda payload: payload[:1] == bytes([cmd])


def _is_settings_of(number: int, codes: Sequence[int], with_constraints: bool) -> Callable[[bytes], bool]:
    """Whether an answer is the one to a read of a group, or of these settings of it.

    The strap can answer late. An answer for another group, of the other kind, or with settings that
    were not asked for belongs to a request that was given up on. A refusal is taken as it comes.
    """

    def matches(payload: bytes) -> bool:
        if payload[:1] != bytes([CONFIG_CMD_READ_REPLY]):
            return False
        if len(payload) < 5 or payload[1] != CONFIG_STATUS_OK:
            return True
        if payload[2] != number or payload[4] == int(not with_constraints):
            return False
        group = parse_config_response_000a(payload) if codes else None
        return group is None or all(setting.code in codes for setting in group.settings)

    return matches


def _settings_answer(number: int, answer: bytes | None, with_constraints: bool) -> ZeppSettingsGroup | None:
    """The answer to a read of a group, if it is one for that group and of that kind."""
    group = parse_config_response_000a(answer) if answer else None
    if group is None or group.group != number or group.with_constraints is not with_constraints:
        return None
    return group


def _describe_settings_group(number: int, plain: bytes | None, constrained: bytes | None) -> dict[str, Any]:
    """One group of the strap's settings for the research action: what was decoded, and both answers as they came.

    The values are those of the answer without constraints, which is decoded furthest. The allowed
    values come from the answer with constraints, for the settings that were decoded there too.
    """
    values = _settings_answer(number, plain, False)
    limits = _settings_answer(number, constrained, True)
    decoded = values or limits
    names = CONFIG_SETTING_NAMES.get(number, {})
    limit_of = {setting.code: setting for setting in limits.settings} if limits is not None else {}
    settings: list[dict[str, Any]] = []
    for setting in decoded.settings if decoded is not None else ():
        entry: dict[str, Any] = {
            "code": f"0x{setting.code:02X}",
            "name": names.get(setting.code),
            "type": CONFIG_TYPE_NAMES[setting.type],
            "value": list(setting.value) if isinstance(setting.value, tuple) else setting.value,
        }
        limit = limit_of.get(setting.code)
        if limit is not None and limit.type == setting.type:
            if limit.allowed is not None:
                entry["allowed"] = list(limit.allowed)
            if limit.minimum is not None:
                entry["min"], entry["max"] = limit.minimum, limit.maximum
        settings.append(entry)
    return {
        "group": f"0x{number:02X}",
        "name": CONFIG_GROUP_NAMES.get(number),
        "version": decoded.version if decoded is not None else None,
        "announced": decoded.announced if decoded is not None else None,
        "complete": decoded is not None and decoded.complete,
        "settings": settings,
        "undecoded_hex": decoded.undecoded.hex() if decoded is not None else "",
        "answer_hex": plain.hex() if plain else None,
        "answer_with_allowed_values_hex": constrained.hex() if constrained else None,
    }


def _build_4b_ts(when: dt.datetime) -> bytes:
    """Encode a Home Assistant timezone-aware datetime into Zepp OS 0x004B 9-byte timestamp."""
    off = when.utcoffset() or timedelta(0)
    tz_quarters = int(off.total_seconds() // 900)
    return struct.pack(
        "<HBBBBBbB",
        when.year,
        when.month,
        when.day,
        when.hour,
        when.minute,
        when.second,
        tz_quarters,
        1,
    )


class HelioBleCoordinator(DataUpdateCoordinator[HelioStrapState]):
    """Manages passive BLE presence and active GATT / Zepp OS sessions for an Amazfit Helio Strap."""

    # Ends the time the strap is left to the phone app; None when it is not
    _end_phone_pause: CALLBACK_TYPE | None = None
    # The connection of the periodic poll that is running
    _poll_client: BleakClient | None = None
    # The endpoints in the service directory the strap sent last
    _listed_endpoints: frozenset[int] = frozenset()
    # The version of each group of settings in the strap's last answer; a change is written with it
    _settings_versions: Mapping[int, int] = MappingProxyType({})
    # The groups the strap has answered for, and for the others how often in a row it did not, and when last
    _settings_answered: frozenset[int] = frozenset()
    _settings_misses: Mapping[int, tuple[int, float]] = MappingProxyType({})
    # The request on the settings endpoint that is waiting: whether an answer is its own, and where that goes
    _settings_waiter: tuple[Callable[[bytes], bool], asyncio.Future[bytes]] | None = None

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.address: str = entry.data["address"].upper()
        # Since minor version 2 the key lives in data; options is only read for entries not yet migrated.
        raw_key = str(entry.data.get(CONF_AUTH_KEY) or entry.options.get(CONF_AUTH_KEY) or "").strip()
        self._auth_key: bytes | None = parse_auth_key_hex(raw_key) if raw_key else None
        continuous = bool(
            entry.options.get(CONF_CONTINUOUS_HR, entry.data.get(CONF_CONTINUOUS_HR, False))
        )
        poll_s = int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))

        self.state = HelioStrapState(
            address=self.address,
            name=entry.title or DEFAULT_NAME,
            continuous_hr_enabled=continuous,
        )

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{self.address}",
            update_interval=timedelta(seconds=poll_s),
        )
        self.data = self.state
        self._lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._fetch_lock = asyncio.Lock()
        self._settings_lock = asyncio.Lock()
        self._settings_change_lock = asyncio.Lock()
        self._unsub_adv: CALLBACK_TYPE | None = None
        self._unsub_unavail: CALLBACK_TYPE | None = None
        self._stream_task: asyncio.Task[None] | None = None
        self._active_client: BleakClient | None = None
        self._active_codec: ZeppChunkCodec | None = None
        self._stopping: bool = False

        self._4b_expected_cmd: int | None = None
        self._4b_event = asyncio.Event()
        self._4b_last_hdr: bytes = b""
        self._4b_packets: list[bytes] = []
        # Set after a transfer that went wrong: a late reply to it must not answer the next request
        self._4b_unsettled: bool = False

        # What the strap logged while Home Assistant had no values of its own goes into the history
        # of the entities: see backfill.py. The logs need the session an auth_key opens.
        self.fill: LogFill | None = LogFill(hass, entry) if self._auth_key is not None else None
        # The runs of the per-minute and the skin temperature log the last poll read, each with the
        # time of its first record
        self._minutes_read: list[tuple[float, list[HelioMinuteSample]]] = []
        self._skin_read: list[tuple[float, list[float | None]]] = []

        self._rr_window: deque[tuple[float, float]] = deque()
        self._last_sleep_push_mono: float = float("-inf")
        self._last_night_check: float = float("-inf")
        self._night_attempts: int = 0
        # When the newest skin temperature minute was logged, and its value
        self._skin_temperature: tuple[dt.datetime, float] | None = None
        # When the newest blood oxygen reading was taken, and its value
        self._blood_oxygen: tuple[dt.datetime, int] | None = None
        # The newest night read from the strap, its figure from each log read so far, and the logs
        # still to be read
        self._night: HelioSleepNight | None = None
        self._night_values: dict[int, float] = {}
        self._night_logs_due: set[int] = set()
        self._last_rx_mono: float = time.monotonic()
        self._stall_timeout_s: float = max(_STALL_FLOOR_S, 2.0 * poll_s + 60.0)
        # Consecutive sessions that failed because the service table had no Zepp characteristic.
        self._missing_char_streak: int = 0
        self._encrypted_eps: dict[int, bool] = {
            ENDPOINT_BATTERY: False,
            ENDPOINT_FIND_DEVICE: True,
            ENDPOINT_STEPS: False,
            ENDPOINT_HEART_RATE: False,
            ENDPOINT_EXERTION_SUMMARY: False,
            ENDPOINT_SENSOR_FETCH: False,
        }

    @property
    def has_auth_key(self) -> bool:
        return self._auth_key is not None

    async def async_start(self) -> None:
        """Register passive BLE callbacks and start stream if configured."""
        self._stopping = False
        self._unsub_adv = bluetooth.async_register_callback(
            self.hass,
            self._async_on_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=self.address),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
        self._unsub_unavail = bluetooth.async_track_unavailable(
            self.hass,
            self._async_on_unavailable,
            self.address,
            connectable=True,
        )
        svc_info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        if svc_info is not None:
            self.state.rssi = svc_info.rssi
            self.state.in_range = True
            if svc_info.name:
                self.state.name = svc_info.name

        if self.state.continuous_hr_enabled:
            self._ensure_stream_task()

    async def async_stop(self) -> None:
        """Cleanly cancel background streaming, wait for in-flight GATT operations, and disconnect."""
        self._stopping = True
        if self._end_phone_pause:
            self._end_phone_pause()
            self._end_phone_pause = None
        if self._unsub_adv:
            self._unsub_adv()
            self._unsub_adv = None
        if self._unsub_unavail:
            self._unsub_unavail()
            self._unsub_unavail = None
        await self._stop_stream_task()
        async with self._lock:
            if self._active_client is not None and self._active_client.is_connected:
                try:
                    await self._active_client.disconnect()
                except Exception:
                    pass
            self._active_client = None
            self._active_codec = None

    @callback
    def _async_on_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if (
            service_info.name == HELIO_DEFAULT_NAME
            or HUAMI_COMPANY_ID in service_info.manufacturer_data
            or UUID_SVC_HUAMI_FEE0 in [u.lower() for u in service_info.service_uuids]
            or service_info.address.upper() == self.address
        ):
            self.state.rssi = service_info.rssi
            self.state.in_range = True
            if service_info.name:
                self.state.name = service_info.name
            self.async_update_listeners()

    @callback
    def _async_on_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        # Home Assistant says this once. While the strap is connected it is in range, whether or not it
        # advertises; if the link then drops and stays down, _run_continuous_stream notices.
        if self._active_client is not None and self._active_client.is_connected:
            return
        self._mark_out_of_range()

    @callback
    def _mark_out_of_range(self) -> None:
        """Show that the strap is gone, and no live reading from before it left."""
        self.state.in_range = False
        self.state.heart_rate_bpm = None
        # Nothing is polled while the strap is away, so nothing would age this reading out
        self._skin_temperature = None
        self.state.skin_temperature_c = None
        self._blood_oxygen = None
        self.state.blood_oxygen_pct = None
        self.async_update_listeners()

    def _get_ble_device(self) -> Any:
        return bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)

    async def _read_device_info_once(self, client: BleakClient) -> None:
        updated = False
        if self.state.fw_version is None:
            try:
                fw = await client.read_gatt_char(UUID_CHAR_FW_REV)
                val = bytes(fw).decode("utf-8", errors="ignore").strip()
                if val:
                    self.state.fw_version = val
                    updated = True
            except Exception:
                pass
        if self.state.hw_version is None:
            try:
                hw = await client.read_gatt_char(UUID_CHAR_HW_REV)
                val = bytes(hw).decode("utf-8", errors="ignore").strip()
                if val:
                    self.state.hw_version = val
                    updated = True
            except Exception:
                pass
        if updated:
            dev_reg = dr.async_get(self.hass)
            if hasattr(dev_reg, "async_get_device_by_identifier"):
                device = dev_reg.async_get_device_by_identifier(
                    (DOMAIN, self.address), self.entry.entry_id
                )
            else:
                device = dev_reg.async_get_device(identifiers={(DOMAIN, self.address)})
            if device is not None:
                dev_reg.async_update_device(
                    device.id,
                    hw_version=self.state.hw_version,
                    sw_version=self.state.fw_version,
                )

    async def _safe_write_ack(self, client: BleakClient, ack_bytes: bytes) -> None:
        if not client.is_connected:
            return
        try:
            async with self._write_lock:
                if client.is_connected:
                    await asyncio.wait_for(
                        client.write_gatt_char(UUID_CHAR_CHUNKED_READ, ack_bytes, response=False),
                        timeout=_GATT_WRITE_TIMEOUT_S,
                    )
        except (BleakError, OSError, RuntimeError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Ignored chunk ACK write after disconnect: %s", err)

    async def _send_zepp(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        endpoint: int,
        payload: bytes,
        encrypt: bool | None = None,
    ) -> None:
        if endpoint == ENDPOINT_CONFIG:
            # Nothing passes here that could change a setting other than the ones that are known
            check_config_request_000a(payload)
        use_enc = self._encrypted_eps.get(endpoint, False) if encrypt is None else encrypt
        async with self._write_lock:
            for chunk in codec.encode_message(endpoint, payload, encrypt=use_enc):
                await asyncio.wait_for(
                    client.write_gatt_char(UUID_CHAR_CHUNKED_WRITE, chunk, response=False),
                    timeout=_GATT_WRITE_TIMEOUT_S,
                )

    @property
    def has_live_session(self) -> bool:
        """True while an authenticated continuous-stream session is up."""
        client = self._active_client
        return client is not None and client.is_connected and self._active_codec is not None

    async def _wait_4b_reply(self, client: BleakClient, timeout: float) -> bool:
        """Wait for the next 0x004B reply, giving up early once `client` is no longer a live link.

        A reply can never arrive from a dropped connection, and a transaction that keeps waiting on one
        holds `_fetch_lock` against the reconnected session.
        """
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(self._4b_event.wait(), timeout=min(1.0, remaining))
                return True
            except asyncio.TimeoutError:
                if not client.is_connected:
                    return False

    async def _fetch_4b_transaction(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        dtype: int,
        since: dt.datetime,
        *,
        start_timeout: float = 2.5,
        complete_timeout: float = 4.5,
        drain_s: float = 0.05,
    ) -> dict[str, Any]:
        """Run one 0x004B bucket read, on a channel no earlier read is still answering on."""
        if self._4b_unsettled:
            await self._settle_4b(client, codec)
        # Until this read is known to have ended cleanly, including when it raises
        self._4b_unsettled = True
        result = await self._run_4b_transaction(
            client, codec, dtype, since, start_timeout=start_timeout, complete_timeout=complete_timeout, drain_s=drain_s
        )
        self._4b_unsettled = result["error"] is not None
        return result

    async def _settle_4b(self, client: BleakClient, codec: ZeppChunkCodec) -> None:
        """Close a transfer that went wrong and wait until the strap has stopped sending.

        The strap sometimes answers seconds late. A reply that arrives after its request was given
        up on would be taken for the answer to the next one, and pair that request with the wrong
        header or the wrong data.
        """
        self._4b_expected_cmd = None
        try:
            await self._send_zepp(client, codec, ENDPOINT_SENSOR_FETCH, b"\x03\x00", encrypt=False)
            deadline = time.monotonic() + _4B_SETTLE_MAX_S
            while client.is_connected and time.monotonic() < deadline:
                packets_seen = len(self._4b_packets)
                self._4b_event.clear()
                try:
                    await asyncio.wait_for(self._4b_event.wait(), timeout=_4B_SETTLE_QUIET_S)
                except asyncio.TimeoutError:
                    if len(self._4b_packets) == packets_seen:
                        break
        finally:
            self._4b_packets.clear()
            self._4b_unsettled = False

    def _first_record_time(
        self,
        dtype: int,
        result: dict[str, Any],
        since: dt.datetime,
        now: dt.datetime,
        record_size: int | None = None,
    ) -> dt.datetime | None:
        """When the first record of a reply was logged, or None if the reply cannot answer this request.

        A reply that starts before the requested time, or announces more one-a-minute records than
        fit between its start and now, is the late answer to another request.
        """
        header = parse_4b_start_header(result["start_header"])
        fits = header is not None and since - _4B_REPLY_EARLY <= header[1] <= now + _4B_CLOCK_AHEAD
        if fits and record_size is not None:
            count, first = header
            minutes = max(0, int((now + _4B_CLOCK_AHEAD - first).total_seconds() // 60)) + 2
            fits = count % record_size == 0 and count <= minutes * record_size
        if not fits:
            self._4b_unsettled = True
            _LOGGER.debug(
                "0x4B dtype=0x%02X: start reply %s does not fit a request from %s; discarding",
                dtype,
                bytes(result["start_header"][:15]).hex() or "none",
                since,
            )
            return None
        return header[1]

    async def _run_4b_transaction(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        dtype: int,
        since: dt.datetime,
        *,
        start_timeout: float,
        complete_timeout: float,
        drain_s: float,
    ) -> dict[str, Any]:
        """Run one non-destructive 0x004B bucket read and report every stage of it.

        Closes with 0x03 0x00 so the strap's own sync cursor is preserved. `raw` holds the reassembled
        stream only when the sequence counters and the CRC-32 both check out. When a transfer is cut
        short, `partial` holds the start of the stream that did arrive in order; it has no checksum.
        """
        result: dict[str, Any] = {
            "start_header": b"",
            "declared_units": None,
            "done_header": None,
            "packets": [],
            "duplicates": 0,
            "seq_ok": None,
            "crc_ok": None,
            "raw": b"",
            "partial": b"",
            "error": None,
        }
        self._4b_packets.clear()
        self._4b_expected_cmd = 0x01
        self._4b_event.clear()
        await self._send_zepp(
            client, codec, ENDPOINT_SENSOR_FETCH, bytes([0x01, dtype]) + _build_4b_ts(since), encrypt=False
        )
        if not await self._wait_4b_reply(client, start_timeout):
            self._4b_expected_cmd = None
            result["error"] = "no start reply from the strap"
            return result
        self._4b_expected_cmd = None
        hdr = self._4b_last_hdr
        result["start_header"] = hdr
        if len(hdr) < 7 or hdr[0] != 0x10 or hdr[1] != 0x01 or hdr[2] != 0x01:
            result["error"] = "unexpected start reply from the strap"
            return result

        declared_units = struct.unpack_from("<I", hdr, 3)[0]
        result["declared_units"] = declared_units
        if declared_units > 0:
            self._4b_packets.clear()
            self._4b_expected_cmd = 0x02
            self._4b_event.clear()
            await self._send_zepp(client, codec, ENDPOINT_SENSOR_FETCH, b"\x02", encrypt=False)
            done_hdr: bytes | None = None
            if await self._wait_4b_reply(client, complete_timeout):
                done_hdr = self._4b_last_hdr
            else:
                result["error"] = "no completion reply from the strap"
            self._4b_expected_cmd = None
            result["packets"] = list(self._4b_packets)
            if not client.is_connected:
                result["partial"] = _in_order_payload(result["packets"])
                return result

            if done_hdr is not None and len(done_hdr) >= 7 and done_hdr[:3] == b"\x10\x02\x01":
                result["done_header"] = done_hdr
                # Allow separate GATT notify socket/proxy pipes on 00000005 to finish draining
                await asyncio.sleep(drain_s)
                expected_crc = struct.unpack_from("<I", done_hdr, 3)[0]
                packets = list(self._4b_packets)
                result["packets"] = packets
                assembled = bytearray()
                seq_ok = True
                expected_seq = 0
                duplicates = 0
                prev_pkt: bytes | None = None
                for pkt in packets:
                    if not pkt:
                        seq_ok = False
                        break
                    if prev_pkt is not None and pkt == prev_pkt:
                        duplicates += 1
                        continue
                    prev_pkt = pkt
                    if pkt[0] != (expected_seq & 0xFF):
                        seq_ok = False
                        break
                    expected_seq += 1
                    assembled.extend(pkt[1:])
                seq_ok = seq_ok and expected_seq > 0
                result["seq_ok"] = seq_ok
                result["duplicates"] = duplicates
                if seq_ok:
                    raw_stream = bytes(assembled)
                    actual_crc = zlib.crc32(raw_stream) & 0xFFFFFFFF
                    result["crc_ok"] = actual_crc == expected_crc
                    if actual_crc == expected_crc:
                        result["raw"] = raw_stream
                    else:
                        result["error"] = "CRC mismatch"
                        _LOGGER.debug(
                            "0x4B dtype=0x%02X CRC mismatch (expected 0x%08X, got 0x%08X, bytes=%d); discarding",
                            dtype,
                            expected_crc,
                            actual_crc,
                            len(raw_stream),
                        )
                else:
                    result["error"] = "sequence mismatch"
                    result["partial"] = bytes(assembled)
                    _LOGGER.debug(
                        "0x4B dtype=0x%02X sequence mismatch (units=%d, pkts=%d, seqs=%s); discarding",
                        dtype,
                        declared_units,
                        len(packets),
                        [p[0] for p in packets[:12] if p],
                    )

            else:
                if done_hdr is not None:
                    # Seen as `10 02 32` part-way through a long log
                    result["done_header"] = done_hdr
                    result["error"] = "the strap ended the transfer early"
                    await asyncio.sleep(drain_s)
                    result["packets"] = list(self._4b_packets)
                result["partial"] = _in_order_payload(result["packets"])

        self._4b_expected_cmd = 0x03
        self._4b_event.clear()
        await self._send_zepp(client, codec, ENDPOINT_SENSOR_FETCH, b"\x03\x00", encrypt=False)
        await self._wait_4b_reply(client, 1.0)
        self._4b_expected_cmd = None
        return result

    async def _fetch_4b_bucket(
        self, client: BleakClient, codec: ZeppChunkCodec, dtype: int, since: dt.datetime
    ) -> bytes:
        """Non-destructively read & CRC-verify a 0x004B telemetry bucket (closes with 0x03 0x00)."""
        result = await self._fetch_4b_transaction(client, codec, dtype, since)
        return result["raw"]

    async def _poll_skin_temperature(
        self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime
    ) -> None:
        """Read the newest minute of the skin temperature log. It is a skin reading only while the strap is worn.

        A read now and then fails. The last reading then stays on show until it is too old to pass
        for the current one.
        """
        self._skin_read = []
        if self.state.worn_on_wrist is not True:
            self._skin_temperature = None
            self.state.skin_temperature_c = None
            return
        since = now - _SKIN_TEMPERATURE_MAX_AGE
        result = await self._fetch_4b_transaction(client, codec, FETCH_SKIN_TEMPERATURE, since)
        first = None
        if result["raw"]:
            first = self._first_record_time(FETCH_SKIN_TEMPERATURE, result, since, now, SKIN_TEMPERATURE_RECORD_SIZE)
        elif result["declared_units"] != 0:
            _LOGGER.debug("Skin temperature log read failed (%s)", _describe_failed_transfer(result))
        if first is not None:
            self._skin_read = [(first.timestamp(), parse_skin_temperature_2e(result["raw"]))]
            readings = [
                (first + timedelta(minutes=i), t)
                for i, t in enumerate(parse_skin_temperature_2e(result["raw"]))
                if t is not None
            ]
            if readings:
                self._skin_temperature = readings[-1]
        reading = self._skin_temperature
        if reading is not None and abs(now - reading[0]) > _SKIN_TEMPERATURE_MAX_AGE:
            reading = self._skin_temperature = None
        self.state.skin_temperature_c = reading[1] if reading is not None else None

    def _blood_oxygen_enabled(self) -> bool:
        """True while the Blood Oxygen sensor is enabled. Its log is not read for a disabled sensor."""
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{self.address}_blood_oxygen")
        entry = registry.async_get(entity_id) if entity_id is not None else None
        return entry is not None and entry.disabled_by is None

    async def _poll_blood_oxygen(
        self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime
    ) -> None:
        """Read the newest reading of the blood oxygen log, for an enabled sensor only.

        A strap that is taking no blood oxygen readings has an empty log. The newest reading stays
        on show until it is too old to pass for a current one.
        """
        if not self._blood_oxygen_enabled():
            self._blood_oxygen = None
            self.state.blood_oxygen_pct = None
            return
        since = now - _BLOOD_OXYGEN_MAX_AGE
        result = await self._fetch_4b_transaction(client, codec, FETCH_BLOOD_OXYGEN, since)
        raw = result["raw"]
        if not raw and result["declared_units"] and len(result["partial"]) == result["declared_units"]:
            # Every announced byte arrived in order; only the strap's checksum did not
            raw = result["partial"]
        if raw:
            if self._first_record_time(FETCH_BLOOD_OXYGEN, result, since, now) is not None:
                readings = [
                    (dt_util.utc_from_timestamp(ts), percent)
                    for ts, percent in parse_blood_oxygen_25(raw)
                    if since.timestamp() - _4B_REPLY_EARLY.total_seconds()
                    <= ts
                    <= now.timestamp() + _4B_CLOCK_AHEAD.total_seconds()
                ]
                if readings:
                    self._blood_oxygen = max(readings, key=lambda reading: reading[0])
        elif result["declared_units"] != 0:
            _LOGGER.debug("Blood oxygen log read failed (%s)", _describe_failed_transfer(result))
        reading = self._blood_oxygen
        if reading is not None and abs(now - reading[0]) > _BLOOD_OXYGEN_MAX_AGE:
            reading = self._blood_oxygen = None
        self.state.blood_oxygen_pct = reading[1] if reading is not None else None

    def _night_check_due(self) -> bool:
        """Wall time: the monotonic clock stands still while the computer sleeps, often all night."""
        return not 0 <= time.time() - self._last_night_check < _NIGHT_CHECK_INTERVAL_S

    async def _poll_last_night(self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime) -> None:
        """Look for the newest night now and then, and read what is still missing of it.

        A read that fails is tried again at the next poll, a few times at most: the logs are long,
        and every read costs the strap battery.
        """
        if not self._night_check_due():
            return
        self._night_attempts += 1
        done = False
        try:
            done = await self._read_last_night(client, codec, now)
        finally:
            # Also when the link dropped part-way: a poor link is not asked again on every poll
            if done or self._night_attempts >= _NIGHT_MAX_ATTEMPTS:
                self._last_night_check = time.time()
                self._night_attempts = 0

    async def _read_last_night(self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime) -> bool:
        """Return True once the newest night and all its logs are in hand."""
        since = now - _NIGHT_LOOK_BACK
        record = await self._fetch_night_log(client, codec, FETCH_SLEEP_SESSION, since, now)
        if record is None:
            return False
        nights = [
            night
            for night in parse_sleep_sessions_48(record["raw"])
            if since - timedelta(days=1) <= night.end <= now + _4B_CLOCK_AHEAD
        ]
        if not nights:
            return True
        night = max(nights, key=lambda n: n.end)
        if night != self._night:
            if self._night is None or self._night.start != night.start:
                # What has been read so far belongs to another night
                self._night_values = {}
            self._night = night
            self._night_logs_due = {FETCH_SKIN_TEMPERATURE, FETCH_BREATHING_RATE, FETCH_SLEEP_HRV}
        try:
            for dtype in sorted(self._night_logs_due):
                values = await self._read_night_values(client, codec, dtype, night, now)
                if values is None:
                    continue
                if values:
                    if dtype == FETCH_SKIN_TEMPERATURE:
                        self._night_values[dtype] = round(statistics.median(values), 2)
                    else:
                        self._night_values[dtype] = round(statistics.fmean(values), 1)
                else:
                    self._night_values.pop(dtype, None)
                    if now - night.end < _NIGHT_LOGS_LATE:
                        # The strap may not have written this log out yet
                        continue
                self._night_logs_due.discard(dtype)
        finally:
            # The night and its figures change together at the end of a pass, never log by log,
            # so the sensors do not pass through a half-read night
            self.state.last_night = night
            self.state.night_skin_temperature_c = self._night_values.get(FETCH_SKIN_TEMPERATURE)
            self.state.night_breathing_rate = self._night_values.get(FETCH_BREATHING_RATE)
            hrv = self._night_values.get(FETCH_SLEEP_HRV)
            self.state.night_hrv_ms = round(hrv) if hrv is not None else None
        return not self._night_logs_due

    async def _read_night_values(
        self, client: BleakClient, codec: ZeppChunkCodec, dtype: int, night: HelioSleepNight, now: dt.datetime
    ) -> list[float] | None:
        """One log's readings that fall inside the night. None if it could not be read."""
        first, last = night.start.timestamp(), night.end.timestamp()
        since = night.start.astimezone(now.tzinfo)
        if dtype != FETCH_SKIN_TEMPERATURE:
            log = await self._fetch_night_log(client, codec, dtype, since, now)
            if log is None:
                return None
            parse = parse_breathing_rate_38 if dtype == FETCH_BREATHING_RATE else parse_sleep_hrv_49
            return [float(value) for ts, value in parse(log["raw"]) if first <= ts < last]

        temperatures: list[float] = []
        for _ in range(_NIGHT_MAX_RUNS):
            log = await self._fetch_night_log(client, codec, dtype, since, now, minutes_until=night.end)
            if log is None:
                return None
            minutes = parse_skin_temperature_2e(log["raw"])
            if not minutes:
                break
            run_start: dt.datetime = log["first_record_at"]
            temperatures += [
                t
                for i, t in enumerate(minutes)
                if t is not None and first <= run_start.timestamp() + 60 * i < last
            ]
            since = run_start + timedelta(minutes=len(minutes))
            if since >= night.end:
                break
        return temperatures

    async def _fetch_night_log(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        dtype: int,
        since: dt.datetime,
        now: dt.datetime,
        *,
        minutes_until: dt.datetime | None = None,
    ) -> dict[str, Any] | None:
        """Read one of the longer logs. None if it did not arrive whole; an empty log is a valid answer.

        A log is sent from `since` onward, however long ago the night ended, and on a weak link the
        strap ends a transfer without its checksum. Such a transfer is used when every byte it
        announced arrived in order. For a log of one record a minute, `minutes_until` also accepts
        one whose in-order start reaches that time: the night is complete even though the rest is not.
        """
        result = await self._fetch_4b_transaction(
            client, codec, dtype, since, complete_timeout=_NIGHT_FETCH_TIMEOUT_S, drain_s=_NIGHT_FETCH_DRAIN_S
        )
        if result["declared_units"] == 0:
            return result
        if result["declared_units"] is not None:
            record_size = SKIN_TEMPERATURE_RECORD_SIZE if dtype == FETCH_SKIN_TEMPERATURE else None
            first = self._first_record_time(dtype, result, since, now, record_size)
            if first is None:
                return None
            result["first_record_at"] = first
            if result["raw"]:
                return result
            if len(result["partial"]) == result["declared_units"]:
                # Every announced byte arrived in order; only the strap's checksum did not. Seen on
                # a weak link, where the strap closes with `10 02 32` after its last packet.
                result["raw"] = result["partial"]
                return result
            if minutes_until is not None:
                needed = max(0, -int((first - minutes_until).total_seconds() // 60)) * SKIN_TEMPERATURE_RECORD_SIZE
                if 0 < needed <= len(result["partial"]):
                    result["raw"] = result["partial"][:needed]
                    return result
        _LOGGER.debug("Night log 0x%02X did not arrive whole (%s)", dtype, _describe_failed_transfer(result))
        return None

    async def _fetch_latest_minute_records(
        self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime
    ) -> list[HelioMinuteSample]:
        """Read the newest per-minute records, following the log past any gap.

        One 0x004B reply covers a single contiguous run of minutes. When a minute is missing from the
        strap's log inside the look-back window, the reply stops there, so the last record of that
        reply is not the current minute. Ask again from the end of each run until one reaches the
        present. Returns an empty list when the present could not be reached (a failed follow-up read),
        so the caller keeps its current state instead of applying a stale minute.
        """
        since = now - timedelta(minutes=30)
        newest: list[HelioMinuteSample] = []
        self._minutes_read = []
        for _ in range(_MINUTE_LOG_MAX_RUNS):
            result = await self._fetch_4b_transaction(client, codec, 0x01, since)
            if result["declared_units"] == 0:
                # Nothing logged at or after `since`: the run already in hand is the newest there is
                return newest
            run = parse_minute_records_01(result["raw"]) if result["raw"] else []
            if not run:
                _LOGGER.debug(
                    "Minute log read from %s failed (%s); keeping the current state", since, result["error"]
                )
                return []
            header = parse_4b_start_header(result["start_header"])
            if header is None:
                return run
            newest = run
            self._minutes_read.append((header[1].timestamp(), run))
            run_end = header[1] + timedelta(minutes=len(run))
            if run_end >= now - timedelta(minutes=2):
                return newest
            if run_end <= since:
                _LOGGER.debug("Minute log made no progress past %s; keeping the current state", since)
                return []
            _LOGGER.debug("Minute log run ends at %s, before the present; reading on from there", run_end)
            since = run_end
        _LOGGER.debug("Minute log did not reach the present in %d runs; keeping the current state", _MINUTE_LOG_MAX_RUNS)
        return []

    async def _fetch_log_runs(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        dtype: int,
        after_s: float,
        now: dt.datetime,
        record_size: int,
    ) -> list[tuple[float, bytes]]:
        """Read a log of one record a minute from after a time on, run by run, as far as it comes.

        One reply is one unbroken run of records. A long one can end without its checksum, on a weak
        link or because it takes longer than a read may: the records that arrived in order are
        used, and the next poll reads on from there. Each run comes with the time of its first record.
        """
        runs: list[tuple[float, bytes]] = []
        since = dt.datetime.fromtimestamp(after_s + 60.0, tz=now.tzinfo)
        for _ in range(_FILL_MAX_RUNS):
            if since >= now - timedelta(minutes=2):
                break
            result = await self._fetch_4b_transaction(
                client, codec, dtype, since, complete_timeout=_NIGHT_FETCH_TIMEOUT_S, drain_s=_NIGHT_FETCH_DRAIN_S
            )
            if not result["declared_units"]:
                break
            # The per-minute log announces its run in records, the other logs in bytes
            first = self._first_record_time(dtype, result, since, now, None if dtype == 0x01 else record_size)
            if first is None:
                break
            raw = result["raw"] or result["partial"]
            raw = raw[: len(raw) // record_size * record_size]
            _LOGGER.debug(
                "History: log 0x%02X from %s: %d of %s announced, %d records %s",
                dtype,
                first,
                len(raw),
                result["declared_units"],
                len(raw) // record_size,
                "whole" if result["raw"] else f"in order ({result['error']})",
            )
            if not raw:
                break
            runs.append((first.timestamp(), raw))
            if not result["raw"]:
                break
            since = first + timedelta(minutes=len(raw) // record_size)
        return runs

    async def _fill_history(self, client: BleakClient, codec: ZeppChunkCodec, now: dt.datetime) -> None:
        """Write what the strap logged into the history, for the time Home Assistant has no values of its own.

        Where the history ends within reach of the usual reads of this poll, their records are
        used. Further back, after the strap was away or Home Assistant was off, the log is read on
        from where the history ends.
        """
        fill = getattr(self, "fill", None)
        now_s = now.timestamp()
        if fill is None or not await fill.async_ready(now_s):
            return
        minutes = list(getattr(self, "_minutes_read", []))
        if now_s - fill.until(MINUTES, now_s) > _FILL_MINUTES_REACH_S:
            runs = await self._fetch_log_runs(client, codec, 0x01, fill.until(MINUTES, now_s), now, 8)
            minutes = [(first, parse_minute_records_01(raw)) for first, raw in runs]
        fill.add_minutes(minutes, now_s)

        skin = list(getattr(self, "_skin_read", []))
        if now_s - fill.until(SKIN_TEMPERATURE, now_s) > _FILL_SKIN_TEMPERATURE_REACH_S:
            runs = await self._fetch_log_runs(
                client,
                codec,
                FETCH_SKIN_TEMPERATURE,
                fill.until(SKIN_TEMPERATURE, now_s),
                now,
                SKIN_TEMPERATURE_RECORD_SIZE,
            )
            skin = [(first, parse_skin_temperature_2e(raw)) for first, raw in runs]
        fill.add_skin_temperature(skin, now_s)

        if now_s - fill.until(STRESS, now_s) > _FILL_STRESS_REACH_S:
            runs = await self._fetch_log_runs(client, codec, 0x13, fill.until(STRESS, now_s), now, 1)
            fill.add_stress([(first, list(raw)) for first, raw in runs], now_s)
        else:
            # The sensor showed the newest score at every poll in between
            fill.caught_up(STRESS, now_s)
        fill.async_flush(now_s)

    async def async_dump_sensor_log(
        self, dtype: int, since: dt.datetime, timeout_s: float = 180.0
    ) -> dict[str, Any]:
        """Protocol-research helper: read one raw 0x004B run over the live session, non-destructively."""
        no_session = (
            "Reading the raw sensor log needs the live session: turn on the Continuous 1 Hz Stream switch first."
        )
        if not self.has_live_session:
            raise HomeAssistantError(no_session)
        async with self._fetch_lock:
            client = self._active_client
            codec = self._active_codec
            if client is None or not client.is_connected or codec is None:
                raise HomeAssistantError(no_session)
            try:
                result = await self._fetch_4b_transaction(
                    client, codec, dtype, since, start_timeout=5.0, complete_timeout=timeout_s, drain_s=0.5
                )
            except (BleakError, OSError, RuntimeError) as err:
                raise HomeAssistantError(
                    f"Reading the raw sensor log failed: {err or type(err).__name__}"
                ) from err
        out: dict[str, Any] = {
            "dtype": dtype,
            "since": since.isoformat(),
            "start_header": result["start_header"].hex(),
            "declared_units": result["declared_units"],
            "done_header": result["done_header"].hex() if result["done_header"] else None,
            "packet_count": len(result["packets"]),
            "duplicates": result["duplicates"],
            "seq_ok": result["seq_ok"],
            "crc_ok": result["crc_ok"],
            "error": result["error"],
            "raw_hex": result["raw"].hex(),
        }
        header = parse_4b_start_header(result["start_header"])
        if header is not None:
            out["first_unit_at"] = header[1].isoformat()
        if result["error"] is not None and result["packets"]:
            out["packets_hex"] = [p.hex() for p in result["packets"]]
        return out

    async def _poll_extended_zepp_metrics(
        self, client: BleakClient, codec: ZeppChunkCodec, *, night_logs: bool = True
    ) -> None:
        """Pull Exertion (0x0022), Worn/Intensity (0x4B/0x01), Stress (0x4B/0x13), and 1s HR log (0x4B/0x4C)."""
        async with self._fetch_lock:
            now = dt_util.now()
            midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            await self._send_zepp(client, codec, ENDPOINT_EXERTION_SUMMARY, b"\x00", encrypt=False)
            await asyncio.sleep(0.15)
            await self._send_zepp(
                client, codec, ENDPOINT_EXERTION_SUMMARY, b"\x0c" + struct.pack("<I", midnight), encrypt=False
            )
            await asyncio.sleep(0.25)

            mins = await self._fetch_latest_minute_records(client, codec, now)
            if mins:
                latest_m = mins[-1]
                self.state.worn_on_wrist = latest_m.worn_on_wrist
                self.state.activity_state = latest_m.activity_state
                self.state.minute_category = latest_m.category
                self.state.movement_intensity = latest_m.movement_intensity
                # Refresh sleep state from minute classification unless a 0x001D push arrived within 5 minutes
                if (time.monotonic() - self._last_sleep_push_mono) > 300.0:
                    self.state.is_asleep = latest_m.activity_state == "sleeping"
                if not latest_m.worn_on_wrist:
                    self.state.heart_rate_bpm = None
                elif latest_m.heart_rate_bpm is not None and not self.state.continuous_hr_enabled:
                    self.state.heart_rate_bpm = latest_m.heart_rate_bpm

            raw_13 = await self._fetch_4b_bucket(client, codec, 0x13, now - timedelta(hours=2))
            if raw_13:
                stress = parse_latest_stress_13(raw_13)
                if stress is not None:
                    self.state.stress_score = stress

            if not self.state.continuous_hr_enabled:
                raw_4c = await self._fetch_4b_bucket(client, codec, 0x4C, now - timedelta(minutes=15))
                if raw_4c:
                    try:
                        hr_1s = parse_zlib_1s_hr_4c(raw_4c)
                        # A strap that is off the wrist has no current heart rate, whatever the log still holds
                        if hr_1s and self.state.worn_on_wrist is not False:
                            sample_ts, sample_bpm = hr_1s[-1]
                            age_s = now.timestamp() - sample_ts
                            if abs(age_s) <= _HR_LOG_MAX_AGE_S:
                                self.state.heart_rate_bpm = sample_bpm
                            else:
                                _LOGGER.debug("Newest 0x4C 1s HR sample is %.0f s old; not used", age_s)
                    except Exception as err:
                        _LOGGER.debug("0x4C 1s HR decompress note: %s", err)

            # Show the live values before the slower night logs are read
            self.async_update_listeners()
            await self._poll_skin_temperature(client, codec, now)
            if night_logs:
                await self._poll_last_night(client, codec, now)
            # Last, so that a failed read of this optional log cannot hold up the others
            await self._poll_blood_oxygen(client, codec, now)
            self.async_update_listeners()
            try:
                await self._fill_history(client, codec, now)
            except (BleakError, OSError, RuntimeError, TimeoutError) as err:
                _LOGGER.debug("Filling the history stopped: %s", err or type(err).__name__)

    async def _setup_zepp_session(
        self, client: BleakClient, *, full_poll: bool = True, night_logs: bool = True
    ) -> ZeppChunkCodec:
        """Authenticate over Endpoint 0x0082 (offloading B-163 scalar math) and bind notifications."""
        assert self._auth_key is not None
        # A new link starts with nothing in flight
        self._4b_unsettled = False
        codec = ZeppChunkCodec(mtu=23, extended_flags=True)
        auth = await self.hass.async_add_executor_job(ZeppAuthSession, self._auth_key)
        auth_done = asyncio.Event()
        auth_error: BaseException | None = None
        got_telemetry = asyncio.Event()

        async def _finish_auth_step(payload: bytes) -> None:
            nonlocal auth_error
            try:
                step2 = await self.hass.async_add_executor_job(auth.handle_auth_payload, payload)
                if step2 is not None and auth.session_key is not None:
                    codec.set_session_encryption(auth.enc_seq_nr, auth.session_key)
                    await self._send_zepp(client, codec, ENDPOINT_AUTH, step2, encrypt=False)
                elif auth.authenticated:
                    self.state.authenticated = True
                    auth_done.set()
            except BaseException as exc:
                auth_error = exc
                auth_done.set()

        def _on_chunk(_: Any, raw_ba: bytearray) -> None:
            self._last_rx_mono = time.monotonic()
            try:
                raw = bytes(raw_ba)
                if not raw or raw[0] == 0x04:
                    return
                msg = codec.decode_chunk(raw)
                if msg is None:
                    return
                if msg.needs_ack:
                    ack = codec.build_ack(msg.handle, msg.last_count)
                    self.hass.async_create_task(self._safe_write_ack(client, ack))

                if msg.endpoint == ENDPOINT_AUTH:
                    self.hass.async_create_task(_finish_auth_step(msg.payload))
                elif msg.endpoint == ENDPOINT_SERVICES:
                    svcs = parse_service_directory_0000(msg.payload)
                    self.state.supported_endpoints = len(svcs)
                    self._listed_endpoints = frozenset(ep_id for ep_id, _ in svcs)
                    for ep_id, is_enc in svcs:
                        self._encrypted_eps[ep_id] = is_enc
                elif msg.endpoint == ENDPOINT_CONFIG:
                    self._on_settings_payload(msg.payload)
                elif msg.endpoint == ENDPOINT_BATTERY:
                    bat = parse_battery_0029(msg.payload)
                    self.state.battery_pct = bat.level_pct
                    self.state.is_charging = bat.is_charging
                    self.state.last_charge_pct = bat.last_charge_pct
                    got_telemetry.set()
                    self.async_update_listeners()
                elif msg.endpoint == ENDPOINT_STEPS:
                    act = parse_activity_0016(msg.payload)
                    if act is not None:
                        self.state.steps = act.steps
                        self.state.distance_m = act.distance_m
                        self.state.calories_kcal = act.calories_kcal
                        got_telemetry.set()
                        self.async_update_listeners()
                elif msg.endpoint == ENDPOINT_EXERTION_SUMMARY:
                    ex = parse_exertion_summary_0022(msg.payload)
                    if ex is not None:
                        self.state.exertion_score = ex.exertion_score
                        self.state.aerobic_exertion = ex.aerobic_exertion
                        self.state.anaerobic_exertion = ex.anaerobic_exertion
                        self.state.week_exertion_score = ex.week_score
                        if ex.resting_hr_bpm is not None:
                            self.state.resting_hr_bpm = ex.resting_hr_bpm
                        if ex.max_hr_bpm is not None:
                            self.state.max_hr_bpm = ex.max_hr_bpm
                        self.async_update_listeners()
                elif msg.endpoint == ENDPOINT_SENSOR_FETCH:
                    if (
                        len(msg.payload) >= 2
                        and msg.payload[0] == 0x10
                        and (self._4b_expected_cmd is None or msg.payload[1] == self._4b_expected_cmd)
                    ):
                        self._4b_last_hdr = msg.payload
                        self._4b_event.set()
                elif msg.endpoint == ENDPOINT_HEART_RATE:
                    asleep = parse_sleep_event_001d(msg.payload)
                    if asleep is not None:
                        self.state.is_asleep = asleep
                        self._last_sleep_push_mono = time.monotonic()
                        self.async_update_listeners()
            except Exception as err:
                _LOGGER.debug("Helio chunk callback error: %s", err)

        # Use BlueZ AcquireNotify (use_start_notify=False) on Linux so rapid back-to-back
        # 0x0005 / 0x0017 notifications stream over a dedicated socket FD instead of getting
        # coalesced by bluetoothd D-Bus PropertiesChanged("Value").
        await client.start_notify(
            UUID_CHAR_CHUNKED_READ, _on_chunk, bluez={"use_start_notify": False}
        )
        def _on_bulk_packet(_: Any, packet_ba: bytearray) -> None:
            self._last_rx_mono = time.monotonic()
            self._4b_packets.append(bytes(packet_ba))

        await client.start_notify(
            UUID_CHAR_ACTIVITY_DATA,
            _on_bulk_packet,
            bluez={"use_start_notify": False},
        )
        await self._send_zepp(client, codec, ENDPOINT_AUTH, auth.build_step1_pubkey_cmd(), encrypt=False)
        await asyncio.wait_for(auth_done.wait(), timeout=10.0)
        if auth_error is not None:
            if isinstance(auth_error, ZeppAuthError):
                raise ConfigEntryAuthFailed(str(auth_error)) from auth_error
            raise auth_error

        await self._send_zepp(client, codec, ENDPOINT_SERVICES, b"\x03", encrypt=False)
        await asyncio.sleep(0.35)
        await self._send_zepp(client, codec, ENDPOINT_FIND_DEVICE, b"\x01")
        if full_poll:
            await self._send_zepp(client, codec, ENDPOINT_BATTERY, b"\x03")
            await self._send_zepp(client, codec, ENDPOINT_STEPS, b"\x03")
            await self._send_zepp(client, codec, ENDPOINT_STEPS, b"\x05\x01")
            try:
                await asyncio.wait_for(got_telemetry.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass
            await self._refresh_strap_settings(client, codec, _SETTINGS_GROUPS)
            await self._poll_extended_zepp_metrics(client, codec, night_logs=night_logs)
        return codec

    def _on_hr_char(self, _: Any, hr_ba: bytearray) -> None:
        self._last_rx_mono = time.monotonic()
        try:
            sample = parse_ble_heart_rate_measurement(bytes(hr_ba))
            if sample.bpm is not None:
                self.state.heart_rate_bpm = sample.bpm
                # The minute's average in the strap's log need not be written into the history
                if (fill := getattr(self, "fill", None)) is not None:
                    fill.note_live(time.time())
            if sample.sensor_contact is not None:
                self.state.worn_on_wrist = sample.sensor_contact
            if sample.rr_intervals_ms:
                now_m = time.monotonic()
                for rr in sample.rr_intervals_ms:
                    self._rr_window.append((now_m, rr))
                cutoff = now_m - _RR_WINDOW_SECONDS
                while self._rr_window and self._rr_window[0][0] < cutoff:
                    self._rr_window.popleft()
                rmssd = compute_rmssd_ms([r for _, r in self._rr_window])
                if rmssd is not None:
                    self.state.hrv_rmssd_ms = rmssd
            # Use async_update_listeners() so 1 Hz pushes do NOT reset the periodic poll timer!
            self.async_update_listeners()
        except Exception as err:
            _LOGGER.debug("Helio 0x2A37 callback error: %s", err)

    async def _async_update_data(self) -> HelioStrapState:
        """Periodic sync (runs even while continuous 1 Hz HR stream is active)."""
        if self._stopping or self.paused_for_phone:
            return self.state

        if self.state.continuous_hr_enabled:
            self._ensure_stream_task()
            # If the background stream is still establishing its initial session, wait briefly
            # rather than opening a competing second BLE connection (which triggers 0x0082 0x26).
            for _ in range(48):
                if self._stopping or (self._active_client and self._active_client.is_connected):
                    break
                await asyncio.sleep(0.25)
            if self._active_client and self._active_client.is_connected:
                if self._active_codec is not None and self._auth_key is not None:
                    try:
                        await self._send_zepp(self._active_client, self._active_codec, ENDPOINT_BATTERY, b"\x03")
                        await self._send_zepp(self._active_client, self._active_codec, ENDPOINT_STEPS, b"\x03")
                        # Asked again for what was not learned when this session began
                        unanswered = [g for g in _SETTINGS_GROUPS if g not in self._settings_answered]
                        await self._refresh_strap_settings(self._active_client, self._active_codec, unanswered)
                        await self._poll_extended_zepp_metrics(self._active_client, self._active_codec)
                        self.state.last_sync = dt_util.utcnow()
                    except ConfigEntryAuthFailed:
                        raise
                    except Exception as err:
                        _LOGGER.debug("Periodic refresh on active stream failed: %s", err)
            return self.state

        ble_device = self._get_ble_device()
        if ble_device is None:
            if self.state.in_range:
                # Reported as unavailable while a live link was up, so nothing was marked then
                self._mark_out_of_range()
            return self.state

        async with self._lock:
            if self._stopping or self.paused_for_phone or (self._active_client and self._active_client.is_connected):
                return self.state
            client: BleakClient | None = None
            try:
                client = self._poll_client = await establish_connection(BleakClient, ble_device, self.state.name)
                if self.paused_for_phone:  # that was asked for while this was still connecting
                    return self.state
                self.state.in_range = True
                await self._read_device_info_once(client)
                try:
                    bat_b = await client.read_gatt_char(UUID_CHAR_BATTERY_LEVEL)
                    if bat_b:
                        self.state.battery_pct = max(0, min(100, int(bat_b[0])))
                except Exception:
                    pass

                if self._auth_key is not None:
                    await self._setup_zepp_session(client, full_poll=True)
                    self.state.last_sync = dt_util.utcnow()
                else:
                    await client.start_notify(
                        UUID_CHAR_HEART_RATE_MEAS,
                        self._on_hr_char,
                        bluez={"use_start_notify": False},
                    )
                    await asyncio.sleep(4.0)
                    self.state.last_sync = dt_util.utcnow()
            except ConfigEntryAuthFailed:
                raise
            except Exception as err:
                # A connection that the pause cut off has lost its services too. Nothing is wrong with the stored ones.
                if client is not None and is_missing_characteristic(err) and not self.paused_for_phone:
                    await async_reset_gatt_cache(client)
                _LOGGER.debug("Helio BLE poll skipped/failed (%s): %s", self.address, err)
            finally:
                self._poll_client = None
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
        return self.state

    @property
    def paused_for_phone(self) -> bool:
        """Whether Home Assistant stays away from the strap, so that the phone app can connect to it."""
        return self._end_phone_pause is not None

    async def async_pause_for_phone(self) -> None:
        """Let go of the strap, also in the middle of a read, and stay away for a while.

        The strap takes one session with its key at a time. What it logs meanwhile is read afterwards.
        """
        if self._end_phone_pause:
            self._end_phone_pause()
        self._end_phone_pause = async_call_later(self.hass, _PHONE_PAUSE_S, self.async_resume_after_phone)
        self.async_update_listeners()
        await self._stop_stream_task()
        if self.state.continuous_hr_enabled:  # does nothing, unless the pause was ended while the stream let go
            self._ensure_stream_task()
        if self._poll_client is not None:
            try:
                await self._poll_client.disconnect()
            except Exception as err:
                _LOGGER.debug("Letting go of the strap for the phone: %s", err)

    @callback
    def async_resume_after_phone(self, _now: dt.datetime | None = None) -> None:
        """The time is up, or somebody ended it. A phone that is still connected is waited for like any strap out of reach."""
        if self._end_phone_pause:
            self._end_phone_pause()
            self._end_phone_pause = None
        self.async_update_listeners()
        if self.state.continuous_hr_enabled:
            self._ensure_stream_task()
        self.hass.async_create_task(self.async_request_refresh())

    def _ensure_stream_task(self) -> None:
        if self.paused_for_phone:
            return
        if not self._stopping and (self._stream_task is None or self._stream_task.done()):
            self._stream_task = self.hass.async_create_background_task(
                self._run_continuous_stream(),
                name=f"{DOMAIN}_stream_{self.address}",
            )

    async def _stop_stream_task(self) -> None:
        task = self._stream_task
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._stream_task is task:  # not one that was started meanwhile
            self._stream_task = None

    async def _async_handle_session_error(
        self, client: BleakClient | None, err: Exception, backoff_s: float
    ) -> float:
        """Recover from a failed session and return the delay before the next attempt.

        A connection that "succeeds" but whose service table has no Zepp characteristic
        is a stale cached table on the adapter or proxy that carried it. Clear it while
        the link is still up (a proxy's own copy can only be cleared then) and retry soon.
        """
        reset, delay_s, self._missing_char_streak = plan_reconnect(
            err, backoff_s, self._missing_char_streak
        )
        if not reset or client is None:
            return delay_s
        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        carrier = connection_carrier(client) or (
            f"{info.source} (last to hear it)" if info is not None else "an unknown adapter"
        )
        cleared = await async_reset_gatt_cache(client)
        log = _LOGGER.warning if self._missing_char_streak == 1 else _LOGGER.debug
        log(
            "%s connected through %s (RSSI %s) but its service table has no Zepp characteristic "
            "(%s). Cached table cleared: %s. Reconnecting in %.0fs (attempt %d)",
            self.state.name,
            carrier,
            info.rssi if info is not None else "unknown",
            describe_services(client),
            cleared,
            delay_s,
            self._missing_char_streak,
        )
        return delay_s

    async def async_reset_bluetooth_cache(self) -> None:
        """Clear the cached service table and drop the live session; the stream then reconnects and re-reads it."""
        client = self._active_client
        if client is None or not client.is_connected:
            raise HomeAssistantError(
                "The strap has no live Bluetooth session to reset. Turn on the Continuous 1 Hz Stream "
                "switch, or wait for it to reconnect."
            )
        carrier = connection_carrier(client) or "an unknown adapter"
        cleared = await async_reset_gatt_cache(client)
        _LOGGER.info(
            "%s: cached Bluetooth service table cleared on request (connected through %s, %s, cleared: %s); reconnecting",
            self.state.name,
            carrier,
            describe_services(client),
            cleared,
        )
        try:
            await client.disconnect()
        except Exception:
            pass

    async def _run_continuous_stream(self) -> None:
        """Maintain continuous 1 Hz heart-rate, realtime steps, and instant sleep-onset push session."""
        backoff_s = 5.0
        unheard_since: float | None = None
        while self.state.continuous_hr_enabled and not self._stopping:
            ble_device = self._get_ble_device()
            if ble_device is None:
                now_m = time.monotonic()
                if unheard_since is None:
                    unheard_since = now_m
                if self.state.in_range and now_m - unheard_since >= _AWAY_AFTER_DROP_S:
                    self._mark_out_of_range()
                await asyncio.sleep(backoff_s)
                backoff_s = min(60.0, backoff_s * 2.0)
                continue
            unheard_since = None

            client: BleakClient | None = None
            disconnected = asyncio.Event()
            retry_delay_s = backoff_s
            try:
                async with self._lock:
                    if self._stopping or not self.state.continuous_hr_enabled:
                        break
                    client = await establish_connection(
                        BleakClient,
                        ble_device,
                        self.state.name,
                        disconnected_callback=lambda _c, ev=disconnected: ev.set(),
                    )
                    self._active_client = client
                    self.state.in_range = True
                    await self._read_device_info_once(client)
                    try:
                        bat_b = await client.read_gatt_char(UUID_CHAR_BATTERY_LEVEL)
                        if bat_b:
                            self.state.battery_pct = max(0, min(100, int(bat_b[0])))
                    except Exception:
                        pass

                    codec: ZeppChunkCodec | None = None
                    if self._auth_key is not None:
                        # Once a night is on show its logs wait until the next look is due, so that most
                        # reconnects bring the live stream back without reading them first. Not for the
                        # periodic refresh: links can be too short to ever reach one.
                        codec = await self._setup_zepp_session(
                            client,
                            full_poll=True,
                            night_logs=self.state.last_night is None or self._night_check_due(),
                        )
                        self._active_codec = codec

                    await client.start_notify(
                        UUID_CHAR_HEART_RATE_MEAS,
                        self._on_hr_char,
                        bluez={"use_start_notify": False},
                    )
                    if codec is not None:
                        await self._send_zepp(client, codec, ENDPOINT_HEART_RATE, b"\x04\x01")
                    backoff_s = 5.0
                    retry_delay_s = backoff_s
                    if self._missing_char_streak:
                        _LOGGER.info(
                            "%s session restored after %d attempt(s) with a stale service table",
                            self.state.name,
                            self._missing_char_streak,
                        )
                        self._missing_char_streak = 0
                    self._last_rx_mono = time.monotonic()
                    self.async_update_listeners()

                while (
                    self.state.continuous_hr_enabled
                    and not self._stopping
                    and client.is_connected
                    and not disconnected.is_set()
                ):
                    await asyncio.sleep(1.0)
                    if self._active_codec is not None and client.is_connected:
                        await self._send_zepp(client, self._active_codec, ENDPOINT_HEART_RATE, b"\x04\x02")
                        silent_s = time.monotonic() - self._last_rx_mono
                        if silent_s > self._stall_timeout_s:
                            raise BleakError(
                                f"session stalled: nothing received from the strap for {silent_s:.0f}s"
                            )
            except asyncio.CancelledError:
                if client is not None and client.is_connected and self._active_codec is not None:
                    try:
                        await self._send_zepp(client, self._active_codec, ENDPOINT_HEART_RATE, b"\x04\x00")
                    except Exception:
                        pass
                raise
            except ConfigEntryAuthFailed as auth_err:
                _LOGGER.error("Amazfit Helio Strap authentication failed: %s", auth_err)
                self.state.continuous_hr_enabled = False
                self.entry.async_start_reauth(self.hass)
                break
            except Exception as err:
                retry_delay_s = await self._async_handle_session_error(client, err, backoff_s)
                _LOGGER.debug(
                    "Continuous Helio stream reconnecting in %.0fs (%s): %s",
                    retry_delay_s,
                    self.address,
                    err,
                    exc_info=True,
                )
            finally:
                self._active_client = None
                self._active_codec = None
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass

            if self.state.continuous_hr_enabled and not self._stopping:
                await asyncio.sleep(retry_delay_s)
                backoff_s = min(60.0, backoff_s * 2.0)

    async def async_set_continuous_hr(self, enabled: bool) -> None:
        """Enable or disable live 1 Hz continuous heart-rate streaming and persist to entry options."""
        self.state.continuous_hr_enabled = enabled
        new_opts = {**self.entry.options, CONF_CONTINUOUS_HR: enabled}
        if new_opts != dict(self.entry.options):
            # Saved only: the entry is not reloaded, so the switch acts on the running coordinator
            self.hass.config_entries.async_update_entry(self.entry, options=new_opts)
        self.async_update_listeners()
        if enabled:
            self._ensure_stream_task()
        else:
            await self._stop_stream_task()

    async def _pulse_haptic_on_client(
        self, client: BleakClient, codec: ZeppChunkCodec, duration_s: float
    ) -> None:
        await self._send_zepp(client, codec, ENDPOINT_FIND_DEVICE, b"\x01")
        await asyncio.sleep(0.1)
        await self._send_zepp(client, codec, ENDPOINT_FIND_DEVICE, build_find_band_001a(True))
        try:
            await asyncio.sleep(duration_s)
        finally:
            if client.is_connected:
                try:
                    await self._send_zepp(client, codec, ENDPOINT_FIND_DEVICE, build_find_band_001a(False))
                except Exception as err:
                    _LOGGER.debug("Stop haptic cleanup note: %s", err)

    async def _async_on_strap[T](
        self, work: Callable[[BleakClient, ZeppChunkCodec], Awaitable[T]], failed: str
    ) -> T:
        """Run `work` on the strap: over the live session, or over one opened for it when none is up.

        A session of its own is closed again afterwards. `failed` begins the message when the link fails.
        """
        if self._active_client and self._active_client.is_connected and self._active_codec:
            try:
                return await work(self._active_client, self._active_codec)
            except (BleakError, OSError, RuntimeError) as err:
                raise HomeAssistantError(f"{failed}: {err or type(err).__name__}") from err

        async with self._lock:
            if self.paused_for_phone:
                raise HomeAssistantError(LEFT_TO_PHONE)
            # Re-check inside _lock in case the background stream finished connecting while we waited
            if self._active_client and self._active_client.is_connected and self._active_codec:
                try:
                    return await work(self._active_client, self._active_codec)
                except (BleakError, OSError, RuntimeError) as err:
                    raise HomeAssistantError(f"{failed}: {err or type(err).__name__}") from err

            ble_device = self._get_ble_device()
            if ble_device is None:
                raise HomeAssistantError(
                    f"Amazfit Helio Strap ({self.address}) is not currently in BLE range."
                )

            client: BleakClient | None = None
            try:
                client = await establish_connection(BleakClient, ble_device, self.state.name)
                if self.paused_for_phone:
                    raise HomeAssistantError(LEFT_TO_PHONE)
                codec = await self._setup_zepp_session(client, full_poll=False)
                return await work(client, codec)
            except ConfigEntryAuthFailed as err:
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError(str(err)) from err
            except (BleakError, OSError, RuntimeError, TimeoutError) as err:
                if client is not None and is_missing_characteristic(err):
                    await async_reset_gatt_cache(client)
                raise HomeAssistantError(f"{failed}: {err or type(err).__name__}") from err
            finally:
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass

    async def async_vibrate_wrist(self, duration_s: float = 2.5) -> None:
        """Send an encrypted wrist haptic vibration pulse (Endpoint 0x001A) to the strap."""
        if self._auth_key is None:
            raise HomeAssistantError(
                "A 16-byte local Bluetooth auth_key is required for wrist haptic alerts."
            )
        await self._async_on_strap(
            lambda client, codec: self._pulse_haptic_on_client(client, codec, duration_s),
            "Wrist haptic command failed",
        )

    @callback
    def _on_settings_payload(self, payload: bytes) -> None:
        """Hand an answer on the settings endpoint to the request that is waiting, if it is its own."""
        waiter = self._settings_waiter
        if waiter is not None and not waiter[1].done() and waiter[0](payload):
            waiter[1].set_result(payload)

    async def _settings_request(
        self, client: BleakClient, codec: ZeppChunkCodec, request: bytes, is_answer: Callable[[bytes], bool]
    ) -> bytes | None:
        """Send one request on the settings endpoint and return the strap's answer to it. None if none came.

        Requests take turns. What arrives while none waits, or is not its answer, is dropped.
        """
        async with self._settings_lock:
            answer: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
            self._settings_waiter = (is_answer, answer)
            try:
                await self._send_zepp(client, codec, ENDPOINT_CONFIG, request)
                deadline = time.monotonic() + _SETTINGS_ANSWER_TIMEOUT_S
                while not answer.done():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not client.is_connected:
                        return None
                    await asyncio.wait({answer}, timeout=min(1.0, remaining))
                return answer.result()
            finally:
                self._settings_waiter = None

    async def _lists_settings(self, client: BleakClient) -> bool:
        """Whether the strap's service directory has the settings endpoint. Waits a moment for the first directory."""
        deadline = time.monotonic() + _DIRECTORY_TIMEOUT_S
        while not self._listed_endpoints and client.is_connected and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return ENDPOINT_CONFIG in self._listed_endpoints

    async def _read_settings(
        self, client: BleakClient, codec: ZeppChunkCodec, number: int, codes: Sequence[int] = ()
    ) -> ZeppSettingsGroup | None:
        """Read some settings of a group, or without codes all of them, those with the values they may take.

        None if the strap gave no answer. One that has no such group, or answers something else,
        gives a group without settings.
        """
        whole = not codes
        reply = await self._settings_request(
            client,
            codec,
            build_config_read_000a(number, codes, with_constraints=whole),
            _is_settings_of(number, codes, whole),
        )
        if reply is None:
            _LOGGER.debug("No answer to the read of the strap's settings group 0x%02X", number)
            return None
        group = parse_config_response_000a(reply)
        if group is None or group.group != number:
            _LOGGER.debug("No settings of group 0x%02X in the strap's answer %s", number, reply.hex())
            return ZeppSettingsGroup(number, 0, whole, 0, ())
        self._settings_versions = {**self._settings_versions, number: group.version}
        return group

    async def _refresh_strap_settings(
        self, client: BleakClient, codec: ZeppChunkCodec, numbers: Sequence[int]
    ) -> None:
        """Read these groups as one step of a session: one request each. If it fails, the session carries on.

        A strap whose service directory has no settings endpoint is not asked. One that gives no
        answer keeps what it said last. A group that is not answered for, or refused, a few times in a
        row is only asked for now and then.
        """
        if ENDPOINT_CONFIG not in self._listed_endpoints:
            return
        try:
            for number in numbers:
                misses, last = self._settings_misses.get(number, (0, 0.0))
                if misses >= _SETTINGS_MAX_MISSES and time.monotonic() - last < _SETTINGS_RETRY_S:
                    continue
                group = await self._read_settings(client, codec, number)
                if group is None:
                    if client.is_connected:  # otherwise it could not have answered
                        self._settings_misses = {**self._settings_misses, number: (misses + 1, time.monotonic())}
                    return
                if group.announced:
                    self._settings_misses = {n: m for n, m in self._settings_misses.items() if n != number}
                    self._settings_answered |= {number}
                else:
                    # Refused, or no such group: the live stream asks again, but not at every poll
                    self._settings_misses = {**self._settings_misses, number: (misses + 1, time.monotonic())}
                found = {setting.code: setting for setting in group.settings}
                missing = [code for g, code in WRITABLE_SETTINGS if g == number and code not in found]
                if group.undecoded and missing:
                    # A setting of a type that is not known stands before them: asked for by code
                    more = await self._read_settings(client, codec, number, missing)
                    found |= {setting.code: setting for setting in more.settings} if more is not None else {}
                self._keep_settings(number, {code: found.get(code) for g, code in WRITABLE_SETTINGS if g == number})
        except (BleakError, OSError, RuntimeError) as err:
            _LOGGER.debug("Reading the strap's settings failed: %s", err or type(err).__name__)

    @callback
    def _keep_settings(self, number: int, found: Mapping[int, ZeppSetting | None]) -> None:
        """Show what the strap said of these settings; None for one it does not have, or that is not known now."""
        settings = dict(self.state.strap_settings)
        for code, setting in found.items():
            known = settings.pop((number, code), None)
            if setting is None or setting.type != WRITABLE_SETTINGS.get((number, code)):
                continue
            if setting.allowed is None and known is not None:
                # Read without the values it may take, which are known already
                setting = replace(setting, allowed=known.allowed)
            settings[number, code] = setting
        if settings != self.state.strap_settings:
            self.state.strap_settings = settings
            self.async_update_listeners()

    @callback
    def _forget_setting(self, number: int, code: int) -> None:
        """What the strap holds here is not known any more. The live stream asks for the group again."""
        self._settings_answered -= {number}
        self._keep_settings(number, {code: None})

    async def _read_one_setting(
        self, client: BleakClient, codec: ZeppChunkCodec, number: int, code: int
    ) -> ZeppSetting | None:
        """Ask the strap for one setting and show what it says. None if it did not say."""
        group = await self._read_settings(client, codec, number, (code,))
        if group is None:
            return None
        self._keep_settings(number, {code: group.get(code)})
        return self.state.strap_settings.get((number, code))

    async def async_change_setting(
        self, number: int, code: int, value: bool | int | tuple[int, ...], name: str
    ) -> None:
        """Change one of the strap's settings, and check that the strap took it. `name` is for the messages."""
        if self._auth_key is None:
            raise HomeAssistantError("The strap's settings need the strap's key (auth_key).")
        await self._async_on_strap(
            lambda client, codec: self._write_setting(client, codec, number, code, value, name),
            f"Changing {name} failed",
        )

    async def _write_setting(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        number: int,
        code: int,
        value: bool | int | tuple[int, ...],
        name: str,
    ) -> None:
        """Read the setting, write it with the group version of that answer, and read it again."""
        async with self._settings_change_lock:
            current = None
            if await self._lists_settings(client):
                current = await self._read_one_setting(client, codec, number, code)
            if current is None:
                raise HomeAssistantError(f"The strap did not report its setting for {name}, so nothing was changed.")
            if current.value == value:
                return
            if current.type in (CONFIG_TYPE_BYTE, CONFIG_TYPE_BYTE_LIST):
                wanted = value if isinstance(value, tuple) else (value,)
                if current.allowed is None or not set(wanted) <= set(current.allowed):
                    raise HomeAssistantError(f"The strap does not list this value for {name}, so nothing was changed.")
            request = build_config_write_000a(
                number, self._settings_versions[number], [(code, current.type, value)]
            )
            reply = await self._settings_request(client, codec, request, _is_answer_of_kind(CONFIG_CMD_WRITE_REPLY))
            accepted = parse_config_ack_000a(reply) if reply is not None else None
            if reply is None or accepted is None:
                # It may have been taken all the same: what the strap holds now is not known
                self._forget_setting(number, code)
                raise HomeAssistantError(f"The strap did not acknowledge the change to {name}.")
            if not accepted:
                raise HomeAssistantError(
                    f"The strap did not accept the change to {name} (it answered {reply.hex(' ')})."
                )
            confirmed = await self._read_one_setting(client, codec, number, code)
            if confirmed is not None and confirmed.value != value:
                # A late answer to an earlier read would say the same: asked once more
                confirmed = await self._read_one_setting(client, codec, number, code)
            if confirmed is None:
                # Written, but what the strap holds now is not known
                self._forget_setting(number, code)
                raise HomeAssistantError(f"The strap acknowledged the change, but {name} could not be read back.")
            if confirmed.value != value:
                raise HomeAssistantError(f"The strap acknowledged the change, but kept its old setting for {name}.")

    async def async_read_strap_settings(self) -> dict[str, Any]:
        """Protocol-research helper: every group of settings the strap lists, as it answers them. It only reads."""
        if self._auth_key is None:
            raise HomeAssistantError("The strap's settings need the strap's key (auth_key).")
        return await self._async_on_strap(self._read_all_settings, "Reading the strap's settings failed")

    async def _read_all_settings(self, client: BleakClient, codec: ZeppChunkCodec) -> dict[str, Any]:
        """Ask for the groups, then read each one whole, without constraints and with them."""
        if not await self._lists_settings(client):
            raise HomeAssistantError("The strap's service directory lists no settings endpoint (0x000A).")
        listed = await self._settings_request(
            client, codec, build_config_capabilities_000a(), _is_answer_of_kind(CONFIG_CMD_CAPABILITIES_REPLY)
        )
        numbers = parse_config_capabilities_000a(listed) if listed is not None else None
        if listed is None or numbers is None:
            raise HomeAssistantError("The strap did not list its groups of settings.")
        groups: list[dict[str, Any]] = []
        for number in numbers:
            answers = [
                await self._settings_request(
                    client,
                    codec,
                    build_config_read_000a(number, with_constraints=with_constraints),
                    _is_settings_of(number, (), with_constraints),
                )
                for with_constraints in (False, True)
            ]
            groups.append(_describe_settings_group(number, *answers))
        return {
            "note": _SETTINGS_ARE_PERSONAL,
            "firmware": self.state.fw_version,
            "groups_hex": listed.hex(),
            "groups": groups,
        }
