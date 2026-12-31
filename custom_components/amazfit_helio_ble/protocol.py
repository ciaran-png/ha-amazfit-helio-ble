"""BLE wire protocol and cryptography for the Amazfit Helio Strap (Model A2445, Zepp OS).

Independent Python implementation derived from live BLE traffic on user-owned A2445 hardware
and publicly documented Zepp OS / Huami protocol research (Gadgetbridge, huami-token).

Implements:
  1. Standard Bluetooth Heart Rate Measurement (0x180D / 0x2A37) parser including 8/16-bit BPM,
     sensor contact bits, energy expended, and 1/1024 s RR-intervals.
  2. NIST B-163 (sect163r2) binary-field Elliptic Curve Diffie-Hellman over GF(2^163) with
     reduction polynomial f(x) = x^163 + x^7 + x^6 + x^3 + 1 (24-byte LE scalar, 48-byte LE point).
  3. Zepp OS / Huami 2021 extended chunked transport codec over GATT characteristics
     00000016-0000-3512-2118-0009af100700 (write) and 00000017-0000-3512-2118-0009af100700 (notify),
     including per-handle XOR AES-128-ECB payload encryption + 32-bit sequence + IEEE CRC-32.
  4. Endpoint codecs:
     - 0x0000: Service directory discovery
     - 0x000A: The strap's settings: reading a group of them, and changing one
     - 0x0016: 32-bit steps, distance (m), and active calories (kcal)
     - 0x001A: Silent wrist haptic vibration control
     - 0x001D: Heart rate control & real-time sleep/wake state push (0x06 0x01 asleep, 0x06 0x00 awake)
     - 0x0022: 105-byte daily exertion load & resting/max heart-rate baseline
     - 0x0029: 21-byte battery state & last-charge telemetry
     - 0x004B: Non-destructive ring-buffer sensor streams (0x01 per-minute wear/sleep/intensity, 0x13 stress,
               0x4C zlib 1s HR)
     - 0x0082: ECDH B-163 + 16-byte auth_key mutual session establishment
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import datetime as dt
import logging
import math
import os
import struct
import zlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# BLE Identifiers (Amazfit Helio Strap — Model A2445, FCC ID: 2AC8UA2445)
# ---------------------------------------------------------------------------
HUAMI_COMPANY_ID = 0x0157          # Anhui Huami Information Technology Co., Ltd.
HUAMI_COMPANY_ID_BE = 0x5701       # Byte-swapped fallback check
HELIO_DEFAULT_NAME = "Amazfit Helio Strap"
HELIO_MFG_PREFIX = bytes([0x02, 0x02, 0x02, 0x01])

UUID_SVC_HUAMI_FEE0 = "0000fee0-0000-1000-8000-00805f9b34fb"
UUID_SVC_HUAMI_FEE1 = "0000fee1-0000-1000-8000-00805f9b34fb"
UUID_SVC_HEART_RATE = "0000180d-0000-1000-8000-00805f9b34fb"
UUID_SVC_BATTERY = "0000180f-0000-1000-8000-00805f9b34fb"
UUID_SVC_DEVICE_INFO = "0000180a-0000-1000-8000-00805f9b34fb"
UUID_SVC_IMMEDIATE_ALERT = "00001802-0000-1000-8000-00805f9b34fb"
UUID_SVC_HUAMI_DFU = "00001530-0000-3512-2118-0009af100700"

UUID_CHAR_HEART_RATE_MEAS = "00002a37-0000-1000-8000-00805f9b34fb"
UUID_CHAR_BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"
UUID_CHAR_ALERT_LEVEL = "00002a06-0000-1000-8000-00805f9b34fb"

UUID_CHAR_ACTIVITY_CTRL = "00000004-0000-3512-2118-0009af100700"
UUID_CHAR_ACTIVITY_DATA = "00000005-0000-3512-2118-0009af100700"
UUID_CHAR_LEGACY_BATTERY = "00000006-0000-3512-2118-0009af100700"
UUID_CHAR_LEGACY_STEPS = "00000007-0000-3512-2118-0009af100700"
UUID_CHAR_LEGACY_AUTH = "00000009-0000-3512-2118-0009af100700"
UUID_CHAR_CHUNKED_WRITE = "00000016-0000-3512-2118-0009af100700"
UUID_CHAR_CHUNKED_READ = "00000017-0000-3512-2118-0009af100700"

# Zepp OS multiplexed endpoints
ENDPOINT_SERVICES = 0x0000
ENDPOINT_CONFIG = 0x000A
ENDPOINT_STEPS = 0x0016
ENDPOINT_FIND_DEVICE = 0x001A
ENDPOINT_HEART_RATE = 0x001D
ENDPOINT_EXERTION_SUMMARY = 0x0022
ENDPOINT_BATTERY = 0x0029
ENDPOINT_SENSOR_FETCH = 0x004B
ENDPOINT_AUTH = 0x0082

KNOWN_ENDPOINT_NAMES: dict[int, str] = {
    0x0000: "services_directory",
    0x000A: "strap_settings",
    0x0016: "steps_distance_calories",
    0x001A: "find_device_haptic",
    0x001D: "heart_rate_and_sleep_events",
    0x0022: "daily_exertion_summary",
    0x0029: "battery_telemetry",
    0x004B: "sensor_ring_buffer_fetch",
    0x0082: "auth_ecdh_b163",
}

ACTIVITY_STATE_OPTIONS: tuple[str, ...] = (
    "charging_off_wrist",
    "unworn",
    "resting_awake",
    "active",
    "sleeping",
    "unknown",
)

MAX_CHUNKED_MESSAGE_BYTES = 65536
MAX_ZLIB_DECOMPRESSED_BYTES = 262144


# ---------------------------------------------------------------------------
# 1. AES-128-ECB Primitive (used by Zepp OS wire framing)
# ---------------------------------------------------------------------------
def aes128_ecb_encrypt(plaintext: bytes, key16: bytes) -> bytes:
    if len(key16) != 16:
        raise ValueError(f"AES-128 key must be 16 bytes, got {len(key16)}")
    if len(plaintext) % 16 != 0:
        raise ValueError(f"AES-ECB input must be a multiple of 16 bytes, got {len(plaintext)}")
    enc = Cipher(algorithms.AES(key16), modes.ECB()).encryptor()
    return enc.update(plaintext) + enc.finalize()


def aes128_ecb_decrypt(ciphertext: bytes, key16: bytes) -> bytes:
    if len(key16) != 16:
        raise ValueError(f"AES-128 key must be 16 bytes, got {len(key16)}")
    if len(ciphertext) % 16 != 0:
        raise ValueError(f"AES-ECB input must be a multiple of 16 bytes, got {len(ciphertext)}")
    dec = Cipher(algorithms.AES(key16), modes.ECB()).decryptor()
    return dec.update(ciphertext) + dec.finalize()


# ---------------------------------------------------------------------------
# 2. Pure-Python NIST B-163 (sect163r2) Binary Elliptic Curve over GF(2^163)
#    Curve: y^2 + x*y = x^3 + x^2 + b   over GF(2)[x] / (x^163 + x^7 + x^6 + x^3 + 1)
#    Note: pure-Python double-and-add for ephemeral BLE session establishment (not constant-time).
# ---------------------------------------------------------------------------
B163_POLY = (1 << 163) | (1 << 7) | (1 << 6) | (1 << 3) | 1
B163_MASK = (1 << 163) - 1
B163_B = 0x000000020A601907B8C953CA1481EB10512F78744A3205FD
B163_GX = 0x00000003F0EBA16286A2D57EA0991168D4994637E8343E36
B163_GY = 0x00000000D51FBC6C71A0094FA2CDD545B11C5C0C797324F1
B163_ORDER = 0x000000040000000000000000000292FE77E70C12A4234C33


def gf2_reduce(a: int) -> int:
    if a < 0:
        raise ValueError("GF(2^163) element cannot be negative")
    while a.bit_length() > 163:
        shift = a.bit_length() - 164
        a ^= B163_POLY << shift
    return a


def gf2_mul(a: int, b: int) -> int:
    a = gf2_reduce(a)
    b = gf2_reduce(b)
    res = 0
    while b:
        if b & 1:
            res ^= a
        b >>= 1
        a <<= 1
        if a & (1 << 163):
            a ^= B163_POLY
    return res


def gf2_sq(a: int) -> int:
    return gf2_mul(a, a)


def gf2_inv(a: int) -> int:
    u = gf2_reduce(a)
    if u == 0:
        raise ZeroDivisionError("Cannot invert 0 in GF(2^163)")
    v = B163_POLY
    g1, g2 = 1, 0
    while u != 1:
        j = u.bit_length() - v.bit_length()
        if j < 0:
            u, v = v, u
            g1, g2 = g2, g1
            j = -j
        u ^= v << j
        g1 ^= g2 << j
    return gf2_reduce(g1)


def b163_is_on_curve(pt: tuple[int, int] | None) -> bool:
    if pt is None:
        return True
    x, y = pt
    if x < 0 or y < 0 or (x >> 163) != 0 or (y >> 163) != 0:
        return False
    lhs = gf2_sq(y) ^ gf2_mul(x, y)
    rhs = gf2_mul(gf2_sq(x), x) ^ gf2_sq(x) ^ B163_B
    return lhs == rhs


def b163_point_add(p: tuple[int, int] | None, q: tuple[int, int] | None) -> tuple[int, int] | None:
    if p is None:
        return q
    if q is None:
        return p
    x1, y1 = p
    x2, y2 = q
    if x1 == x2:
        if y1 != y2 or x1 == 0:
            return None
        s = x1 ^ gf2_mul(y1, gf2_inv(x1))
        x3 = gf2_sq(s) ^ s ^ 1
        y3 = gf2_sq(x1) ^ gf2_mul(s ^ 1, x3)
        return (x3, y3)
    s = gf2_mul(y1 ^ y2, gf2_inv(x1 ^ x2))
    x3 = gf2_sq(s) ^ s ^ x1 ^ x2 ^ 1
    y3 = gf2_mul(s, x1 ^ x3) ^ x3 ^ y1
    return (x3, y3)


def b163_scalar_mul(k: int, pt: tuple[int, int] | None) -> tuple[int, int] | None:
    res: tuple[int, int] | None = None
    addend = pt
    while k > 0:
        if k & 1:
            res = b163_point_add(res, addend)
        addend = b163_point_add(addend, addend)
        k >>= 1
    return res


def b163_generate_keypair(priv24: bytes | None = None) -> tuple[bytes, bytes]:
    """Return (priv24_le, pub48_le) for an ephemeral NIST B-163 ECDH keypair."""
    if priv24 is None:
        raw = bytearray(os.urandom(24))
    else:
        if len(priv24) != 24:
            raise ValueError("B-163 private key must be 24 bytes")
        raw = bytearray(priv24)
    k = int.from_bytes(raw, "little") & B163_MASK
    if k == 0 or k >= B163_ORDER:
        k = (k % (B163_ORDER - 1)) + 1
    priv_clean = k.to_bytes(24, "little")
    pt = b163_scalar_mul(k, (B163_GX, B163_GY))
    if pt is None or pt[0] == 0:
        raise RuntimeError("Generated invalid B-163 public point")
    pub48 = pt[0].to_bytes(24, "little") + pt[1].to_bytes(24, "little")
    return priv_clean, pub48


def b163_shared_secret(priv24: bytes, remote_pub48: bytes) -> bytes:
    """Compute 48-byte little-endian shared EC point (x_24_le || y_24_le) with peer validation."""
    if len(priv24) != 24 or len(remote_pub48) != 48:
        raise ValueError("Expected 24-byte priv and 48-byte remote public key")
    k = int.from_bytes(priv24, "little") & B163_MASK
    if k == 0:
        raise ValueError("Private scalar cannot be zero")
    rx = int.from_bytes(remote_pub48[:24], "little")
    ry = int.from_bytes(remote_pub48[24:], "little")
    # Reject unreduced elements, infinity, and the order-2 point (x == 0)
    if rx == 0 or (rx >> 163) != 0 or (ry >> 163) != 0 or not b163_is_on_curve((rx, ry)):
        raise ValueError("Remote B-163 public key is invalid or off-curve")
    shared_pt = b163_scalar_mul(k, (rx, ry))
    if shared_pt is None or shared_pt[0] == 0:
        raise ValueError("ECDH resulted in degenerate point")
    return shared_pt[0].to_bytes(24, "little") + shared_pt[1].to_bytes(24, "little")


# ---------------------------------------------------------------------------
# 3. Zepp OS Chunked Transport Codec (00000016 / 00000017)
# ---------------------------------------------------------------------------
@dataclass
class DecodedZeppMessage:
    endpoint: int
    payload: bytes
    encrypted: bool
    handle: int
    last_count: int
    needs_ack: bool


class ZeppChunkCodec:
    """Stateful encoder & reassembler for Zepp OS extended-header chunked BLE frames."""

    def __init__(self, mtu: int = 23, extended_flags: bool = True) -> None:
        self.mtu = mtu
        self.extended_flags = extended_flags
        self.write_handle: int = 0
        self.enc_seq_nr: int = 0
        self.session_key: bytes | None = None

        self._rx_handle: int | None = None
        self._rx_expected_count: int = 0
        self._rx_endpoint: int = 0
        self._rx_plain_len: int = 0
        self._rx_total_len: int = 0
        self._rx_buf = bytearray()
        self.last_rx_handle: int = 0
        self.last_rx_count: int = 0

    def reset_rx(self) -> None:
        self._rx_handle = None
        self._rx_expected_count = 0
        self._rx_plain_len = 0
        self._rx_total_len = 0
        self._rx_buf.clear()

    def set_session_encryption(self, seq_nr: int, session_key16: bytes) -> None:
        if len(session_key16) != 16:
            raise ValueError("Session key must be 16 bytes")
        self.enc_seq_nr = seq_nr & 0xFFFFFFFF
        self.session_key = bytes(session_key16)

    @property
    def max_att_write(self) -> int:
        return max(20, self.mtu - 3)

    def encode_message(self, endpoint: int, data: bytes, encrypt: bool = False) -> list[bytes]:
        if encrypt and not self.extended_flags:
            raise ValueError("Encrypted Zepp OS frames require extended_flags=True")
        if encrypt and self.session_key is None:
            raise RuntimeError("Cannot encrypt Zepp OS frame before session key is established")

        self.write_handle = (self.write_handle + 1) & 0xFF
        orig_len = len(data)

        if encrypt and self.session_key is not None:
            msg_key = bytes(b ^ self.write_handle for b in self.session_key)
            enc_len = orig_len + 8
            rem16 = enc_len % 16
            if rem16:
                enc_len += 16 - rem16
            block = bytearray(enc_len)
            block[:orig_len] = data
            struct.pack_into("<I", block, orig_len, self.enc_seq_nr)
            self.enc_seq_nr = (self.enc_seq_nr + 1) & 0xFFFFFFFF
            crc = zlib.crc32(memoryview(block)[: orig_len + 4]) & 0xFFFFFFFF
            struct.pack_into("<I", block, orig_len + 4, crc)
            wire_body = aes128_ecb_encrypt(bytes(block), msg_key)
        else:
            wire_body = data

        chunks: list[bytes] = []
        remaining = len(wire_body)
        offset = 0
        count = 0
        while True:
            hdr_len = (11 if self.extended_flags else 10) if count == 0 else (5 if self.extended_flags else 4)
            max_payload = self.max_att_write - hdr_len
            take = min(remaining, max_payload)
            flags = 0x08 if encrypt else 0x00
            if count == 0:
                flags |= 0x01
            if remaining <= max_payload:
                flags |= 0x02 | 0x04

            hdr = bytearray()
            hdr.append(0x03)
            hdr.append(flags)
            if self.extended_flags:
                hdr.append(0x00)
            hdr.append(self.write_handle)
            hdr.append(count & 0xFF)
            if count == 0:
                hdr += struct.pack("<IH", orig_len, endpoint & 0xFFFF)

            chunks.append(bytes(hdr) + wire_body[offset : offset + take])
            offset += take
            remaining -= take
            count += 1
            if remaining <= 0:
                break
        return chunks

    def build_ack(self, handle: int | None = None, count: int | None = None) -> bytes:
        h = self.last_rx_handle if handle is None else (handle & 0xFF)
        c = self.last_rx_count if count is None else (count & 0xFF)
        return bytes([0x04, 0x00, h, 0x01, c])

    def decode_chunk(self, chunk: bytes) -> DecodedZeppMessage | None:
        min_hdr = 5 if self.extended_flags else 4
        if len(chunk) < min_hdr or chunk[0] != 0x03:
            return None
        idx = 1
        flags = chunk[idx]
        idx += 1
        encrypted = bool(flags & 0x08)
        first = bool(flags & 0x01)
        last = bool(flags & 0x02)
        needs_ack = bool(flags & 0x04)

        if self.extended_flags:
            idx += 1
        handle = chunk[idx]
        count = chunk[idx + 1]
        idx += 2
        self.last_rx_handle = handle
        self.last_rx_count = count

        if first:
            if count != 0 or idx + 6 > len(chunk):
                self.reset_rx()
                return None
            plain_len, endpoint = struct.unpack_from("<IH", chunk, idx)
            idx += 6
            if plain_len > MAX_CHUNKED_MESSAGE_BYTES:
                self.reset_rx()
                raise ValueError(f"Chunked frame plain_len {plain_len} exceeds {MAX_CHUNKED_MESSAGE_BYTES} B limit")
            wire_len = plain_len
            if encrypted:
                wire_len = plain_len + 8
                if wire_len % 16:
                    wire_len += 16 - (wire_len % 16)
            self._rx_handle = handle
            self._rx_expected_count = 0
            self._rx_plain_len = plain_len
            self._rx_total_len = wire_len
            self._rx_endpoint = endpoint
            self._rx_buf = bytearray()
        else:
            if self._rx_handle != handle or count != (self._rx_expected_count & 0xFF):
                self.reset_rx()
                return None

        self._rx_expected_count = (self._rx_expected_count + 1) & 0xFF
        self._rx_buf.extend(chunk[idx:])
        if len(self._rx_buf) > MAX_CHUNKED_MESSAGE_BYTES + 32:
            self.reset_rx()
            raise ValueError("Reassembly buffer overflow")

        if not last:
            return None

        if len(self._rx_buf) < self._rx_total_len:
            self.reset_rx()
            raise ValueError("Truncated chunked frame")

        raw_body = bytes(self._rx_buf[: self._rx_total_len])
        ep = self._rx_endpoint
        plen = self._rx_plain_len
        self.reset_rx()

        if encrypted:
            if self.session_key is None:
                raise RuntimeError(f"Encrypted frame on endpoint 0x{ep:04X} without session key")
            msg_key = bytes(b ^ handle for b in self.session_key)
            dec = aes128_ecb_decrypt(raw_body, msg_key)
            expected_crc = zlib.crc32(memoryview(dec)[: plen + 4]) & 0xFFFFFFFF
            actual_crc = struct.unpack_from("<I", dec, plen + 4)[0]
            if actual_crc != expected_crc:
                raise ValueError(f"Encrypted frame CRC32 mismatch on endpoint 0x{ep:04X}")
            payload = dec[:plen]
        else:
            payload = raw_body[:plen]

        return DecodedZeppMessage(
            endpoint=ep,
            payload=payload,
            encrypted=encrypted,
            handle=handle,
            last_count=count,
            needs_ack=needs_ack,
        )


# ---------------------------------------------------------------------------
# 4. Zepp OS Endpoint 0x0082 Authentication Handshake
# ---------------------------------------------------------------------------
def parse_auth_key_hex(auth_key: str) -> bytes:
    cleaned = auth_key.strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    key = bytes.fromhex(cleaned)
    if len(key) != 16:
        raise ValueError(f"Huami auth_key must be 16 bytes (32 hex chars), got {len(key)} bytes")
    return key


class ZeppAuthError(PermissionError):
    """Raised when the strap rejects the 16-byte Bluetooth auth_key."""


class ZeppAuthSession:
    """Endpoint 0x0082 ECDH B-163 + 16-byte auth_key session authenticator."""

    CMD_PUB_KEY = 0x04
    CMD_SESSION_KEY = 0x05
    RESP_BYTE = 0x10
    STATUS_SUCCESS = 0x01

    def __init__(self, auth_key16: bytes, priv24: bytes | None = None) -> None:
        if len(auth_key16) != 16:
            raise ValueError("auth_key16 must be 16 bytes")
        self.auth_key = bytes(auth_key16)
        self.priv24, self.pub48 = b163_generate_keypair(priv24)
        self.session_key: bytes | None = None
        self.enc_seq_nr: int = 0
        self.authenticated: bool = False

    def build_step1_pubkey_cmd(self) -> bytes:
        return bytes([self.CMD_PUB_KEY, 0x02, 0x00, 0x02]) + self.pub48

    def handle_auth_payload(self, payload: bytes) -> bytes | None:
        """Process an incoming 0x0082 payload. Returns step-2 reply bytes if needed."""
        if len(payload) < 3 or payload[0] != self.RESP_BYTE:
            raise ValueError(f"Unexpected 0x0082 header: {payload[:4].hex()}")
        cmd, status = payload[1], payload[2]
        if cmd == self.CMD_PUB_KEY:
            if status != self.STATUS_SUCCESS or len(payload) < 67:
                raise RuntimeError(f"0x0082 pubkey rejected (status=0x{status:02X}, len={len(payload)})")
            remote_random = payload[3:19]
            remote_pub48 = payload[19:67]
            shared48 = b163_shared_secret(self.priv24, remote_pub48)
            self.enc_seq_nr = struct.unpack_from("<I", shared48, 0)[0]
            self.session_key = bytes(shared48[8 + i] ^ self.auth_key[i] for i in range(16))
            enc1 = aes128_ecb_encrypt(remote_random, self.auth_key)
            enc2 = aes128_ecb_encrypt(remote_random, self.session_key)
            return bytes([self.CMD_SESSION_KEY]) + enc1 + enc2
        if cmd == self.CMD_SESSION_KEY:
            if status == 0x25:
                raise ZeppAuthError("Strap rejected auth_key (status 0x25: wrong key)")
            if status != self.STATUS_SUCCESS:
                raise RuntimeError(f"0x0082 session key rejected (status=0x{status:02X})")
            self.authenticated = True
            return None
        raise ValueError(f"Unknown 0x0082 command byte 0x{cmd:02X}")


# ---------------------------------------------------------------------------
# 5. Standard BLE Heart Rate (0x2A37) + Zepp OS Endpoint Parsers
# ---------------------------------------------------------------------------
@dataclass
class HeartRateSample:
    bpm: int | None
    sensor_contact: bool | None
    energy_kj: int | None
    rr_intervals_ms: list[float] = field(default_factory=list)
    rmssd_ms: float | None = None


def compute_rmssd_ms(rr_intervals_ms: list[float]) -> float | None:
    """Compute RMSSD (ms) across physiologically valid RR intervals (300-2000 ms)."""
    clean = [r for r in rr_intervals_ms if 300.0 <= r <= 2000.0]
    if len(clean) < 2:
        return None
    diffs_sq = [(clean[i + 1] - clean[i]) ** 2 for i in range(len(clean) - 1) if abs(clean[i + 1] - clean[i]) <= 600.0]
    if not diffs_sq:
        return None
    return round((sum(diffs_sq) / len(diffs_sq)) ** 0.5, 2)


def parse_ble_heart_rate_measurement(data: bytes) -> HeartRateSample:
    """Decode Bluetooth SIG Heart Rate Measurement (0x2A37) including RR-intervals."""
    if len(data) < 2:
        raise ValueError("0x2A37 packet shorter than 2 bytes")
    flags = data[0]
    hr_16bit = bool(flags & 0x01)
    contact_supported = bool(flags & 0x04)
    contact_detected = bool(flags & 0x02) if contact_supported else None
    has_energy = bool(flags & 0x08)
    has_rr = bool(flags & 0x10)

    idx = 1
    if hr_16bit:
        if idx + 2 > len(data):
            raise ValueError("Truncated 16-bit 0x2A37 BPM field")
        raw_bpm = struct.unpack_from("<H", data, idx)[0]
        idx += 2
    else:
        raw_bpm = data[idx]
        idx += 1

    bpm = raw_bpm if 25 <= raw_bpm <= 250 else None

    energy_kj = None
    if has_energy:
        if idx + 2 > len(data):
            raise ValueError("Truncated 0x2A37 energy expended field")
        energy_kj = struct.unpack_from("<H", data, idx)[0]
        idx += 2

    rr_ms: list[float] = []
    if has_rr:
        while idx + 2 <= len(data):
            raw_rr = struct.unpack_from("<H", data, idx)[0]
            idx += 2
            if raw_rr > 0:
                rr_ms.append(round(raw_rr * 1000.0 / 1024.0, 2))

    return HeartRateSample(
        bpm=bpm,
        sensor_contact=contact_detected,
        energy_kj=energy_kj,
        rr_intervals_ms=rr_ms,
        rmssd_ms=compute_rmssd_ms(rr_ms),
    )


def parse_service_directory_0000(payload: bytes) -> list[tuple[int, bool]]:
    """Decode Endpoint 0x0000 reply (0x04 || uint16_le count || [uint16_le ep, uint8 enc]...)."""
    if len(payload) < 3 or payload[0] != 0x04:
        raise ValueError("Invalid 0x0000 service directory reply")
    count = struct.unpack_from("<H", payload, 1)[0]
    idx = 3
    services: list[tuple[int, bool]] = []
    for _ in range(count):
        if idx + 3 > len(payload):
            break
        ep = struct.unpack_from("<H", payload, idx)[0]
        enc = payload[idx + 2] != 0
        idx += 3
        services.append((ep, enc))
    return services


@dataclass
class HelioBatteryState:
    level_pct: int
    is_charging: bool
    last_charge_pct: int | None


def parse_battery_0029(payload: bytes) -> HelioBatteryState:
    """Decode Endpoint 0x0029 21-byte battery state reply."""
    if len(payload) < 4 or payload[0] != 0x04:
        raise ValueError("Invalid 0x0029 battery payload")
    info = payload[1:]
    level = max(0, min(100, int(info[1])))
    charging = info[2] == 0x01
    last_raw = int(info[19]) if len(info) >= 20 else None
    last_pct = last_raw if (last_raw is not None and 0 <= last_raw <= 100) else None
    return HelioBatteryState(level_pct=level, is_charging=charging, last_charge_pct=last_pct)


@dataclass
class HelioRealtimeActivity:
    steps: int
    distance_m: int
    calories_kcal: int


def parse_activity_0016(payload: bytes) -> HelioRealtimeActivity | None:
    """Decode full 15B reply (0x04 status flag || 3 x uint32_le) or 14B notify (0x07 flag || 3 x uint32_le)."""
    if not payload:
        return None
    if payload[0] == 0x04 and len(payload) >= 15:
        steps, dist_m, kcal = struct.unpack_from("<III", payload, 3)
        return HelioRealtimeActivity(steps=steps, distance_m=dist_m, calories_kcal=kcal)
    if payload[0] == 0x07 and len(payload) >= 14:
        steps, dist_m, kcal = struct.unpack_from("<III", payload, 2)
        return HelioRealtimeActivity(steps=steps, distance_m=dist_m, calories_kcal=kcal)
    return None


def parse_steps_0016(payload: bytes) -> int | None:
    act = parse_activity_0016(payload)
    return act.steps if act is not None else None


@dataclass
class HelioExertionSummary:
    exertion_score: float
    aerobic_exertion: float
    anaerobic_exertion: float
    resting_hr_bpm: int | None
    max_hr_bpm: int | None
    # The score of the last seven days together
    week_score: float | None = None


def parse_exertion_summary_0022(payload: bytes) -> HelioExertionSummary | None:
    """Decode 105-byte Endpoint 0x0022 daily training load / exertion & HR zone baseline struct."""
    if len(payload) < 72 or payload[0] != 0x0D:
        return None
    f_aero = float(struct.unpack_from("<f", payload, 40)[0])
    f_ana = float(struct.unpack_from("<f", payload, 44)[0])
    f_tot = float(struct.unpack_from("<f", payload, 58)[0])
    if not (math.isfinite(f_aero) and math.isfinite(f_ana) and math.isfinite(f_tot)):
        return None
    if f_tot < 0.0 or f_tot > 10000.0:
        return None
    rhr, max_hr = struct.unpack_from("<HH", payload, 66)
    week: float | None = None
    if len(payload) >= 76:
        # The strap gives it twice: on its own, and as the first of seven, of which the others are
        # what will be left of it on the days to come. Used only if both agree.
        f_week = float(struct.unpack_from("<f", payload, 62)[0])
        first_of_seven = float(struct.unpack_from("<f", payload, 72)[0])
        if 0.0 <= f_week <= 10000.0 and abs(f_week - first_of_seven) <= 0.01:
            week = round(f_week, 3)
    return HelioExertionSummary(
        exertion_score=round(f_tot, 3),
        aerobic_exertion=round(max(0.0, f_aero), 3),
        anaerobic_exertion=round(max(0.0, f_ana), 3),
        resting_hr_bpm=rhr if 30 <= rhr <= 140 else None,
        max_hr_bpm=max_hr if 100 <= max_hr <= 240 else None,
        week_score=week,
    )


@dataclass
class HelioMinuteSample:
    category: int
    activity_state: str
    worn_on_wrist: bool
    movement_intensity: int
    steps_in_minute: int
    heart_rate_bpm: int | None


# Per-minute category byte (Endpoint 0x004B dtype 0x01, byte 0), verified on FW 3.3.6.5 against 2,840
# consecutive minute records covering two full nights:
#   low nibble  = wear / sleep flag: 0x0 worn and awake, 0x3 not worn, 0x6 on the charger, 0x8 asleep
#   high nibble = movement class while worn: 0x4 brisk movement, 0x5 still, 0x6 light movement,
#                 0x7 unclassified / transition (the class most 0x_3, 0x_6 and 0x_8 minutes carry)
# Sleep settles at 0x78; the first minute or two of a sleep run can still carry the class of the
# awake minutes before it (0x58 or 0x68).
MINUTE_FLAG_MASK = 0x0F
MINUTE_CLASS_MASK = 0xF0
MINUTE_FLAG_AWAKE = 0x00
MINUTE_FLAG_NOT_WORN = 0x03
MINUTE_FLAG_CHARGING = 0x06
MINUTE_FLAG_ASLEEP = 0x08
MINUTE_CLASS_BRISK = 0x40
MINUTE_CLASS_STILL = 0x50
MINUTE_CLASS_LIGHT = 0x60
MINUTE_CLASS_UNCLASSIFIED = 0x70
# An unclassified awake minute counts as "active" only with steps or clear wrist movement; lying awake
# between sleep runs logs 0x70 with intensity in the single digits.
MINUTE_ACTIVE_INTENSITY = 40


def classify_minute_category(
    cat: int, hr_byte: int, intensity: int = 0, steps_m: int = 0
) -> tuple[str, bool]:
    """Map one per-minute category byte to (activity_state, worn_on_wrist)."""
    flag = cat & MINUTE_FLAG_MASK
    if flag == MINUTE_FLAG_CHARGING:
        return "charging_off_wrist", False
    if flag == MINUTE_FLAG_NOT_WORN:
        return "unworn", False
    if flag == MINUTE_FLAG_ASLEEP:
        return "sleeping", True
    if flag != MINUTE_FLAG_AWAKE:
        return "unknown", True
    if hr_byte in (0x00, 0xFF):
        return "unworn", False
    movement_class = cat & MINUTE_CLASS_MASK
    if movement_class == MINUTE_CLASS_BRISK:
        return "active", True
    if movement_class == MINUTE_CLASS_UNCLASSIFIED:
        if steps_m > 0 or intensity >= MINUTE_ACTIVE_INTENSITY:
            return "active", True
        return "resting_awake", True
    if movement_class in (MINUTE_CLASS_STILL, MINUTE_CLASS_LIGHT):
        return "resting_awake", True
    return "unknown", True


def parse_minute_records_01(stream_bytes: bytes) -> list[HelioMinuteSample]:
    """Decode Endpoint 0x004B dtype=0x01 8-byte per-minute wearing/intensity/HR records."""
    samples: list[HelioMinuteSample] = []
    for off in range(0, (len(stream_bytes) // 8) * 8, 8):
        rec = stream_bytes[off : off + 8]
        cat, intensity, steps_m, hr_b = rec[0], rec[1], rec[2], rec[3]
        state_str, worn = classify_minute_category(cat, hr_b, intensity, steps_m)
        hr_val = int(hr_b) if (worn and 30 <= hr_b <= 230) else None
        samples.append(
            HelioMinuteSample(
                category=cat,
                activity_state=state_str,
                worn_on_wrist=worn,
                movement_intensity=int(intensity),
                steps_in_minute=int(steps_m),
                heart_rate_bpm=hr_val,
            )
        )
    return samples


def parse_4b_start_header(payload: bytes) -> tuple[int, dt.datetime] | None:
    """Decode the Endpoint 0x004B `10 01 01` fetch reply: (declared unit count, timestamp of the first unit).

    Layout: `10 01 01 <count_u32_le> <year_u16_le> <month> <day> <hour> <min> <sec> <tz_quarters_i8> ..`.
    A reply covers one contiguous run of records only: when the strap's log has a gap after `since`,
    the run stops there and the remainder has to be requested again from the end of the run.
    """
    if len(payload) < 15 or payload[:3] != b"\x10\x01\x01":
        return None
    count = struct.unpack_from("<I", payload, 3)[0]
    year, month, day, hour, minute, second, tz_quarters = struct.unpack_from("<HBBBBBb", payload, 7)
    try:
        start = dt.datetime(
            year,
            month,
            day,
            hour,
            minute,
            second,
            tzinfo=dt.timezone(dt.timedelta(minutes=15 * tz_quarters)),
        )
    except ValueError:
        return None
    return count, start


def parse_latest_stress_13(stream_bytes: bytes) -> int | None:
    """Decode latest valid 1-100 Stress score from Endpoint 0x004B dtype=0x13 1-byte/min stream."""
    for b in reversed(stream_bytes):
        if 1 <= b <= 100:
            return int(b)
    return None


def parse_zlib_1s_hr_4c(compressed_bytes: bytes) -> list[tuple[int, int]]:
    """Bounded decompress of Endpoint 0x004B dtype=0x4C zlib 1-second HR buffer -> [(unix_epoch, bpm)]."""
    if not compressed_bytes:
        return []
    dec_obj = zlib.decompressobj()
    raw = dec_obj.decompress(compressed_bytes, max_length=MAX_ZLIB_DECOMPRESSED_BYTES)
    if dec_obj.unconsumed_tail:
        raise ValueError(f"0x4C zlib stream exceeded {MAX_ZLIB_DECOMPRESSED_BYTES} B safety cap")
    raw += dec_obj.flush()
    out: list[tuple[int, int]] = []
    for off in range(0, (len(raw) // 5) * 5, 5):
        ts, bpm = struct.unpack_from("<IB", raw, off)
        if 30 <= bpm <= 240:
            out.append((ts, bpm))
    return out


# Further Endpoint 0x004B log types, checked on FW 3.3.6.5 against the per-minute log (dtype 0x01).
FETCH_SKIN_TEMPERATURE = 0x2E
FETCH_BREATHING_RATE = 0x38
FETCH_SLEEP_SESSION = 0x48
FETCH_SLEEP_HRV = 0x49

SLEEP_RECORD_SIZE = 594
SKIN_TEMPERATURE_RECORD_SIZE = 8
SLEEP_MAX_STAGES = 100
SLEEP_STAGE_NAMES = {4: "light", 5: "deep", 7: "awake", 8: "rem"}


@dataclass(frozen=True)
class HelioSleepStage:
    """One run of a single sleep stage; `end` is exclusive."""

    stage: str
    start: dt.datetime
    end: dt.datetime


@dataclass(frozen=True)
class HelioSleepNight:
    """One night as the strap's own sleep analysis recorded it. Times are UTC, durations minutes."""

    start: dt.datetime
    end: dt.datetime
    score: int | None
    light_min: int
    deep_min: int
    rem_min: int
    awake_min: int
    stages: tuple[HelioSleepStage, ...]

    @property
    def asleep_min(self) -> int:
        return self.light_min + self.deep_min + self.rem_min


def parse_sleep_sessions_48(stream_bytes: bytes) -> list[HelioSleepNight]:
    """Decode Endpoint 0x004B dtype=0x48 594-byte sleep records, in the order the strap sent them.

    Minutes in a record count from local midnight of the day before the one it is filed under. A day
    without a main sleep (start 0, end 0xFFFF) has no night. A record whose fields contradict each
    other is left out rather than guessed at, with a debug line saying why.
    """
    nights: list[HelioSleepNight] = []
    for off in range(0, (len(stream_bytes) // SLEEP_RECORD_SIZE) * SLEEP_RECORD_SIZE, SLEEP_RECORD_SIZE):
        rec = stream_bytes[off : off + SLEEP_RECORD_SIZE]
        midnight = struct.unpack_from("<I", rec, 4)[0]
        start_min, end_min = struct.unpack_from("<HH", rec, 10)
        score, count = rec[22], rec[84]
        if midnight == 0 or end_min == 0xFFFF:
            continue
        base = dt.datetime.fromtimestamp(midnight, dt.timezone.utc) - dt.timedelta(days=1)
        stages: list[HelioSleepStage] = []
        problem = None
        if not 0 < end_min - start_min <= 1440:
            problem = f"it runs from minute {start_min} to minute {end_min}"
        elif not 0 < count <= SLEEP_MAX_STAGES:
            problem = f"it lists {count} stages"
        previous_end = 0
        for i in range(count if problem is None else 0):
            first, last, code = struct.unpack_from("<HHB", rec, 86 + 5 * i)
            if first < previous_end or last < first:
                problem = f"stage {i + 1} of {count} runs from minute {first} to minute {last}, out of order"
                break
            previous_end = last + 1
            stages.append(
                HelioSleepStage(
                    SLEEP_STAGE_NAMES.get(code, "unknown"),
                    base + dt.timedelta(minutes=first),
                    base + dt.timedelta(minutes=last + 1),
                )
            )
        if problem is not None:
            _LOGGER.debug("Sleep record filed under %s left out: %s", base + dt.timedelta(days=1), problem)
            continue
        rem, light, deep, awake = struct.unpack_from("<4H", rec, 586)
        nights.append(
            HelioSleepNight(
                start=base + dt.timedelta(minutes=start_min),
                end=base + dt.timedelta(minutes=end_min),
                score=score if 1 <= score <= 100 else None,
                light_min=light,
                deep_min=deep,
                rem_min=rem,
                awake_min=awake,
                stages=tuple(stages),
            )
        )
    return nights


def parse_skin_temperature_2e(stream_bytes: bytes) -> list[float | None]:
    """Decode Endpoint 0x004B dtype=0x2E: one 8-byte record per minute, int16 hundredths of a degree at byte 2."""
    size = SKIN_TEMPERATURE_RECORD_SIZE
    out: list[float | None] = []
    for off in range(0, (len(stream_bytes) // size) * size, size):
        raw = struct.unpack_from("<h", stream_bytes, off + 2)[0]
        out.append(raw / 100 if 0 < raw < 6000 else None)
    return out


def parse_breathing_rate_38(stream_bytes: bytes) -> list[tuple[int, int]]:
    """Decode Endpoint 0x004B dtype=0x38 8-byte records -> [(unix_epoch, breaths per minute)]."""
    return _parse_timed_values(stream_bytes, 8, 1, 60)


def parse_sleep_hrv_49(stream_bytes: bytes) -> list[tuple[int, int]]:
    """Decode Endpoint 0x004B dtype=0x49 6-byte records -> [(unix_epoch, HRV)]."""
    return _parse_timed_values(stream_bytes, 6, 1, 254)


# The blood oxygen log. Empty on FW 3.3.6.5 while the strap's all-day monitoring was off; its layout is from a log
# shared from FW 3.27.0.1.
FETCH_BLOOD_OXYGEN = 0x25
BLOOD_OXYGEN_RECORD_SIZE = 65
BLOOD_OXYGEN_LOG_VERSION = 2


def parse_blood_oxygen_25(stream_bytes: bytes) -> list[tuple[int, int]]:
    """Readings of the blood oxygen log as (epoch, percent).

    One version byte, then records of `uint32 epoch, uint8 reading` padded to 65 bytes. The top
    bit of the reading is a flag, not part of the value. A log of another version, or one that is
    not a whole number of records, is not read at all: its layout is not known.
    """
    body = len(stream_bytes) - 1
    if body < 0 or stream_bytes[0] != BLOOD_OXYGEN_LOG_VERSION or body % BLOOD_OXYGEN_RECORD_SIZE:
        if stream_bytes:
            _LOGGER.debug(
                "Blood oxygen log not read: version %d, %d bytes", stream_bytes[0], len(stream_bytes)
            )
        return []
    out: list[tuple[int, int]] = []
    for off in range(1, len(stream_bytes), BLOOD_OXYGEN_RECORD_SIZE):
        ts, reading = struct.unpack_from("<IB", stream_bytes, off)
        percent = reading & 0x7F
        if 50 <= percent <= 100:
            out.append((ts, percent))
    return out


def _parse_timed_values(stream_bytes: bytes, size: int, low: int, high: int) -> list[tuple[int, int]]:
    """Records of `uint32 epoch, int8 UTC offset in quarter hours, uint8 value`, padded to `size`."""
    out: list[tuple[int, int]] = []
    for off in range(0, (len(stream_bytes) // size) * size, size):
        ts, _tz_quarters, value = struct.unpack_from("<IbB", stream_bytes, off)
        if low <= value <= high:
            out.append((ts, value))
    return out


def parse_sleep_event_001d(payload: bytes) -> bool | None:
    """Decode Endpoint 0x001D sleep event: returns True if fell asleep, False if woke up, None otherwise."""
    if len(payload) >= 2 and payload[0] == 0x06:
        if payload[1] == 0x01:
            return True
        if payload[1] == 0x00:
            return False
    return None


def build_find_band_001a(vibrate: bool) -> bytes:
    """Build Endpoint 0x001A wrist haptic vibration start (0x03) or stop (0x06) payload."""
    return bytes([0x03 if vibrate else 0x06])


# ---------------------------------------------------------------------------
# 6. Zepp OS Endpoint 0x000A: the strap's settings
#    The layout of this service is the one the Gadgetbridge project describes (ZeppOsConfigService).
#    What a Helio Strap with FW 3.3.6.5 answered is in docs/01-WIRE-PROTOCOL-SPEC.md, section 6.7.
# ---------------------------------------------------------------------------
CONFIG_CMD_CAPABILITIES = 0x01
CONFIG_CMD_CAPABILITIES_REPLY = 0x02
CONFIG_CMD_READ = 0x03
CONFIG_CMD_READ_REPLY = 0x04
CONFIG_CMD_WRITE = 0x05
CONFIG_CMD_WRITE_REPLY = 0x06
CONFIG_STATUS_OK = 0x01

# Value types. The strap sent bool, byte, short, int, time, short list and byte list. A string was
# not seen, and how a string list or a timestamp is laid out is not known here: they are only named.
CONFIG_TYPE_SHORT = 0x01
CONFIG_TYPE_SHORT_LIST = 0x02
CONFIG_TYPE_INT = 0x03
CONFIG_TYPE_BOOL = 0x0B
CONFIG_TYPE_BYTE = 0x10
CONFIG_TYPE_BYTE_LIST = 0x11
CONFIG_TYPE_STRING = 0x20
CONFIG_TYPE_STRING_LIST = 0x21
CONFIG_TYPE_TIME = 0x30
CONFIG_TYPE_TIMESTAMP = 0x40

CONFIG_TYPE_NAMES: dict[int, str] = {
    CONFIG_TYPE_SHORT: "short",
    CONFIG_TYPE_SHORT_LIST: "short_list",
    CONFIG_TYPE_INT: "int",
    CONFIG_TYPE_BOOL: "bool",
    CONFIG_TYPE_BYTE: "byte",
    CONFIG_TYPE_BYTE_LIST: "byte_list",
    CONFIG_TYPE_STRING: "string",
    CONFIG_TYPE_STRING_LIST: "string_list",
    CONFIG_TYPE_TIME: "time",
    CONFIG_TYPE_TIMESTAMP: "timestamp",
}

CONFIG_GROUP_HEALTH = 0x08
CONFIG_GROUP_WORKOUT = 0x09
CONFIG_GROUP_NAMES: dict[int, str] = {
    CONFIG_GROUP_HEALTH: "health",
    CONFIG_GROUP_WORKOUT: "workout",
    0x0A: "system",
    0x0B: "bluetooth",
}

HEALTH_HEART_RATE_ALL_DAY = 0x01
HEALTH_HIGH_HEART_RATE_ALERT = 0x02
HEALTH_LOW_HEART_RATE_ALERT = 0x03
HEALTH_ACTIVITY_HEART_RATE = 0x04
HEALTH_SLEEP_HIGH_ACCURACY = 0x11
HEALTH_SLEEP_BREATHING = 0x12
HEALTH_STRESS_MONITORING = 0x13
HEALTH_RELAXATION_REMINDER = 0x14
HEALTH_HEART_HEALTH_MONITORING = 0x21
HEALTH_HEART_HEALTH_QUIET_IN_SLEEP = 0x22
HEALTH_SPO2_ALL_DAY_MONITORING = 0x31
HEALTH_SPO2_LOW_ALERT = 0x32
HEALTH_INACTIVITY_WARNINGS = 0x41
WORKOUT_DETECTION_TYPES = 0x40

# The one kind of activity this strap lists as allowed for WORKOUT_DETECTION_TYPES
ACTIVITY_DETECTION_ANY = 0xDF

# Names of settings, by group. Most are the ones Gadgetbridge uses. 0x21 and 0x22 of the health group
# are named as the phone app is understood to use them. 0x54 belongs to the goals, which one is not
# clear. On FW 3.3.6.5 the health group also holds 0x15 to 0x18, 0x71 and 0x83, the workout group
# 0x04, 0x06, 0x07 and 0x50: what is said of those is not certain, and they have no name here.
CONFIG_SETTING_NAMES: dict[int, dict[int, str]] = {
    CONFIG_GROUP_HEALTH: {
        HEALTH_HEART_RATE_ALL_DAY: "heart_rate_all_day_monitoring",
        HEALTH_HIGH_HEART_RATE_ALERT: "high_heart_rate_alert",
        HEALTH_LOW_HEART_RATE_ALERT: "low_heart_rate_alert",
        HEALTH_ACTIVITY_HEART_RATE: "activity_heart_rate_monitoring",
        HEALTH_SLEEP_HIGH_ACCURACY: "high_accuracy_sleep_monitoring",
        HEALTH_SLEEP_BREATHING: "sleep_breathing_quality_monitoring",
        HEALTH_STRESS_MONITORING: "stress_monitoring",
        HEALTH_RELAXATION_REMINDER: "relaxation_reminder",
        HEALTH_HEART_HEALTH_MONITORING: "heart_health_monitoring",
        HEALTH_HEART_HEALTH_QUIET_IN_SLEEP: "heart_health_quiet_in_sleep",
        HEALTH_SPO2_ALL_DAY_MONITORING: "spo2_all_day_monitoring",
        HEALTH_SPO2_LOW_ALERT: "spo2_low_alert",
        HEALTH_INACTIVITY_WARNINGS: "inactivity_warnings",
        0x42: "inactivity_warnings_start",
        0x43: "inactivity_warnings_end",
        0x44: "inactivity_warnings_quiet_time",
        0x45: "inactivity_warnings_quiet_start",
        0x46: "inactivity_warnings_quiet_end",
        0x51: "goal_notification",
        0x52: "goal_steps",
        0x53: "goal_calories",
        0x54: "goals",
        0x55: "goal_sleep",
        0x56: "goal_standing",
        0x57: "goal_fat_burning",
    },
    CONFIG_GROUP_WORKOUT: {
        0x05: "heart_rate_zones",
        0x20: "gps_preset",
        0x30: "agps_reminder",
        0x31: "agps_reminder_time",
        WORKOUT_DETECTION_TYPES: "detection_types",
        0x42: "detection_sensitivity",
        0x51: "pool_length",
    },
}

# Every setting this integration may change, with its type. A request that would change anything else
# is refused before it is sent (check_config_request_000a). Group 0x0A must never get in here: its
# setting 0x2D restarts the strap. Neither must 0x0B, the strap's connections, nor 0x00.
WRITABLE_SETTINGS: dict[tuple[int, int], int] = {
    (CONFIG_GROUP_HEALTH, HEALTH_HEART_RATE_ALL_DAY): CONFIG_TYPE_BYTE,
    (CONFIG_GROUP_HEALTH, HEALTH_HIGH_HEART_RATE_ALERT): CONFIG_TYPE_BYTE,
    (CONFIG_GROUP_HEALTH, HEALTH_LOW_HEART_RATE_ALERT): CONFIG_TYPE_BYTE,
    (CONFIG_GROUP_HEALTH, HEALTH_ACTIVITY_HEART_RATE): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_SLEEP_HIGH_ACCURACY): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_SLEEP_BREATHING): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_STRESS_MONITORING): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_RELAXATION_REMINDER): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_HEART_HEALTH_MONITORING): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_HEART_HEALTH_QUIET_IN_SLEEP): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_SPO2_ALL_DAY_MONITORING): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_HEALTH, HEALTH_SPO2_LOW_ALERT): CONFIG_TYPE_BYTE,
    (CONFIG_GROUP_HEALTH, HEALTH_INACTIVITY_WARNINGS): CONFIG_TYPE_BOOL,
    (CONFIG_GROUP_WORKOUT, WORKOUT_DETECTION_TYPES): CONFIG_TYPE_BYTE_LIST,
}

# Values of a fixed width, little-endian and unsigned
_CONFIG_SCALAR_FORMATS: dict[int, str] = {
    CONFIG_TYPE_BOOL: "<B",
    CONFIG_TYPE_BYTE: "<B",
    CONFIG_TYPE_SHORT: "<H",
    CONFIG_TYPE_INT: "<I",
}


@dataclass(frozen=True)
class ZeppSetting:
    """One setting as the strap answered it. A time is "HH:MM", a list a tuple of numbers."""

    code: int
    type: int
    value: bool | int | str | tuple[int, ...]
    # Only in an answer with constraints: the values a byte or an entry of a byte list may take, the
    # range of a short, an int or an entry of a short list
    allowed: tuple[int, ...] | None = None
    minimum: int | None = None
    maximum: int | None = None


@dataclass(frozen=True)
class ZeppSettingsGroup:
    """The answer to a read of one group: the settings that were decoded, and what was not."""

    group: int
    version: int
    with_constraints: bool
    # How many settings the strap announced
    announced: int
    settings: tuple[ZeppSetting, ...]
    # The answer from the first setting that could not be decoded on; empty when all were
    undecoded: bytes = b""

    @property
    def complete(self) -> bool:
        return len(self.settings) == self.announced and not self.undecoded

    def get(self, code: int) -> ZeppSetting | None:
        return next((setting for setting in self.settings if setting.code == code), None)


def build_config_capabilities_000a() -> bytes:
    """Build the Endpoint 0x000A request for the groups of settings the strap has."""
    return bytes([CONFIG_CMD_CAPABILITIES])


def parse_config_capabilities_000a(payload: bytes) -> tuple[int, ...] | None:
    """Decode `02 <byte> <count> <group>...` into the groups. The second byte is not interpreted."""
    if len(payload) < 3 or payload[0] != CONFIG_CMD_CAPABILITIES_REPLY:
        return None
    return tuple(payload[3 : 3 + payload[2]])


def build_config_read_000a(group: int, codes: Sequence[int] = (), *, with_constraints: bool = False) -> bytes:
    """Build `03 <constraints 0|1> <group> <count> <code>...`; without codes, every setting of the group."""
    return bytes([CONFIG_CMD_READ, int(with_constraints), group, len(codes), *codes])


def build_config_write_000a(
    group: int, version: int, settings: Sequence[tuple[int, int, int | tuple[int, ...]]]
) -> bytes:
    """Build `05 <group> <version> 00 <count>`, then `<code> <type> <value>` for each setting.

    `version` is the group's version from the strap's own answer to a read. Only the settings of
    WRITABLE_SETTINGS can be written, each as its own type; ValueError for anything else. What the
    byte after the version stands for is not known; it is sent as 0.
    """
    out = bytearray([CONFIG_CMD_WRITE, group, version, 0x00, len(settings)])
    for code, kind, value in settings:
        out += bytes([code, kind])
        try:
            if kind == CONFIG_TYPE_BYTE_LIST and isinstance(value, tuple):
                out += bytes([len(value), *value])
            elif kind in _CONFIG_SCALAR_FORMATS and not isinstance(value, tuple):
                number = int(bool(value)) if kind == CONFIG_TYPE_BOOL else int(value)
                out += struct.pack(_CONFIG_SCALAR_FORMATS[kind], number)
            else:
                raise ValueError(f"{value!r} cannot be written as type 0x{kind:02X}")
        except (struct.error, ValueError) as err:
            raise ValueError(f"{value!r} does not fit a setting of type 0x{kind:02X}") from err
    request = bytes(out)
    check_config_request_000a(request)
    return request


def check_config_request_000a(payload: bytes) -> None:
    """Raise ValueError for a request on Endpoint 0x000A that may not be sent.

    The request for the groups and the read of a group may. A write may only if every setting in it
    is one of WRITABLE_SETTINGS, of the type given there, with nothing left over.
    """
    if payload[:1] in (bytes([CONFIG_CMD_CAPABILITIES]), bytes([CONFIG_CMD_READ])):
        return
    if len(payload) < 5 or payload[0] != CONFIG_CMD_WRITE or payload[4] == 0:
        raise ValueError(f"Not a settings request that may be sent: {payload.hex(' ')}")
    group, idx = payload[1], 5
    for _ in range(payload[4]):
        parsed = _parse_config_setting(payload, idx, False)
        if parsed is None:
            raise ValueError(f"Not a settings request that may be sent: {payload.hex(' ')}")
        setting, idx = parsed
        if WRITABLE_SETTINGS.get((group, setting.code)) != setting.type:
            raise ValueError(
                f"Setting 0x{setting.code:02X} (type 0x{setting.type:02X}) of group 0x{group:02X} may not be changed"
            )
    if idx != len(payload):
        raise ValueError(f"Not a settings request that may be sent: {payload.hex(' ')}")


def parse_config_ack_000a(payload: bytes) -> bool | None:
    """Decode the answer to a write, `06 <status>`: whether the strap accepted it. None if it is no such answer."""
    if len(payload) < 2 or payload[0] != CONFIG_CMD_WRITE_REPLY:
        return None
    return payload[1] == CONFIG_STATUS_OK


def _config_list(data: bytes, idx: int, fmt: str) -> tuple[tuple[int, ...], int]:
    """A count byte, then that many values: the values and where they end. struct.error if cut short."""
    count = struct.unpack_from("<B", data, idx)[0]
    values = struct.unpack_from(f"<{count}{fmt[1]}", data, idx + 1)
    return values, idx + 1 + count * struct.calcsize(fmt)


def _parse_config_setting(data: bytes, idx: int, with_constraints: bool) -> tuple[ZeppSetting, int] | None:
    """Decode the setting that starts at `idx`: the setting, and where the next one starts.

    None for a setting that is cut short, of a type that is not known, or in a form whose layout
    is not known: a string that comes with constraints.
    """
    if idx + 2 > len(data):
        return None
    code, kind = data[idx], data[idx + 1]
    idx += 2
    value: bool | int | str | tuple[int, ...]
    allowed: tuple[int, ...] | None = None
    minimum = maximum = None
    fmt = _CONFIG_SCALAR_FORMATS.get(kind)
    try:
        if fmt is not None:
            size = struct.calcsize(fmt)
            value = struct.unpack_from(fmt, data, idx)[0]
            idx += size
            if kind == CONFIG_TYPE_BOOL:
                value = value != 0
            elif with_constraints and kind == CONFIG_TYPE_BYTE:
                allowed, idx = _config_list(data, idx, fmt)
            elif with_constraints:
                minimum, maximum = struct.unpack_from(fmt + fmt[1], data, idx)
                idx += 2 * size
        elif kind == CONFIG_TYPE_TIME:
            hour, minute = struct.unpack_from("<BB", data, idx)
            value = f"{hour:02d}:{minute:02d}"
            idx += 2
        elif kind == CONFIG_TYPE_SHORT_LIST:
            value, idx = _config_list(data, idx, "<H")
            if with_constraints:
                # Two bytes that are not interpreted: 6 and 6, for lists of six
                minimum, maximum = struct.unpack_from("<2xHH", data, idx)
                idx += 6
        elif kind == CONFIG_TYPE_BYTE_LIST:
            value, idx = _config_list(data, idx, "<B")
            if with_constraints:
                allowed, idx = _config_list(data, idx, "<B")
        elif kind == CONFIG_TYPE_STRING and not with_constraints:
            end = data.index(0, idx)
            value = data[idx:end].decode("utf-8", errors="replace")
            idx = end + 1
        else:
            return None
    except (struct.error, ValueError):
        return None
    return ZeppSetting(code, kind, value, allowed, minimum, maximum), idx


def parse_config_response_000a(payload: bytes) -> ZeppSettingsGroup | None:
    """Decode the answer to a read: `04 <status> <group> <version> <constraints 0|1> <count>`, then the settings.

    Each setting is `<code> <type> <value>`. With constraints a byte and a byte list are followed by a
    count and the allowed values, a short and an int by the lowest and the highest value, a short
    list by two more bytes and then those two; a bool and a time have none. None for anything that is not an answer with status 1. Decoding stops at the first
    setting that is cut short or whose type or form is not known: the settings before it are
    returned, and the rest of the answer is kept in `undecoded`.
    """
    if len(payload) < 6 or payload[0] != CONFIG_CMD_READ_REPLY or payload[1] != CONFIG_STATUS_OK:
        return None
    group, version, constraints, announced = payload[2:6]
    settings: list[ZeppSetting] = []
    idx = 6
    while constraints in (0, 1) and len(settings) < announced:
        parsed = _parse_config_setting(payload, idx, constraints == 1)
        if parsed is None:
            break
        setting, idx = parsed
        settings.append(setting)
    return ZeppSettingsGroup(group, version, constraints == 1, announced, tuple(settings), payload[idx:])
