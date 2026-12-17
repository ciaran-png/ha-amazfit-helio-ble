"""One-time check that a key opens the strap, used by setup before anything is saved."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from bleak import BleakClient
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .protocol import (
    ENDPOINT_AUTH,
    UUID_CHAR_CHUNKED_READ,
    UUID_CHAR_CHUNKED_WRITE,
    ZeppAuthError,
    ZeppAuthSession,
    ZeppChunkCodec,
)

_LOGGER = logging.getLogger(__name__)

KeyCheckResult = Literal["ok", "rejected", "unreachable"]
KEY_CHECK_TIMEOUT_S = 45.0
_AUTH_REPLY_TIMEOUT_S = 10.0


async def async_check_auth_key(hass: HomeAssistant, address: str, key: bytes) -> KeyCheckResult:
    """Connect, run the key exchange, disconnect. Never raises."""
    try:
        return await asyncio.wait_for(_check(hass, address, key), timeout=KEY_CHECK_TIMEOUT_S)
    except TimeoutError:
        return "unreachable"
    except Exception as err:  # noqa: BLE001 - every failure is reported as a result code
        _LOGGER.debug("Key check could not finish: %s", type(err).__name__)
        return "unreachable"


async def _check(hass: HomeAssistant, address: str, key: bytes) -> KeyCheckResult:
    ble_device = bluetooth.async_ble_device_from_address(hass, address.upper(), connectable=True)
    if ble_device is None:
        return "unreachable"
    auth = await hass.async_add_executor_job(ZeppAuthSession, key)
    codec = ZeppChunkCodec(mtu=23, extended_flags=True)
    done = asyncio.Event()
    outcome: dict[str, Any] = {}
    client: BleakClient | None = None

    async def _send(payload: bytes) -> None:
        assert client is not None
        for chunk in codec.encode_message(ENDPOINT_AUTH, payload, encrypt=False):
            await asyncio.wait_for(
                client.write_gatt_char(UUID_CHAR_CHUNKED_WRITE, chunk, response=False), timeout=10.0
            )

    async def _on_auth(payload: bytes) -> None:
        try:
            step2 = await hass.async_add_executor_job(auth.handle_auth_payload, payload)
            if step2 is not None and auth.session_key is not None:
                codec.set_session_encryption(auth.enc_seq_nr, auth.session_key)
                await _send(step2)
            elif auth.authenticated:
                outcome["result"] = "ok"
                done.set()
        except ZeppAuthError:
            outcome["result"] = "rejected"
            done.set()
        except Exception:  # noqa: BLE001
            outcome["result"] = "unreachable"
            done.set()

    def _on_chunk(_: Any, raw_ba: bytearray) -> None:
        raw = bytes(raw_ba)
        if not raw or raw[0] == 0x04:
            return
        try:
            msg = codec.decode_chunk(raw)
        except Exception:  # noqa: BLE001
            return
        if msg is not None and msg.endpoint == ENDPOINT_AUTH:
            hass.async_create_task(_on_auth(msg.payload))

    try:
        client = await establish_connection(BleakClient, ble_device, "Amazfit Helio Strap")
        await client.start_notify(UUID_CHAR_CHUNKED_READ, _on_chunk, bluez={"use_start_notify": False})
        await _send(auth.build_step1_pubkey_cmd())
        try:
            await asyncio.wait_for(done.wait(), timeout=_AUTH_REPLY_TIMEOUT_S)
        except TimeoutError:
            return "unreachable"
        return outcome.get("result", "unreachable")
    finally:
        if client is not None and client.is_connected:
            try:
                await client.disconnect()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Disconnect after key check failed: %s", type(err).__name__)
