#!/usr/bin/env python3
"""Pre-publish privacy and secret audit for ha-amazfit-helio-ble.

Fails (exit code 1) if ANY file in this repository contains:
  1. Raw capture / firmware / key / slicer file types (.bin, .elf, .pem, .key, .crt, .pklg, .pcap, .pcapng)
  2. JPEG EXIF / XMP / IPTC / COM metadata segments or PNG text/EXIF/timestamp chunks
  3. Local filesystem home paths (/Users/<name>, /home/<name>, C:\\Users\\<name>)
  4. Real MAC addresses (other than 00:00:00:00:00:00 and the two made-up test addresses), 32-hex-character BLE auth keys
     (other than the synthetic test vector 000102030405060708090a0b0c0d0e0f), latitude/longitude pairs,
     PEM headers, private LAN IPv4 addresses, or any value listed in an external --private-values file.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_SUFFIXES = {
    ".bin", ".elf", ".hex", ".pem", ".crt", ".key", ".der", ".p12", ".pfx",
    ".3mf", ".gcode", ".pklg", ".pcap", ".pcapng", ".token",
}

ALLOWED_SYNTHETIC_HEX32 = {
    # Made-up keys used by the setup tests.
    "00112233445566778899aabbccddeeff",
    "ffeeddccbbaa99887766554433221100",
    "000102030405060708090a0b0c0d0e0f",
    "0x000102030405060708090a0b0c0d0e0f",
    "00000000000000000000000000000000",
}

TEXT_PATTERNS = [
    ("Local user home path", re.compile(r"(/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|C:\\\\Users\\\\[A-Za-z0-9._-]+)")),
    ("PEM certificate or private key", re.compile(r"-----BEGIN [A-Z0-9 ]+-----")),
    ("Hardware MAC address", re.compile(r"\b(?!00:00:00:00:00:00|AA:BB:CC:00:11:22|AA:BB:CC:33:44:55)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.I)),
    ("Latitude/longitude pair", re.compile(r"[-+]?\d{1,2}\.\d{4,}\s*,\s*[-+]?\d{1,3}\.\d{4,}")),
    ("Private LAN IPv4 address", re.compile(r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")),
]

HEX32_RE = re.compile(r"(?<![0-9a-fA-F-])(?:0x)?[0-9a-fA-F]{32}(?![0-9a-fA-F-])")

PRIVATE_VALUES: set[str] = set()
PNG_FORBIDDEN_CHUNKS = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}


def check_jpeg_clean(path: Path) -> list[str]:
    data = path.read_bytes()
    if not data.startswith(b"\xff\xd8"):
        return [f"{path.relative_to(ROOT)}: invalid JPEG header"]
    issues = []
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker in (0xD9, 0xDA):
            break
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
        payload = data[i + 4 : i + 2 + seg_len]
        if marker == 0xE1 and (payload.startswith(b"Exif") or b"ns.adobe.com" in payload):
            issues.append(f"{path.relative_to(ROOT)}: contains JPEG APP1 EXIF/XMP metadata")
        elif marker == 0xED:
            issues.append(f"{path.relative_to(ROOT)}: contains JPEG APP13 IPTC metadata")
        elif marker == 0xFE:
            issues.append(f"{path.relative_to(ROOT)}: contains JPEG COM comment segment")
        i += 2 + seg_len
    return issues


def check_png_clean(path: Path) -> list[str]:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return [f"{path.relative_to(ROOT)}: invalid PNG header"]
    issues = []
    i = 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i : i + 4])[0]
        ctype = data[i + 4 : i + 8]
        if ctype in PNG_FORBIDDEN_CHUNKS:
            issues.append(f"{path.relative_to(ROOT)}: contains PNG {ctype.decode('ascii')} metadata chunk")
        i += 12 + length
        if ctype == b"IEND":
            break
    return issues


def check_text_file(path: Path, check_generic: bool = True) -> list[str]:
    issues = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if check_generic:
            for label, pat in TEXT_PATTERNS:
                m = pat.search(line)
                if m:
                    issues.append(f"{path.relative_to(ROOT)}:{lineno}: {label} -> '{m.group(0)}'")
            for m32 in HEX32_RE.finditer(line):
                tok32 = m32.group(0).lower()
                if tok32 not in ALLOWED_SYNTHETIC_HEX32:
                    issues.append(f"{path.relative_to(ROOT)}:{lineno}: Potential 16-byte hex key -> '{m32.group(0)}'")
        low_line = line.lower()
        for tok in re.findall(r"[a-z0-9_.@:/~-]{4,}", low_line):
            if tok in PRIVATE_VALUES or tok.strip(".-_:/") in PRIVATE_VALUES:
                issues.append(f"{path.relative_to(ROOT)}:{lineno}: matched a private value")
        for value in PRIVATE_VALUES:
            if len(value) >= 8 and value in low_line:
                issues.append(f"{path.relative_to(ROOT)}:{lineno}: private value substring match")
                break
    return issues


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--private-values",
        default=os.environ.get("AUDIT_PRIVATE_VALUES"),
        help="file kept OUTSIDE the repository, one private value per line",
    )
    args = ap.parse_args()
    if args.private_values:
        pv = Path(args.private_values).expanduser()
        if ROOT in pv.resolve().parents:
            print("the private-values file must live outside the repository", file=sys.stderr)
            return 2
        PRIVATE_VALUES.update(v.strip().lower() for v in pv.read_text().splitlines() if len(v.strip()) >= 4)
    else:
        print("note: no --private-values file given; only generic patterns are checked", file=sys.stderr)

    failures: list[str] = []
    checked = 0
    for p in sorted(ROOT.rglob("*")):
        if p.is_dir() or p.name == ".DS_Store" or "__pycache__" in p.parts or ".git" in p.parts or ".pytest_cache" in p.parts:
            continue
        checked += 1
        suf = p.suffix.lower()
        if suf in FORBIDDEN_SUFFIXES:
            failures.append(f"{p.relative_to(ROOT)}: forbidden file extension '{suf}'")
            continue
        if "secret" in p.name.lower() and p.name != "audit_no_secrets.py":
            failures.append(f"{p.relative_to(ROOT)}: forbidden filename containing 'secret'")
            continue
        if suf in (".jpg", ".jpeg"):
            failures.extend(check_jpeg_clean(p))
        elif suf == ".png":
            failures.extend(check_png_clean(p))
        else:
            is_self = p.resolve() == Path(__file__).resolve()
            failures.extend(check_text_file(p, check_generic=not is_self))

    if failures:
        print(f"AUDIT FAILED ({len(failures)} issue(s) across {checked} files):", file=sys.stderr)
        for item in failures:
            print(f"  [FAIL] {item}", file=sys.stderr)
        return 1

    print(
        f"AUDIT PASSED: {checked} files, {len(PRIVATE_VALUES)} private values checked, "
        "0 pattern hits, 0 image metadata, 0 raw binaries."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
