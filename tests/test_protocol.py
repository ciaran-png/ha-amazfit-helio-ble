from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
import struct
import sys
import zlib

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROTO_DIR = ROOT / "custom_components" / "amazfit_helio_ble"
sys.path.insert(0, str(PROTO_DIR))

from protocol import (  # noqa: E402
    B163_GX,
    B163_GY,
    B163_ORDER,
    ENDPOINT_BATTERY,
    ENDPOINT_HEART_RATE,
    MAX_CHUNKED_MESSAGE_BYTES,
    ZeppAuthError,
    ZeppAuthSession,
    ZeppChunkCodec,
    aes128_ecb_encrypt,
    b163_generate_keypair,
    b163_is_on_curve,
    b163_point_add,
    b163_scalar_mul,
    b163_shared_secret,
    build_find_band_001a,
    classify_minute_category,
    gf2_inv,
    gf2_mul,
    parse_4b_start_header,
    parse_activity_0016,
    parse_auth_key_hex,
    parse_battery_0029,
    parse_ble_heart_rate_measurement,
    parse_exertion_summary_0022,
    parse_latest_stress_13,
    parse_minute_records_01,
    parse_service_directory_0000,
    parse_sleep_event_001d,
    parse_steps_0016,
    parse_zlib_1s_hr_4c,
)

SYNTHETIC_KEY_HEX = "000102030405060708090a0b0c0d0e0f"


def test_nist_b163_openssl_known_answer_vectors_and_curve_hardening() -> None:
    g = (B163_GX, B163_GY)
    assert b163_is_on_curve(g)
    assert b163_scalar_mul(B163_ORDER, g) is None
    assert b163_scalar_mul(B163_ORDER + 1, g) == g

    # Known-answer 2G matching OpenSSL 4.1 sect163r2
    two_g = b163_point_add(g, g)
    assert two_g == (
        0x1AEB33FED9C49E0200A0C561EA66D5AB85BD4C2D4,
        0x530608192CD47D0C24C20076475FD625CC82895E8,
    )

    # Known-answer k*G and ECDH shared X matching OpenSSL 4.1 sect163r2
    k_vec = 0x2AA8554A8F0A000D51F08D5154FAB925CFE0AB220
    priv, pub = b163_generate_keypair(k_vec.to_bytes(24, "little"))
    px = int.from_bytes(pub[:24], "little")
    py = int.from_bytes(pub[24:], "little")
    assert px == 0x691ADED668BE9FDE6B4EA7E848BC158F2EA03E553
    assert py == 0x255FD93FCA4FB27F32202C9DFA5E815463E189D86

    peer_pub = (
        (0x6E2C22D302D557E7D50172C246D80865B4F725DB8).to_bytes(24, "little")
        + (0x4BF1B75E40D435D5FA1064B69E753BBE83DCF1A7A).to_bytes(24, "little")
    )
    shared = b163_shared_secret(priv, peer_pub)
    assert int.from_bytes(shared[:24], "little") == 0xB245C1A5E86B27CD5DED626FEAC50E3D33046104

    # Field inversion identity
    for sample in (1, 2, 0x123456789ABCDEF, B163_GX):
        assert gf2_mul(sample, gf2_inv(sample)) == 1

    # Reject x == 0 (order-2 point), off-curve points, and unreduced coordinates (>= 2^163)
    order2_y = 0x000000013F16ADAA9697EA3B51465F6C5D184E73C  # x=0 point; must be rejected
    bad_x0 = (0).to_bytes(24, "little") + order2_y.to_bytes(24, "little")
    with pytest.raises(ValueError):
        b163_shared_secret(priv, bad_x0)

    unreduced = ((1 << 165) | B163_GX).to_bytes(24, "little") + B163_GY.to_bytes(24, "little")
    with pytest.raises(ValueError):
        b163_shared_secret(priv, unreduced)

    off_curve = (B163_GX ^ 1).to_bytes(24, "little") + B163_GY.to_bytes(24, "little")
    with pytest.raises(ValueError):
        b163_shared_secret(priv, off_curve)


def test_zepp_auth_0082_mutual_handshake_and_rejections() -> None:
    auth_key = parse_auth_key_hex(SYNTHETIC_KEY_HEX)
    host = ZeppAuthSession(auth_key)
    step1 = host.build_step1_pubkey_cmd()
    assert len(step1) == 52 and step1[:4] == b"\x04\x02\x00\x02"

    band_priv, band_pub = b163_generate_keypair()
    band_rand = bytes(range(16))
    band_reply1 = bytes([0x10, 0x04, 0x01]) + band_rand + band_pub

    step2 = host.handle_auth_payload(band_reply1)
    assert step2 is not None and len(step2) == 33 and step2[0] == 0x05

    band_shared = b163_shared_secret(band_priv, step1[4:])
    band_session_key = bytes(band_shared[8 + i] ^ auth_key[i] for i in range(16))
    assert band_session_key == host.session_key
    assert step2[1:17] == aes128_ecb_encrypt(band_rand, auth_key)
    assert step2[17:33] == aes128_ecb_encrypt(band_rand, band_session_key)

    assert host.handle_auth_payload(bytes([0x10, 0x05, 0x01])) is None
    assert host.authenticated is True

    # Wrong key (status 0x25) must raise ZeppAuthError
    with pytest.raises(ZeppAuthError):
        host.handle_auth_payload(bytes([0x10, 0x05, 0x25]))

    # Truncated pubkey reply & unknown command
    with pytest.raises(RuntimeError):
        host.handle_auth_payload(bytes([0x10, 0x04, 0x01]) + b"\x00" * 10)
    with pytest.raises(ValueError):
        host.handle_auth_payload(bytes([0x10, 0x99, 0x01]))


def test_zepp_chunk_codec_roundtrip_wraparound_and_negatives() -> None:
    tx = ZeppChunkCodec(mtu=23, extended_flags=True)
    rx = ZeppChunkCodec(mtu=23, extended_flags=True)
    session_key = bytes(range(0x10, 0x20))
    tx.write_handle = 0xFF
    tx.set_session_encryption(seq_nr=0xFFFFFFFF, session_key16=session_key)
    rx.set_session_encryption(seq_nr=0xFFFFFFFF, session_key16=session_key)

    original = bytes((i * 7) & 0xFF for i in range(47))
    chunks = tx.encode_message(ENDPOINT_BATTERY, original, encrypt=True)
    assert tx.write_handle == 0x00
    assert tx.enc_seq_nr == 0x00000000
    assert len(chunks) >= 3

    for ch in chunks[:-1]:
        assert rx.decode_chunk(ch) is None
    msg = rx.decode_chunk(chunks[-1])
    assert msg is not None and msg.payload == original and msg.handle == 0x00

    # Tampered ciphertext -> CRC32 mismatch must raise ValueError
    bad_chunks = tx.encode_message(ENDPOINT_BATTERY, b"hello world", encrypt=True)
    tampered = bytearray(bad_chunks[-1])
    tampered[-1] ^= 0xFF
    for ch in bad_chunks[:-1]:
        rx.decode_chunk(ch)
    with pytest.raises(ValueError, match="CRC32"):
        rx.decode_chunk(bytes(tampered))

    # Dropped middle chunk -> continuation count mismatch returns None cleanly
    multi_plain = tx.encode_message(ENDPOINT_HEART_RATE, b"A" * 40, encrypt=False)
    assert len(multi_plain) >= 3
    assert rx.decode_chunk(multi_plain[0]) is None
    assert rx.decode_chunk(multi_plain[2]) is None  # skipped chunk 1

    # Oversized plain_len header rejected
    huge_hdr = b"\x03\x03\x00\x01\x00" + struct.pack("<IH", MAX_CHUNKED_MESSAGE_BYTES + 1, 0x0029)
    with pytest.raises(ValueError, match="exceeds"):
        rx.decode_chunk(huge_hdr)


def test_parsers_and_hardening_guards() -> None:
    pkt = struct.pack("<BBHH", 0x16, 64, 820, 860)
    hr = parse_ble_heart_rate_measurement(pkt)
    assert hr.bpm == 64 and hr.sensor_contact is True
    assert hr.rmssd_ms == pytest.approx(39.06, abs=0.05)

    # Zero BPM -> None; truncated 16-bit -> ValueError
    assert parse_ble_heart_rate_measurement(b"\x00\x00").bpm is None
    with pytest.raises(ValueError):
        parse_ble_heart_rate_measurement(b"\x01\x40")

    svcs = parse_service_directory_0000(bytes([0x04, 0x02, 0x00, 0x29, 0x00, 0x00, 0x1A, 0x00, 0x01]))
    assert svcs == [(ENDPOINT_BATTERY, False), (0x001A, True)]

    # Battery clamps >100 cleanly
    bat_raw = bytearray(21)
    bat_raw[0] = 0x04
    bat_raw[2] = 250
    bat_raw[3] = 0x00
    bat_raw[20] = 91
    bat = parse_battery_0029(bytes(bat_raw))
    assert bat.level_pct == 100 and bat.last_charge_pct == 91

    act_15 = bytes.fromhex("04010c0d0000000900000001000000")
    act = parse_activity_0016(act_15)
    assert act is not None and (act.steps, act.distance_m, act.calories_kcal) == (13, 9, 1)
    assert parse_steps_0016(act_15) == 13

    # Exertion valid & NaN rejection
    ex_105 = bytearray(105)
    ex_105[0] = 0x0D
    struct.pack_into("<f", ex_105, 40, 0.051391)
    struct.pack_into("<f", ex_105, 44, 0.160454)
    struct.pack_into("<f", ex_105, 58, 0.211845)
    struct.pack_into("<HH", ex_105, 66, 65, 196)
    ex = parse_exertion_summary_0022(bytes(ex_105))
    assert ex is not None and ex.exertion_score == pytest.approx(0.212, abs=0.001)
    struct.pack_into("<f", ex_105, 58, math.nan)
    assert parse_exertion_summary_0022(bytes(ex_105)) is None


# Eight records of a strap's daily exertion log (0x004B / 0x0D), 24 to 30 December, one a day, most at
# 23:59, and the newest a few minutes into the next day. The strap answers on 0x0022 with such a
# record behind three more bytes.
EXERTION_LOG = [
    bytes.fromhex(record)
    for record in (
        ("05187c2d6becffffffaf382b3e46c2633c4a42413e6d92e93b4764353a3a520c3fb371203d0000004000ec8b3e000000008b00"
         "0600000040c90740cdab29433500c4000100cdab29435f61fb42c6b8f7427f5df742da0a7e420cdc544243e98d40001760769d"),
        ("0594492f6becffffffaf382b3e46c2633c51e00f396d92e93b4764353a3a520c3fb371203d00c0db3c00000000000000000200"
         "0000000000c0db3c1b6ffb423300c40002001b6ffb42a2c6f7425e6bf742112f7e42b1015542524d8f40f689343d00175f769d"),
        ("05149b306becffffffaf382b3e46c2633c51e00f392f20ab3c4764353a3a520c3fb371203d0000004040ce104000000000a400"
         "0e000000408d824076efff423100c400030076efff421696ff4209bf8942a22a6b424c6c30415fe3d540a981d44000175d769d"),
        ("0594ec316becffffffaf382b3e46c2633c51e00f392f20ab3cda39013e3a520c3fb371203da02d0d40e00a4f40c8f28b41a600"
         "11000d00d879b74146ba16433200c400040046ba16431596c54253d0b34202383f4289e82f4294c12f429557184200175e769d"),
        ("05143e336becffffffaf382b3e46c2633c51e00f392f20ab3cda39013ef0129f3bb371203d0000803f005edb3e000000001f00"
         "04000000c0e3893fa4bdc7423300c4000500a4bdc742eb0db642f88344427b473542b3203542bdd31d424820c73f00175f769d"),
        ("05948f346becffffffaf382b3e46c2633c51e00f392f20ab3cda39013ef0129f3bbd8f4c3c0000803f40e6f93f000000003c00"
         "0d00000000cf364063c4bb423300c400060063c4bb42440552422bf94242e5d24242efcf2b4219b6b04045187f4000175f769d"),
        ("0514e1356becffffff07d1273e46c2633c51e00f392f20ab3cda39013ef0129f3bbd8f4c3c0000803fa003d740313d05422a00"
         "0f001400207c2242b240ba423200c4000000b240ba42c9ddb3428acdb3424a09aa4239fb5442c4c34f42373b424200175e769d"),
        ("058cf0356becffffff07d1273eff62383a51e00f392f20ab3cda39013ef0129f3bbd8f4c3c008c263e00000000000000002600"
         "00000000008c263e0f31b4423100c40001010f31b442d020b442555eaa422cbc5542ae85504290ff4242004d673e00175d769d"),
    )
]


def test_the_exertion_of_seven_days_follows_from_the_day_before() -> None:
    """Each day's figure is what the day before said would be left, and what that day added."""
    answers = [b"\x0d\x00\x05" + record for record in EXERTION_LOG]  # the last two bytes are made up
    assert {len(answer) for answer in answers} == {105}
    days = [parse_exertion_summary_0022(answer) for answer in answers]
    assert [day.week_score for day in days] == [169.671, 125.717, 127.968, 150.728] + [99.87, 93.884, 93.126, 90.096]
    assert [day.exertion_score for day in days] == [2.122, 0.027, 4.08, 22.934] + [1.077, 2.856, 40.621, 0.163]
    assert {day.max_hr_bpm for day in days} == {196}
    assert [day.resting_hr_bpm for day in days] == [53, 51, 49, 50, 51, 51, 50, 49]
    for before, today, day in zip(EXERTION_LOG, EXERTION_LOG[1:], days[1:], strict=False):
        will_be_left = struct.unpack_from("<f", before, 73)[0]
        added, total = struct.unpack_from("<ff", today, 55)
        assert total == pytest.approx(will_be_left + added, abs=0.0001)
        assert day.week_score == pytest.approx(total, abs=0.001)


def test_the_exertion_of_seven_days_is_left_out_when_the_answer_disagrees_with_itself() -> None:
    answer = bytearray(b"\x0d\x00\x05" + EXERTION_LOG[-1])
    struct.pack_into("<f", answer, 72, 50.0)
    day = parse_exertion_summary_0022(bytes(answer))
    assert day is not None and day.week_score is None and day.exertion_score == 0.163
    struct.pack_into("<ff", answer, 58, 0.163, math.nan)
    struct.pack_into("<f", answer, 72, math.nan)
    assert parse_exertion_summary_0022(bytes(answer)).week_score is None
    short = parse_exertion_summary_0022(b"\x0d\x00\x05" + EXERTION_LOG[-1][:69])
    assert short is not None and short.week_score is None and short.resting_hr_bpm == 49

    # Minute records & unknown category fallback -> "unknown" enum option
    mins = parse_minute_records_01(
        bytes.fromhex(
            "760000ff05000000"  # charging_off_wrist
            "705a0d6505030000"  # active (moving)
            "7000006005070000"  # resting_awake (cat 0x70, intensity=0, steps=0)
            "530000ff05000000"  # unworn (low nibble 0x03)
            "9910005505030000"  # unknown category fallback
        )
    )
    assert len(mins) == 5
    assert mins[0].worn_on_wrist is False and mins[0].activity_state == "charging_off_wrist"
    assert mins[1].worn_on_wrist is True and mins[1].activity_state == "active"
    assert mins[2].worn_on_wrist is True and mins[2].activity_state == "resting_awake"
    assert mins[3].worn_on_wrist is False and mins[3].activity_state == "unworn"
    assert mins[4].activity_state == "unknown"

    assert parse_latest_stress_13(bytes.fromhex("ffffffff36ff")) == 54

    # 0x4C zlib valid + bounded zip-bomb rejection
    comp = zlib.compress(struct.pack("<IBIB", 1797118991, 108, 1797118992, 110))
    assert parse_zlib_1s_hr_4c(comp) == [(1797118991, 108), (1797118992, 110)]
    bomb = zlib.compress(b"\x00" * 400000)
    with pytest.raises(ValueError, match="safety cap"):
        parse_zlib_1s_hr_4c(bomb)

    assert parse_sleep_event_001d(b"\x06\x01") is True
    assert parse_sleep_event_001d(b"\x06\x00") is False
    assert build_find_band_001a(True) == b"\x03"
    assert build_find_band_001a(False) == b"\x06"


def test_minute_category_wear_and_sleep_flags() -> None:
    """Category byte = movement class (high nibble) + wear/sleep flag (low nibble), as logged by FW 3.3.6.5."""
    # Asleep: flag 0x8 on any movement class, with or without a heart-rate reading for that minute
    for cat in (0x78, 0x58, 0x68):
        assert classify_minute_category(cat, 58, 4, 0) == ("sleeping", True)
    assert classify_minute_category(0x78, 0xFF, 0, 0) == ("sleeping", True)

    # Not worn (flag 0x3) and on the charger (flag 0x6) win over the movement class and the HR byte
    for cat in (0x73, 0x43, 0x53, 0x63):
        assert classify_minute_category(cat, 101, 25, 8) == ("unworn", False)
    for cat in (0x76, 0x56):
        assert classify_minute_category(cat, 0xFF, 0, 0) == ("charging_off_wrist", False)

    # Worn and awake (flag 0x0): 0x40 is brisk movement, never sleep
    assert classify_minute_category(0x40, 102, 75, 17) == ("active", True)
    assert classify_minute_category(0x50, 80, 20, 0) == ("resting_awake", True)
    assert classify_minute_category(0x60, 84, 37, 4) == ("resting_awake", True)
    assert classify_minute_category(0x70, 76, 26, 3) == ("active", True)
    assert classify_minute_category(0x70, 99, 92, 0) == ("active", True)
    assert classify_minute_category(0x70, 60, 0, 0) == ("resting_awake", True)
    # Lying awake between two sleep runs: a few counts of wrist movement, no steps
    assert classify_minute_category(0x70, 58, 9, 0) == ("resting_awake", True)
    assert classify_minute_category(0x50, 0xFF, 0, 0) == ("unworn", False)

    # Codes never seen on the strap stay visible as "unknown" instead of being guessed at
    assert classify_minute_category(0x10, 70, 0, 0) == ("unknown", True)
    assert classify_minute_category(0x71, 70, 0, 0) == ("unknown", True)

    night = parse_minute_records_01(
        bytes.fromhex(
            "5011004705110000"  # still, awake
            "5800004705370000"  # first sleep minute, still carrying the awake class
            "7804004905378080"  # asleep
            "7800003605378080"  # asleep
            "7012003c05198080"  # brief stir, lying still
            "7800003a05378080"  # asleep again
            "4057115005070000"  # up and walking
        )
    )
    assert [m.activity_state for m in night] == [
        "resting_awake",
        "sleeping",
        "sleeping",
        "sleeping",
        "resting_awake",
        "sleeping",
        "active",
    ]
    assert all(m.worn_on_wrist for m in night)
    assert [m.category for m in night] == [0x50, 0x58, 0x78, 0x78, 0x70, 0x78, 0x40]
    assert night[2].heart_rate_bpm == 73 and night[2].movement_intensity == 4


def test_4b_start_header_timestamp() -> None:
    reply = b"\x10\x01\x01" + struct.pack("<I", 120) + struct.pack("<HBBBBBbB", 2026, 12, 14, 15, 55, 0, -20, 0)
    parsed = parse_4b_start_header(reply)
    assert parsed is not None
    count, first = parsed
    assert count == 120
    assert first == dt.datetime(2026, 12, 14, 15, 55, tzinfo=dt.timezone(dt.timedelta(hours=-5)))
    assert first.utcoffset() == dt.timedelta(hours=-5)

    assert parse_4b_start_header(reply[:14]) is None
    assert parse_4b_start_header(b"\x10\x02\x01" + reply[3:]) is None
    bad_month = b"\x10\x01\x01" + struct.pack("<I", 1) + struct.pack("<HBBBBBbB", 2026, 13, 1, 0, 0, 0, 0, 0)
    assert parse_4b_start_header(bad_month) is None


def test_manifest_and_translations_parity() -> None:
    manifest = json.loads((PROTO_DIR / "manifest.json").read_text())
    keys = list(manifest.keys())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])

    strings_raw = (PROTO_DIR / "strings.json").read_text()
    en_raw = (PROTO_DIR / "translations" / "en.json").read_text()
    assert strings_raw == en_raw

    # Check timezone offset quarter-hour encoding independent of OS timezone
    tz_plus2 = dt.timezone(dt.timedelta(hours=2))
    sample_dt = dt.datetime(2026, 12, 12, 9, 30, 15, tzinfo=tz_plus2)
    off = sample_dt.utcoffset() or dt.timedelta(0)
    assert int(off.total_seconds() // 900) == 8
