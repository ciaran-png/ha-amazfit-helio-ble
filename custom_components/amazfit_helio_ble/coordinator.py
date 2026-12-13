"""Bluetooth coordinator for Amazfit Helio Strap (Model A2445)."""
from __future__ import annotations

import asyncio
from collections import deque
import datetime as dt
from datetime import timedelta
import logging
import struct
import time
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
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AUTH_KEY,
    CONF_CONTINUOUS_HR,
    CONF_POLL_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    UUID_CHAR_FW_REV,
    UUID_CHAR_HW_REV,
)
from .models import HelioStrapState
from .protocol import (
    ENDPOINT_AUTH,
    ENDPOINT_BATTERY,
    ENDPOINT_EXERTION_SUMMARY,
    ENDPOINT_FIND_DEVICE,
    ENDPOINT_HEART_RATE,
    ENDPOINT_SENSOR_FETCH,
    ENDPOINT_SERVICES,
    ENDPOINT_STEPS,
    HELIO_DEFAULT_NAME,
    HUAMI_COMPANY_ID,
    UUID_CHAR_ACTIVITY_DATA,
    UUID_CHAR_BATTERY_LEVEL,
    UUID_CHAR_CHUNKED_READ,
    UUID_CHAR_CHUNKED_WRITE,
    UUID_CHAR_HEART_RATE_MEAS,
    UUID_SVC_HUAMI_FEE0,
    ZeppAuthError,
    ZeppAuthSession,
    ZeppChunkCodec,
    build_find_band_001a,
    compute_rmssd_ms,
    parse_activity_0016,
    parse_auth_key_hex,
    parse_battery_0029,
    parse_ble_heart_rate_measurement,
    parse_exertion_summary_0022,
    parse_latest_stress_13,
    parse_minute_records_01,
    parse_service_directory_0000,
    parse_sleep_event_001d,
    parse_zlib_1s_hr_4c,
)

_LOGGER = logging.getLogger(__name__)

_RR_WINDOW_SECONDS = 120.0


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

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.address: str = entry.data["address"].upper()
        raw_key = str(entry.options.get(CONF_AUTH_KEY, entry.data.get(CONF_AUTH_KEY, ""))).strip()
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
        self._unsub_adv: CALLBACK_TYPE | None = None
        self._unsub_unavail: CALLBACK_TYPE | None = None
        self._stream_task: asyncio.Task[None] | None = None
        self._active_client: BleakClient | None = None
        self._active_codec: ZeppChunkCodec | None = None
        self._stopping: bool = False
        self._internal_options_save: bool = False

        self._4b_expected_cmd: int | None = None
        self._4b_event = asyncio.Event()
        self._4b_last_hdr: bytes = b""
        self._4b_packets: list[bytes] = []

        self._rr_window: deque[tuple[float, float]] = deque()
        self._last_sleep_push_mono: float = 0.0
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

    def consume_internal_options_save(self) -> bool:
        if self._internal_options_save:
            self._internal_options_save = False
            return True
        return False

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
        if self._active_client is not None and self._active_client.is_connected:
            return
        self.state.in_range = False
        self.state.heart_rate_bpm = None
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
                    await client.write_gatt_char(UUID_CHAR_CHUNKED_READ, ack_bytes, response=False)
        except (BleakError, OSError, RuntimeError) as err:
            _LOGGER.debug("Ignored chunk ACK write after disconnect: %s", err)

    async def _send_zepp(
        self,
        client: BleakClient,
        codec: ZeppChunkCodec,
        endpoint: int,
        payload: bytes,
        encrypt: bool | None = None,
    ) -> None:
        use_enc = self._encrypted_eps.get(endpoint, False) if encrypt is None else encrypt
        async with self._write_lock:
            for chunk in codec.encode_message(endpoint, payload, encrypt=use_enc):
                await client.write_gatt_char(UUID_CHAR_CHUNKED_WRITE, chunk, response=False)

    async def _fetch_4b_bucket(
        self, client: BleakClient, codec: ZeppChunkCodec, dtype: int, since: dt.datetime
    ) -> bytes:
        """Non-destructively read & CRC-verify a 0x004B telemetry bucket (closes with 0x03 0x00)."""
        self._4b_packets.clear()
        self._4b_expected_cmd = 0x01
        self._4b_event.clear()
        await self._send_zepp(
            client, codec, ENDPOINT_SENSOR_FETCH, bytes([0x01, dtype]) + _build_4b_ts(since), encrypt=False
        )
        try:
            await asyncio.wait_for(self._4b_event.wait(), timeout=2.5)
        except asyncio.TimeoutError:
            self._4b_expected_cmd = None
            return b""
        self._4b_expected_cmd = None
        hdr = self._4b_last_hdr
        if len(hdr) < 7 or hdr[0] != 0x10 or hdr[1] != 0x01 or hdr[2] != 0x01:
            return b""

        declared_units = struct.unpack_from("<I", hdr, 3)[0]
        body = b""
        if declared_units > 0:
            self._4b_packets.clear()
            self._4b_expected_cmd = 0x02
            self._4b_event.clear()
            await self._send_zepp(client, codec, ENDPOINT_SENSOR_FETCH, b"\x02", encrypt=False)
            done_hdr: bytes | None = None
            try:
                await asyncio.wait_for(self._4b_event.wait(), timeout=4.5)
                done_hdr = self._4b_last_hdr
            except asyncio.TimeoutError:
                done_hdr = None
            finally:
                self._4b_expected_cmd = None

            if done_hdr is not None and len(done_hdr) >= 7 and done_hdr[:3] == b"\x10\x02\x01":
                # Allow separate GATT notify socket/proxy pipes on 00000005 to finish draining
                await asyncio.sleep(0.05)
                expected_crc = struct.unpack_from("<I", done_hdr, 3)[0]
                assembled = bytearray()
                seq_ok = True
                expected_seq = 0
                prev_pkt: bytes | None = None
                for pkt in self._4b_packets:
                    if not pkt:
                        seq_ok = False
                        break
                    if prev_pkt is not None and pkt == prev_pkt:
                        continue
                    prev_pkt = pkt
                    if pkt[0] != (expected_seq & 0xFF):
                        seq_ok = False
                        break
                    expected_seq += 1
                    assembled.extend(pkt[1:])
                if seq_ok and expected_seq > 0:
                    raw_stream = bytes(assembled)
                    actual_crc = zlib.crc32(raw_stream) & 0xFFFFFFFF
                    if actual_crc == expected_crc:
                        body = raw_stream
                    else:
                        _LOGGER.debug(
                            "0x4B dtype=0x%02X CRC mismatch (expected 0x%08X, got 0x%08X, bytes=%d); discarding",
                            dtype,
                            expected_crc,
                            actual_crc,
                            len(raw_stream),
                        )
                else:
                    _LOGGER.debug(
                        "0x4B dtype=0x%02X sequence mismatch (units=%d, pkts=%d, seqs=%s); discarding",
                        dtype,
                        declared_units,
                        len(self._4b_packets),
                        [p[0] for p in self._4b_packets[:12] if p],
                    )

        self._4b_expected_cmd = 0x03
        self._4b_event.clear()
        await self._send_zepp(client, codec, ENDPOINT_SENSOR_FETCH, b"\x03\x00", encrypt=False)
        try:
            await asyncio.wait_for(self._4b_event.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
        finally:
            self._4b_expected_cmd = None
        return body

    async def _poll_extended_zepp_metrics(self, client: BleakClient, codec: ZeppChunkCodec) -> None:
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

            raw_01 = await self._fetch_4b_bucket(client, codec, 0x01, now - timedelta(minutes=30))
            if raw_01:
                mins = parse_minute_records_01(raw_01)
                if mins:
                    latest_m = mins[-1]
                    self.state.worn_on_wrist = latest_m.worn_on_wrist
                    self.state.activity_state = latest_m.activity_state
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
                        if hr_1s:
                            self.state.heart_rate_bpm = hr_1s[-1][1]
                    except Exception as err:
                        _LOGGER.debug("0x4C 1s HR decompress note: %s", err)

            self.async_update_listeners()

    async def _setup_zepp_session(
        self, client: BleakClient, *, full_poll: bool = True
    ) -> ZeppChunkCodec:
        """Authenticate over Endpoint 0x0082 (offloading B-163 scalar math) and bind notifications."""
        assert self._auth_key is not None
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
                    for ep_id, is_enc in svcs:
                        self._encrypted_eps[ep_id] = is_enc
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
        await client.start_notify(
            UUID_CHAR_ACTIVITY_DATA,
            lambda _, b: self._4b_packets.append(bytes(b)),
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
            await self._poll_extended_zepp_metrics(client, codec)
        return codec

    def _on_hr_char(self, _: Any, hr_ba: bytearray) -> None:
        try:
            sample = parse_ble_heart_rate_measurement(bytes(hr_ba))
            if sample.bpm is not None:
                self.state.heart_rate_bpm = sample.bpm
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
        if self._stopping:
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
                        await self._poll_extended_zepp_metrics(self._active_client, self._active_codec)
                    except ConfigEntryAuthFailed:
                        raise
                    except Exception as err:
                        _LOGGER.debug("Periodic refresh on active stream failed: %s", err)
            return self.state

        ble_device = self._get_ble_device()
        if ble_device is None:
            return self.state

        async with self._lock:
            if self._stopping or (self._active_client and self._active_client.is_connected):
                return self.state
            client: BleakClient | None = None
            try:
                client = await establish_connection(BleakClient, ble_device, self.state.name)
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
                else:
                    await client.start_notify(
                        UUID_CHAR_HEART_RATE_MEAS,
                        self._on_hr_char,
                        bluez={"use_start_notify": False},
                    )
                    await asyncio.sleep(4.0)
            except ConfigEntryAuthFailed:
                raise
            except Exception as err:
                _LOGGER.debug("Helio BLE poll skipped/failed (%s): %s", self.address, err)
            finally:
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
        return self.state

    def _ensure_stream_task(self) -> None:
        if not self._stopping and (self._stream_task is None or self._stream_task.done()):
            self._stream_task = self.hass.async_create_background_task(
                self._run_continuous_stream(),
                name=f"{DOMAIN}_stream_{self.address}",
            )

    async def _stop_stream_task(self) -> None:
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
        self._stream_task = None

    async def _run_continuous_stream(self) -> None:
        """Maintain continuous 1 Hz heart-rate, realtime steps, and instant sleep-onset push session."""
        backoff_s = 5.0
        while self.state.continuous_hr_enabled and not self._stopping:
            ble_device = self._get_ble_device()
            if ble_device is None:
                await asyncio.sleep(backoff_s)
                backoff_s = min(60.0, backoff_s * 2.0)
                continue

            client: BleakClient | None = None
            disconnected = asyncio.Event()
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
                        codec = await self._setup_zepp_session(client, full_poll=True)
                        self._active_codec = codec

                    await client.start_notify(
                        UUID_CHAR_HEART_RATE_MEAS,
                        self._on_hr_char,
                        bluez={"use_start_notify": False},
                    )
                    if codec is not None:
                        await self._send_zepp(client, codec, ENDPOINT_HEART_RATE, b"\x04\x01")
                    backoff_s = 5.0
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
                _LOGGER.debug("Continuous Helio stream reconnecting in %.0fs (%s): %s", backoff_s, self.address, err)
            finally:
                self._active_client = None
                self._active_codec = None
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass

            if self.state.continuous_hr_enabled and not self._stopping:
                await asyncio.sleep(backoff_s)
                backoff_s = min(60.0, backoff_s * 2.0)

    async def async_set_continuous_hr(self, enabled: bool) -> None:
        """Enable or disable live 1 Hz continuous heart-rate streaming and persist to entry options."""
        self.state.continuous_hr_enabled = enabled
        new_opts = {**self.entry.options, CONF_CONTINUOUS_HR: enabled}
        if new_opts != dict(self.entry.options):
            self._internal_options_save = True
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

    async def async_vibrate_wrist(self, duration_s: float = 2.5) -> None:
        """Send an encrypted wrist haptic vibration pulse (Endpoint 0x001A) to the strap."""
        if self._auth_key is None:
            raise HomeAssistantError(
                "A 16-byte local Bluetooth auth_key is required for wrist haptic alerts."
            )

        if self._active_client and self._active_client.is_connected and self._active_codec:
            try:
                await self._pulse_haptic_on_client(self._active_client, self._active_codec, duration_s)
            except (BleakError, OSError, RuntimeError) as err:
                raise HomeAssistantError(f"Wrist haptic command failed: {err}") from err
            return

        async with self._lock:
            # Re-check inside _lock in case the background stream finished connecting while we waited
            if self._active_client and self._active_client.is_connected and self._active_codec:
                try:
                    await self._pulse_haptic_on_client(self._active_client, self._active_codec, duration_s)
                except (BleakError, OSError, RuntimeError) as err:
                    raise HomeAssistantError(f"Wrist haptic command failed: {err}") from err
                return

            ble_device = self._get_ble_device()
            if ble_device is None:
                raise HomeAssistantError(
                    f"Amazfit Helio Strap ({self.address}) is not currently in BLE range."
                )

            client: BleakClient | None = None
            try:
                client = await establish_connection(BleakClient, ble_device, self.state.name)
                codec = await self._setup_zepp_session(client, full_poll=False)
                await self._pulse_haptic_on_client(client, codec, duration_s)
            except ConfigEntryAuthFailed as err:
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError(str(err)) from err
            except (BleakError, OSError, RuntimeError, TimeoutError) as err:
                raise HomeAssistantError(f"Wrist haptic command failed: {err or type(err).__name__}") from err
            finally:
                if client is not None and client.is_connected:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
