#!/usr/bin/env python3
"""Amazfit Helio Strap (Model A2445) BLE + iOS BTPacketLogger + Zepp OS Bench Probe.

Subcommands:
  scan             Passive BLE advertisement capture + optional external marker log tail
  gatt             Unpaired GATT dump + 0x180A firmware/hardware info + optional 0x2A37 HR stream
  check-iphone     Verify USB lockdownd + com.apple.bluetooth.BTPacketLogger on attached iOS device
  sniff-ios        Stream iOS HCI (.pklg) + host BLE adverts + optional marker log simultaneously
  parse-pklg       Dissect ATT writes/notifies from .pklg via tshark and reassemble Zepp OS 0x03 chunks
  live-session     Authenticate directly to the Helio Strap via NIST B-163 ECDH + 16B auth_key (no app)
  hackrf-ble-check Verify 2400-2485 MHz RX-only spectrum sweep on HackRF One (amp=0, ant_pwr=0)
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROTO_DIR = ROOT / "custom_components" / "amazfit_helio_ble"
if str(PROTO_DIR) not in sys.path:
    sys.path.insert(0, str(PROTO_DIR))

from protocol import (  # noqa: E402
    ENDPOINT_AUTH,
    ENDPOINT_BATTERY,
    ENDPOINT_FIND_DEVICE,
    ENDPOINT_HEART_RATE,
    ENDPOINT_SERVICES,
    ENDPOINT_STEPS,
    HELIO_DEFAULT_NAME,
    HELIO_MFG_PREFIX,
    HUAMI_COMPANY_ID,
    HUAMI_COMPANY_ID_BE,
    KNOWN_ENDPOINT_NAMES,
    UUID_CHAR_CHUNKED_READ,
    UUID_CHAR_CHUNKED_WRITE,
    UUID_CHAR_HEART_RATE_MEAS,
    UUID_SVC_HUAMI_FEE0,
    UUID_SVC_HUAMI_FEE1,
    ZeppAuthSession,
    ZeppChunkCodec,
    build_find_band_001a,
    parse_activity_0016,
    parse_auth_key_hex,
    parse_battery_0029,
    parse_ble_heart_rate_measurement,
    parse_service_directory_0000,
    parse_sleep_event_001d,
)


def _ts() -> str:
    return dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _iso_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def is_helio_adv(
    name: str | None,
    service_uuids: list[str],
    manufacturer_data: dict[int, bytes],
    match_all: bool = False,
) -> tuple[bool, str]:
    nm = (name or "").strip()
    if nm == HELIO_DEFAULT_NAME or "helio strap" in nm.lower():
        return True, f"name:{nm}"
    for cid in (HUAMI_COMPANY_ID, HUAMI_COMPANY_ID_BE):
        if cid in manufacturer_data and manufacturer_data[cid].startswith(HELIO_MFG_PREFIX):
            return True, f"helio_mfg:0x{cid:04X}"
    uuids_low = {u.lower() for u in service_uuids}
    if not nm and (UUID_SVC_HUAMI_FEE0 in uuids_low or UUID_SVC_HUAMI_FEE1 in uuids_low):
        if HUAMI_COMPANY_ID in manufacturer_data:
            return True, "svc:fee0+0x0157"
    if match_all:
        return True, "all"
    return False, ""


async def tail_marker_log(
    log_path: Path, stop_ev: asyncio.Event, sink: list[dict[str, Any]], fp: Any
) -> None:
    if not log_path.exists():
        return
    with log_path.open("r", encoding="utf-8", errors="replace") as f:
        f.seek(0, os.SEEK_END)
        while not stop_ev.is_set():
            line = f.readline()
            if line:
                txt = line.strip()
                if txt:
                    rec = {
                        "ts": _ts(),
                        "utc": _iso_utc(),
                        "epoch": round(time.time(), 3),
                        "event": "marker",
                        "raw": txt,
                    }
                    print(f"[{rec['ts']}] *** [MARKER] {txt} ***", flush=True)
                    sink.append(rec)
                    if fp:
                        fp.write(json.dumps(rec) + "\n")
                        fp.flush()
            else:
                await asyncio.sleep(0.12)


async def cmd_scan(
    duration: float, marker_log: Path | None, out_path: Path | None, match_all: bool
) -> None:
    from bleak import BleakScanner

    records: list[dict[str, Any]] = []
    fp = out_path.open("a", encoding="utf-8") if out_path else None
    stop_ev = asyncio.Event()

    def cb(dev: Any, adv: Any) -> None:
        nm = adv.local_name or dev.name or ""
        ok, reason = is_helio_adv(nm, adv.service_uuids, adv.manufacturer_data, match_all)
        if not ok:
            return
        mfg = {f"0x{k:04X}": v.hex() for k, v in adv.manufacturer_data.items()}
        svc_data = {k: v.hex() for k, v in adv.service_data.items()}
        rec = {
            "ts": _ts(),
            "utc": _iso_utc(),
            "epoch": round(time.time(), 3),
            "event": "ble_adv",
            "match": reason,
            "address": dev.address,
            "rssi": adv.rssi,
            "name": nm,
            "uuids": sorted(adv.service_uuids),
            "mfg": mfg,
            "svc_data": svc_data,
        }
        print(
            f"[{rec['ts']}] ADV ({reason}) RSSI={adv.rssi:4d} name={nm!r} uuids={rec['uuids']} mfg={mfg}",
            flush=True,
        )
        records.append(rec)
        if fp:
            fp.write(json.dumps(rec) + "\n")
            fp.flush()

    print(
        f"[{_ts()}] Scanning for Amazfit Helio Strap ({duration:.0f}s): "
        f"Name='{HELIO_DEFAULT_NAME}', CID=0x0157, UUIDs=[FEE0, FEE1]..."
    )
    marker_task = (
        asyncio.create_task(tail_marker_log(marker_log, stop_ev, records, fp))
        if marker_log
        else None
    )
    try:
        async with BleakScanner(detection_callback=cb):
            await asyncio.sleep(duration)
    finally:
        stop_ev.set()
        if marker_task:
            await marker_task
        if fp:
            fp.close()
    print(f"[{_ts()}] Scan complete: {len(records)} events recorded.")


async def _find_helio_device(wait: float, address: str | None) -> Any:
    from bleak import BleakScanner

    found_dev: Any = None
    found_ev = asyncio.Event()

    def cb(dev: Any, adv: Any) -> None:
        nonlocal found_dev
        if address and dev.address.lower() == address.lower():
            found_dev = dev
            found_ev.set()
            return
        if not address:
            nm = adv.local_name or dev.name or ""
            ok, _ = is_helio_adv(nm, adv.service_uuids, adv.manufacturer_data, False)
            if ok:
                found_dev = dev
                found_ev.set()

    async with BleakScanner(detection_callback=cb):
        try:
            await asyncio.wait_for(found_ev.wait(), timeout=wait)
        except asyncio.TimeoutError:
            return None
    return found_dev


async def cmd_gatt(wait: float, address: str | None, out_path: Path | None, listen_hr: float) -> None:
    from bleak import BleakClient

    print(f"[{_ts()}] Waiting up to {wait:.0f}s for Amazfit Helio Strap...")
    dev = await _find_helio_device(wait, address)
    if dev is None:
        print(f"[{_ts()}] No Helio Strap advertisement seen within {wait:.0f}s.")
        return

    print(f"[{_ts()}] Connecting (read-only GATT discovery) to {dev.name or '<unnamed>'}...")
    dump: dict[str, Any] = {"utc": _iso_utc(), "name": dev.name, "services": []}
    async with BleakClient(dev, timeout=15.0) as client:
        for svc in client.services:
            s_entry: dict[str, Any] = {
                "uuid": svc.uuid,
                "description": svc.description,
                "characteristics": [],
            }
            print(f"  SERVICE {svc.uuid} ({svc.description})")
            for ch in svc.characteristics:
                val_hex = None
                val_ascii = None
                if "read" in ch.properties and svc.uuid.startswith("0000180"):
                    try:
                        raw = bytes(await client.read_gatt_char(ch.uuid))
                        val_hex = raw.hex()
                        val_ascii = raw.decode("utf-8", errors="replace")
                    except Exception as exc:
                        val_hex = f"ERR:{exc}"
                print(f"    CHAR {ch.uuid} props={ch.properties} val={val_hex} ({val_ascii})")
                s_entry["characteristics"].append(
                    {
                        "uuid": ch.uuid,
                        "handle": ch.handle,
                        "properties": list(ch.properties),
                        "read_hex": val_hex,
                    }
                )
            dump["services"].append(s_entry)

        if listen_hr > 0:
            print(f"[{_ts()}] Subscribing to standard BLE Heart Rate (0x2A37) for {listen_hr:.0f}s...")

            def _on_hr(_: Any, data: bytearray) -> None:
                sample = parse_ble_heart_rate_measurement(bytes(data))
                print(
                    f"[{_ts()}] HR 0x2A37: {sample.bpm} BPM | contact={sample.sensor_contact} "
                    f"| RR_ms={sample.rr_intervals_ms} | RMSSD_ms={sample.rmssd_ms}",
                    flush=True,
                )

            await client.start_notify(UUID_CHAR_HEART_RATE_MEAS, _on_hr)
            await asyncio.sleep(listen_hr)
            await client.stop_notify(UUID_CHAR_HEART_RATE_MEAS)

    if out_path:
        out_path.write_text(json.dumps(dump, indent=2) + "\n", encoding="utf-8")
        print(f"[{_ts()}] Saved GATT table -> {out_path}")


def cmd_check_iphone() -> None:
    exe = os.environ.get("IOS_PYTHON", "python3")
    code = (
        "from pymobiledevice3.lockdown import create_using_usbmux\n"
        "ld = create_using_usbmux()\n"
        "print('iPhone connected via USB: iOS', ld.product_version)\n"
        "s = ld.start_lockdown_service('com.apple.bluetooth.BTPacketLogger')\n"
        "print('BTPacketLogger service: READY')\n"
        "s.close()\n"
    )
    subprocess.run([exe, "-c", code], check=True)


async def cmd_sniff_ios(
    duration: float, marker_log: Path | None, pklg_out: Path, adv_out: Path | None
) -> None:
    exe = os.environ.get("IOS_PYTHON", "python3")
    helper = (
        "import struct, sys, time\n"
        "from pymobiledevice3.lockdown import create_using_usbmux\n"
        "out_p, dur = sys.argv[1], float(sys.argv[2])\n"
        "ld = create_using_usbmux()\n"
        "svc = ld.start_lockdown_service('com.apple.bluetooth.BTPacketLogger')\n"
        "sock = getattr(svc, 'service', svc).socket\n"
        "sock.settimeout(1.0)\n"
        "t_end = time.time() + dur\n"
        "buf = bytearray()\n"
        "pkts = 0\n"
        "with open(out_p, 'wb') as f:\n"
        "    while time.time() < t_end:\n"
        "        try:\n"
        "            chunk = sock.recv(65536)\n"
        "            if not chunk: break\n"
        "            buf.extend(chunk)\n"
        "            while len(buf) >= 2:\n"
        "                plen = struct.unpack_from('<H', buf, 0)[0]\n"
        "                if len(buf) < 2 + plen: break\n"
        "                f.write(buf[2:2+plen])\n"
        "                del buf[:2+plen]\n"
        "                pkts += 1\n"
        "            f.flush()\n"
        "        except TimeoutError:\n"
        "            continue\n"
        "print(f'BTPacketLogger wrote {pkts} HCI records -> {out_p}')\n"
    )
    print(f"[{_ts()}] Starting iOS USB BTPacketLogger ({duration:.0f}s) -> {pklg_out}")
    proc = await asyncio.create_subprocess_exec(exe, "-c", helper, str(pklg_out), str(duration))
    try:
        await cmd_scan(duration, marker_log, adv_out, False)
    finally:
        await proc.wait()


def cmd_parse_pklg(pklg_path: Path) -> None:
    """Extract ATT writes/notifies from .pklg and reassemble plaintext Zepp OS 0x03 chunked frames."""
    res = subprocess.run(
        [
            "tshark",
            "-r",
            str(pklg_path),
            "-Y",
            "btatt.opcode in {0x12, 0x52, 0x1b, 0x1d, 0x0b}",
            "-T",
            "fields",
            "-e",
            "frame.time_relative",
            "-e",
            "btatt.opcode",
            "-e",
            "btatt.handle",
            "-e",
            "btatt.value",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    tx_codec = ZeppChunkCodec(mtu=247, extended_flags=True)
    rx_codec = ZeppChunkCodec(mtu=247, extended_flags=True)
    att_rows = 0
    zepp_msgs = 0
    endpoints_seen: dict[str, int] = {}

    for ln in res.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) < 4 or not parts[3]:
            continue
        att_rows += 1
        t_rel, opcode, handle, hex_val = parts[0], parts[1], parts[2], parts[3].replace(":", "")
        raw = bytes.fromhex(hex_val)
        is_write = opcode.lower() in ("0x12", "0x52")
        direction = "TX_WRITE" if is_write else "RX_NOTIFY"

        if raw and raw[0] == 0x03:
            codec = tx_codec if is_write else rx_codec
            try:
                flags = raw[1]
                encrypted = bool(flags & 0x08)
                first = bool(flags & 0x01)
                if first and len(raw) >= 11:
                    plen = int.from_bytes(raw[5:9], "little")
                    ep = int.from_bytes(raw[9:11], "little")
                    ep_name = KNOWN_ENDPOINT_NAMES.get(ep, "zepp_endpoint")
                    key_lbl = f"0x{ep:04X} ({ep_name})"
                    endpoints_seen[key_lbl] = endpoints_seen.get(key_lbl, 0) + 1
                    if encrypted:
                        zepp_msgs += 1
                        print(
                            f"[{float(t_rel):8.3f}s] {direction:9s} h={handle} "
                            f"EP=0x{ep:04X} ({ep_name}) ENCRYPTED plain_len={plen}"
                        )
                        continue
                if not encrypted:
                    msg = codec.decode_chunk(raw)
                    if msg is not None:
                        zepp_msgs += 1
                        ep_name = KNOWN_ENDPOINT_NAMES.get(msg.endpoint, "zepp_endpoint")
                        preview = msg.payload[:24].hex()
                        print(
                            f"[{float(t_rel):8.3f}s] {direction:9s} h={handle} "
                            f"EP=0x{msg.endpoint:04X} ({ep_name}) PLAIN len={len(msg.payload)} hex={preview}"
                        )
            except Exception as exc:
                print(f"[{float(t_rel):8.3f}s] {direction:9s} chunk parse note: {exc}")

    print(f"\nParsed {att_rows} ATT data PDUs, {zepp_msgs} Zepp OS multiplexed messages.")
    print("Endpoints observed:", json.dumps(endpoints_seen, indent=2))


async def cmd_live_session(
    auth_key_str: str | None, wait: float, address: str | None, duration: float, buzz: bool
) -> None:
    """Connect directly to Amazfit Helio Strap without Zepp app, authenticate via B-163 ECDH, read sensors & buzz."""
    from bleak import BleakClient

    raw_key = auth_key_str or os.environ.get("HELIO_AUTH_KEY", "")
    if not raw_key:
        raise RuntimeError("Provide --auth-key or set HELIO_AUTH_KEY in the environment.")
    auth_key = parse_auth_key_hex(raw_key)
    dev = await _find_helio_device(wait, address)
    if dev is None:
        raise RuntimeError(f"Helio Strap not seen within {wait:.0f}s")

    print(f"[{_ts()}] Connecting to {dev.name or 'Helio Strap'} for standalone local Zepp OS session...")
    bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(coro: Any) -> None:
        t = asyncio.create_task(coro)
        bg_tasks.add(t)
        t.add_done_callback(bg_tasks.discard)

    async with BleakClient(dev, timeout=15.0) as client:
        codec = ZeppChunkCodec(mtu=23, extended_flags=True)
        auth = ZeppAuthSession(auth_key)
        auth_done = asyncio.Event()
        write_lock = asyncio.Lock()
        encrypted_endpoints: dict[int, bool] = {
            ENDPOINT_BATTERY: False,
            ENDPOINT_FIND_DEVICE: True,
            ENDPOINT_STEPS: False,
            ENDPOINT_HEART_RATE: False,
        }

        async def send_zepp(ep: int, payload: bytes, encrypt: bool | None = None) -> None:
            use_enc = encrypted_endpoints.get(ep, False) if encrypt is None else encrypt
            async with write_lock:
                for ch in codec.encode_message(ep, payload, encrypt=use_enc):
                    await client.write_gatt_char(UUID_CHAR_CHUNKED_WRITE, ch, response=False)

        def on_chunk_notify(_: Any, raw_ba: bytearray) -> None:
            raw = bytes(raw_ba)
            if not raw or raw[0] == 0x04:
                return
            try:
                msg = codec.decode_chunk(raw)
            except Exception as exc:
                print(f"[{_ts()}] Chunk decode error: {exc}", flush=True)
                return
            if msg is None:
                return
            if msg.needs_ack:
                ack = codec.build_ack(msg.handle, msg.last_count)
                _spawn(client.write_gatt_char(UUID_CHAR_CHUNKED_READ, ack, response=False))
            ep_name = KNOWN_ENDPOINT_NAMES.get(msg.endpoint, "unknown")
            print(
                f"[{_ts()}] RX EP=0x{msg.endpoint:04X} ({ep_name}) enc={msg.encrypted} len={len(msg.payload)}",
                flush=True,
            )

            if msg.endpoint == ENDPOINT_AUTH:
                step2 = auth.handle_auth_payload(msg.payload)
                if step2 is not None and auth.session_key is not None:
                    codec.set_session_encryption(auth.enc_seq_nr, auth.session_key)
                    _spawn(send_zepp(ENDPOINT_AUTH, step2, encrypt=False))
                elif auth.authenticated:
                    print(f"[{_ts()}] *** STANDALONE LOCAL ECDH B-163 AUTHENTICATION SUCCEEDED! ***", flush=True)
                    auth_done.set()
            elif msg.endpoint == ENDPOINT_SERVICES:
                svcs = parse_service_directory_0000(msg.payload)
                for ep_id, is_enc in svcs:
                    encrypted_endpoints[ep_id] = is_enc
                print(
                    f"[{_ts()}] Supported Zepp OS Endpoints ({len(svcs)}): "
                    + ", ".join(f"0x{e:04X}({'enc' if c else 'plain'})" for e, c in svcs),
                    flush=True,
                )
            elif msg.endpoint == ENDPOINT_BATTERY:
                bat = parse_battery_0029(msg.payload)
                print(
                    f"[{_ts()}] BATTERY: {bat.level_pct}% | charging={bat.is_charging} | last_charge={bat.last_charge_pct}%",
                    flush=True,
                )
            elif msg.endpoint == ENDPOINT_STEPS:
                act = parse_activity_0016(msg.payload)
                if act is not None:
                    print(
                        f"[{_ts()}] ACTIVITY: steps={act.steps} | distance={act.distance_m}m | active_cal={act.calories_kcal}kcal",
                        flush=True,
                    )
            elif msg.endpoint == ENDPOINT_HEART_RATE:
                slp = parse_sleep_event_001d(msg.payload)
                if slp is not None:
                    print(f"[{_ts()}] *** SLEEP STATE PUSH: {'FELL ASLEEP' if slp else 'WOKE UP'} ***", flush=True)

        await client.start_notify(UUID_CHAR_CHUNKED_READ, on_chunk_notify)
        print(f"[{_ts()}] Sending Endpoint 0x0082 B-163 ECDH public key...")
        await send_zepp(ENDPOINT_AUTH, auth.build_step1_pubkey_cmd(), encrypt=False)
        await asyncio.wait_for(auth_done.wait(), timeout=10.0)

        await send_zepp(ENDPOINT_SERVICES, b"\x03", encrypt=False)
        await asyncio.sleep(0.5)
        await send_zepp(ENDPOINT_FIND_DEVICE, b"\x01")
        await send_zepp(ENDPOINT_BATTERY, b"\x03")
        await send_zepp(ENDPOINT_STEPS, b"\x03")
        await send_zepp(ENDPOINT_STEPS, b"\x05\x01")

        def on_hr_notify(_: Any, hr_ba: bytearray) -> None:
            sample = parse_ble_heart_rate_measurement(bytes(hr_ba))
            print(
                f"[{_ts()}] *** LIVE WRIST HR (0x2A37): {sample.bpm} BPM | contact={sample.sensor_contact} "
                f"| RR_ms={sample.rr_intervals_ms} | RMSSD={sample.rmssd_ms} ***",
                flush=True,
            )

        await client.start_notify(UUID_CHAR_HEART_RATE_MEAS, on_hr_notify)
        await send_zepp(ENDPOINT_HEART_RATE, b"\x04\x01")

        if buzz:
            print(f"[{_ts()}] Triggering 2.5 s local wrist haptic buzz (Endpoint 0x001A)...")
            await send_zepp(ENDPOINT_FIND_DEVICE, build_find_band_001a(True))
            try:
                await asyncio.sleep(2.5)
            finally:
                await send_zepp(ENDPOINT_FIND_DEVICE, build_find_band_001a(False))

        t_end = time.time() + duration
        while time.time() < t_end:
            await asyncio.sleep(1.0)
            await send_zepp(ENDPOINT_HEART_RATE, b"\x04\x02")

        await send_zepp(ENDPOINT_HEART_RATE, b"\x04\x00")
        await client.stop_notify(UUID_CHAR_HEART_RATE_MEAS)
        await client.stop_notify(UUID_CHAR_CHUNKED_READ)


def cmd_hackrf_ble_check(sweeps: int) -> None:
    res = subprocess.run(
        ["hackrf_sweep", "-a", "0", "-p", "0", "-l", "24", "-g", "24", "-f", "2400:2485", "-N", str(sweeps)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        print("hackrf_sweep error:", res.stderr.strip())
        raise SystemExit(res.returncode)
    lines = [ln for ln in res.stdout.splitlines() if ln.startswith("20")]
    print(f"HackRF One 2.4 GHz RX sweep OK: {len(lines)} sub-band FFT rows captured (amp=0, ant_pwr=0).")
    for ln in lines[:4]:
        print(" ", ln)


def main() -> None:
    ap = argparse.ArgumentParser(description="Amazfit Helio Strap (A2445) BLE + Zepp OS bench probe")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--duration", type=float, default=60.0)
    p_scan.add_argument("--marker-log", type=Path, default=None)
    p_scan.add_argument("--out", type=Path, default=None)
    p_scan.add_argument("--all", action="store_true")

    p_gatt = sub.add_parser("gatt")
    p_gatt.add_argument("--wait", type=float, default=45.0)
    p_gatt.add_argument("--address", type=str, default=None)
    p_gatt.add_argument("--out", type=Path, default=Path(".local-helio-gatt.json"))
    p_gatt.add_argument("--listen-hr", type=float, default=0.0)

    sub.add_parser("check-iphone")

    p_sniff = sub.add_parser("sniff-ios")
    p_sniff.add_argument("--duration", type=float, default=180.0)
    p_sniff.add_argument("--marker-log", type=Path, default=None)
    p_sniff.add_argument("--pklg", type=Path, default=Path(".local-helio-ios.pklg"))
    p_sniff.add_argument("--adv-out", type=Path, default=Path(".local-helio-ios-adv.jsonl"))

    p_parse = sub.add_parser("parse-pklg")
    p_parse.add_argument("pklg", type=Path)

    p_live = sub.add_parser("live-session")
    p_live.add_argument(
        "--auth-key",
        default=None,
        help="32-hex-char (16-byte) Huami auth_key (or set HELIO_AUTH_KEY env var)",
    )
    p_live.add_argument("--wait", type=float, default=30.0)
    p_live.add_argument("--address", type=str, default=None)
    p_live.add_argument("--duration", type=float, default=15.0)
    p_live.add_argument("--buzz", action="store_true", help="Send a 2.5 s wrist haptic vibration buzz")

    p_hrf = sub.add_parser("hackrf-ble-check")
    p_hrf.add_argument("--sweeps", type=int, default=2)

    args = ap.parse_args()
    if args.cmd == "scan":
        asyncio.run(cmd_scan(args.duration, args.marker_log, args.out, args.all))
    elif args.cmd == "gatt":
        asyncio.run(cmd_gatt(args.wait, args.address, args.out, args.listen_hr))
    elif args.cmd == "check-iphone":
        cmd_check_iphone()
    elif args.cmd == "sniff-ios":
        asyncio.run(cmd_sniff_ios(args.duration, args.marker_log, args.pklg, args.adv_out))
    elif args.cmd == "parse-pklg":
        cmd_parse_pklg(args.pklg)
    elif args.cmd == "live-session":
        asyncio.run(cmd_live_session(args.auth_key, args.wait, args.address, args.duration, args.buzz))
    elif args.cmd == "hackrf-ble-check":
        cmd_hackrf_ble_check(args.sweeps)


if __name__ == "__main__":
    main()
