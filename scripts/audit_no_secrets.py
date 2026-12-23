#!/usr/bin/env python3
"""Pre-publish privacy audit: no file may identify a person, a device or a network.

Exits with status 1 if any file in the repository:

1. Has a type that does not belong in a public repository: a capture, a log, a
   key, a certificate, a firmware image, an archive, a slicer project, a
   symbolic link, or any type that is not on the allow-list of text, image and
   model files.
2. Is an image that carries more than pixels. A PNG may hold IHDR, PLTE, tRNS,
   IDAT and IEND chunks only, so text, EXIF, time and ICC chunks are rejected.
   A JPEG may hold the JFIF header, its decoder tables and its scans only, so
   EXIF, XMP, ICC, IPTC and comment segments are rejected. Bad checksums and
   bytes after the end marker are rejected too.
3. Is a binary STL with text in its header, a size that disagrees with its
   triangle count, or attribute bytes that are not zero.
4. Contains, as text: a home directory path, a PEM header, an access token, a
   latitude/longitude pair, a private or carrier-grade NAT IPv4 address, a
   .local or .ts.net host name, a hardware address outside the placeholder
   set, a 32-hex-digit value that is not allow-listed, a UUID that UUID_CHECK
   does not accept, a hex payload listed in PAYLOAD_ADDRESS_RULES whose
   embedded address is not a placeholder, or a match for EXTRA_TEXT_PATTERNS.
5. Contains a value from the private-values file. A value made of hex bytes is
   found in colon, hyphen, bare, spaced and byte-reversed form, any other value
   as written. Binary files are searched for the raw bytes.

Private values (addresses, serial numbers, host and network names) are never
stored in this script, not even hashed. Keep them in a file outside the
repository, one per line, and pass it with --private-values or in the
AUDIT_PRIVATE_VALUES environment variable:

    python scripts/audit_no_secrets.py
    python scripts/audit_no_secrets.py --private-values ../private-values.txt

Exit status: 0 clean, 1 findings, 2 wrong usage or wrong configuration.
"""

import argparse
import os
import pathlib
import re
import struct
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent

# === PER-REPO CONFIG =========================================================
# Edit this block only. Everything below it is the shared core: it is the same
# in every repository and is replaced as a whole when the core is updated.

# Placeholder hardware addresses for tests, fixtures and documentation, in
# lower case with colons. An address also passes when its bytes in reverse
# order are a placeholder, because some payloads carry the address reversed.
ALLOWED_ADDRESSES: set[str] = {"00:00:00:00:00:00"}
ALLOWED_ADDRESS_PREFIXES: tuple[str, ...] = ("aa:bb:cc:",)

# 32-hex-digit values that are public protocol constants or made-up test keys,
# in lower case without a 0x prefix. Besides the all-zero value, these are
# the made-up strap keys of the tests and of docs/02.
ALLOWED_HEX32: set[str] = {
    "00000000000000000000000000000000",
    "000102030405060708090a0b0c0d0e0f",
    "00112233445566778899aabbccddeeff",
    "ffeeddccbbaa99887766554433221100",
}

# How UUIDs are checked.
#   "off"         UUIDs are not checked.
#   "allow-list"  Bluetooth base UUIDs, ALLOWED_UUIDS and ALLOWED_UUID_SUFFIXES
#                 pass. Use it when the repository documents vendor GATT UUIDs.
#   "strict"      Only Bluetooth base UUIDs pass. Both allow-lists are ignored.
# A suffix is a UUID without its first group, for a vendor's whole GATT range.
# The suffix below is the Huami range that the strap's own services use.
UUID_CHECK = "allow-list"
ALLOWED_UUIDS: set[str] = set()
ALLOWED_UUID_SUFFIXES: tuple[str, ...] = ("-0000-3512-2118-0009af100700",)
# Files whose UUIDs are not checked in any mode, as paths from the repository
# root. Only for a dump whose identifiers were replaced by random UUIDs: no
# pattern can tell those from real ones, so check such a file with
# --private-values before publishing.
UUID_EXEMPT_FILES: set[str] = set()

# Hex payloads that carry a hardware address. Each rule is
#   (name, regular expression, byte offset of the address, bytes reversed).
# The expression is matched against lower-case hex with the separators taken
# out, at byte boundaries, so one rule covers a payload written contiguous,
# spaced, colon-separated or split over two lines. It should describe the
# whole payload. The offset counts bytes from the start of the match; a
# negative offset counts back from its end. The six bytes found there must be
# a placeholder address.
#
# The strap's manufacturer data ends with 13 x 0xff, an 0x03 tag and its
# address (docs/01-WIRE-PROTOCOL-SPEC.md, section 1). The byte order of the
# address is not known; a placeholder passes in either order.
PAYLOAD_ADDRESS_RULES: list[tuple[str, str, int, bool]] = [
    ("a Huami advertisement", r"(?:ff){13}03[0-9a-f]{12}", 14, False),
]

# Extra line patterns for this repository: (label, regular expression).
EXTRA_TEXT_PATTERNS: list[tuple[str, str]] = []

# File types, on top of the lists in the shared core. EXTRA_MEDIA_SUFFIXES may
# hold ".gif" and ".mp4", the two other media types the core can check.
EXTRA_FORBIDDEN_SUFFIXES: set[str] = set()
EXTRA_TEXT_SUFFIXES: set[str] = set()
EXTRA_TEXT_NAMES: set[str] = set()
EXTRA_MEDIA_SUFFIXES: set[str] = set()

# Caches and build output that git ignores. They are not audited. Only the
# directories in this repository's .gitignore are listed, so that anything
# git could add is audited.
SKIPPED_DIRS: set[str] = {
    ".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv",
}  # fmt: skip
# File names that are not audited. In a linked worktree .git is a file.
SKIPPED_NAMES: set[str] = {".git", ".DS_Store", ".coverage"}
# Directories that must not exist at all. Do not also list them above.
FORBIDDEN_DIRS: set[str] = set()

# The one file, besides this script, whose name may contain "secret". This
# repository has none, so the name is left empty.
SECRETS_EXAMPLE_NAME = ""

# === END OF PER-REPO CONFIG ==================================================

FORBIDDEN_SUFFIXES = {
    # firmware, flash and fuse dumps
    ".bin", ".elf", ".hex", ".uf2", ".img", ".dump",
    # certificates, keys and tokens
    ".pem", ".crt", ".cer", ".key", ".der", ".p12", ".pfx", ".token",
    # captures and logs
    ".pcap", ".pcapng", ".btsnoop", ".pklg", ".sal", ".sr", ".logicdata",
    ".jsonl", ".ndjson", ".log", ".har", ".nfc", ".cfile", ".iq", ".sigmf-data",
    # slicer and printer projects, which embed machine names and paths
    ".3mf", ".gcode", ".bgcode",
    # archives
    ".zip", ".tar", ".gz", ".tgz", ".7z",
}  # fmt: skip
OTHER_IMAGE_SUFFIXES = {
    ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif",
}  # fmt: skip
TEXT_SUFFIXES = {
    ".md", ".py", ".yaml", ".yml", ".toml", ".txt", ".json", ".cfg", ".ini",
    ".js", ".mjs", ".cjs", ".css", ".html", ".h", ".c", ".cpp", ".sh", ".patch",
    ".diff",
}  # fmt: skip
TEXT_NAMES = {
    "LICENSE", ".gitignore", ".gitattributes", ".gitkeep", ".editorconfig",
    "py.typed",
}  # fmt: skip

TEXT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Local user home path",
        re.compile(
            r"(/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+"
            r"|[A-Za-z]:\\+Users\\+[A-Za-z0-9._-]+)"
        ),
    ),
    (
        "Latitude/longitude pair",
        re.compile(r"[-+]?\d{1,2}\.\d{4,}\s*,\s*[-+]?\d{1,3}\.\d{4,}"),
    ),
    (
        "Private LAN or CGNAT IPv4 address",
        re.compile(
            r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
        ),
    ),
    (
        "Local mDNS or Tailscale hostname",
        re.compile(r"\b[a-z0-9][a-z0-9-]{1,40}\.(?:local|ts\.net)\b", re.IGNORECASE),
    ),
]
# Matches for these are reported without the matched text.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PEM certificate or private key", re.compile(r"-----BEGIN [A-Z0-9 ]+-----")),
    (
        "Access token",
        re.compile(
            r"\b(?:eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
            r"|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{36,})"
        ),
    ),
]

ADDRESS_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Za-z])"
)
HEX32_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])")
UUID_RE = re.compile(
    r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"
)
UUID_MODES = ("off", "allow-list", "strict")
BLUETOOTH_BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"

# A run of hex bytes: pairs of hex digits with at most a few separator
# characters and one line break between them. "0x" and "\x" byte prefixes are
# blanked out first.
_BYTE_PREFIX_RE = re.compile(r"(?<![0-9a-z])0x(?=[0-9a-f])|\\x(?=[0-9a-f]{2})")
_GLUE = r"[ \t:,|+\\\"'()\[\]-]{0,6}"
_HEX_RUN_RE = re.compile(
    r"(?<![0-9a-z])[0-9a-f]{2}(?:"
    + _GLUE
    + r"(?:\r?\n[ \t]*(?:[rb]{1,2}(?=[\"']))?"
    + _GLUE
    + r")?[0-9a-f]{2})*(?![0-9a-z])"
)
_NOT_HEX_RE = re.compile(r"[^0-9a-f]")
# Everything that can stand between the bytes of a value: byte prefixes, a
# URL-encoded colon, and any character that is not a letter or a digit.
_SEPARATOR_RE = re.compile(
    r"(?<![0-9a-z])0x(?=[0-9a-f])|\\x(?=[0-9a-f]{2})|%3a|[^0-9a-z]"
)
_TOKEN_RE = re.compile(r"[a-z0-9_.@:/~-]{4,}")
_SEPARATED_BYTES_RE = re.compile(r"[0-9a-f]{2}(?:[:\- ][0-9a-f]{2}){2,}")
_BARE_BYTES_RE = re.compile(r"(?:[0-9a-f]{2}){3,}")
_ADDRESS_FORM_RE = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
_ADDRESS_PREFIX_FORM_RE = re.compile(r"(?:[0-9a-f]{2}:){3,5}[0-9a-f]{0,2}")
_UUID_SUFFIX_FORM_RE = re.compile(r"(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SUFFIX_FORM_RE = re.compile(r"\.[a-z0-9_-]+")

ADDRESS_BYTES = 6
ADDRESS_DIGITS = 2 * ADDRESS_BYTES
PRIVATE_VALUE_MIN = 4  # shorter lines of the private-values file are ignored
SUBSTRING_MIN = 6  # shorter private values only match as a whole word
HIDDEN = "[hidden: it holds one of your private values]"
HIDDEN_NAME = "[file name hidden: it holds one of your private values]"
HIDDEN_PATH = "[path hidden: it holds one of your private values]"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_ALLOWED_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}
PNG_CHUNK_OVERHEAD = 12  # length, type and checksum

JPEG_SIGNATURE = b"\xff\xd8"
_JPEG_MARK = 0xFF
_JPEG_EOI = 0xD9
_JPEG_SOS = 0xDA
_JPEG_APP0 = 0xE0
_JPEG_APP15 = 0xEF
# TEM and RST0 to RST7 have no length field.
_JPEG_STANDALONE = {0x01, *range(0xD0, 0xD8)}
# Inside a scan, 0xFF is followed by a stuffed zero, a fill byte or RSTn.
_JPEG_IN_SCAN = {0x00, 0xFF, *range(0xD0, 0xD8)}
# SOF0 to SOF2, DHT, SOS, DQT and DRI: picture data and decoder tables.
_JPEG_PICTURE = {0xC0, 0xC1, 0xC2, 0xC4, 0xDA, 0xDB, 0xDD}
_JPEG_NAMES = {
    0xE1: "APP1 EXIF/XMP",
    0xE2: "APP2 ICC profile",
    0xED: "APP13 IPTC",
    0xEE: "APP14 Adobe",
    0xFE: "COM comment",
}

STL_HEADER = 80
STL_PREFIX = 84  # header and triangle count
STL_TRIANGLE = 50
_ASCII_PRINTABLE = range(32, 127)

GIF_SIGNATURES = (b"GIF87a", b"GIF89a")
GIF_HEADER = 13  # signature and logical screen descriptor
_GIF_TRAILER = 0x3B
_GIF_IMAGE = 0x2C
_GIF_IMAGE_HEADER = 10
_GIF_EXTENSION = 0x21
_GIF_GRAPHIC_CONTROL = 0xF9
_GIF_APPLICATION = 0xFF
_GIF_LOOP_APPLICATIONS = (b"NETSCAPE2.0", b"ANIMEXTS1.0")
_GIF_EXTENSION_NAMES = {0x01: "plain text", 0xFE: "comment", 0xFF: "application data"}
_GIF_TABLE_FLAG = 0x80

MP4_BOX_HEADER = 8
_MP4_LONG_BOX = 16
# Looked for in every MP4 box except the media data itself.
_MP4_MARKERS = {
    b"\xa9xyz": "a location",
    b"loci": "a location",
    b"ISO6709": "a location",
    b"\xa9mak": "a device make",
    b"\xa9mod": "a device model",
    b"\xa9day": "a recording date",
    b"com.apple.quicktime": "Apple QuickTime metadata",
    b"com.android": "Android metadata",
    b"<x:xmpmeta": "XMP metadata",
    b"Exif\x00\x00": "EXIF metadata",
}


def _label(path: pathlib.Path, root: pathlib.Path) -> str:
    """Return the path relative to the audited directory, for messages."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _byte_pairs(digits: str) -> list[str]:
    """Split bare hex digits into bytes."""
    return [digits[index : index + 2] for index in range(0, len(digits), 2)]


def _line_of(text: str, offset: int) -> int:
    """Return the one-based number of the line that holds a character offset."""
    return len((text[:offset] + "x").splitlines())


def is_placeholder(digits: str) -> bool:
    """Return whether twelve bare hex digits are a placeholder in either byte order."""
    pairs = _byte_pairs(digits.lower())
    return any(
        address in ALLOWED_ADDRESSES or address.startswith(ALLOWED_ADDRESS_PREFIXES)
        for address in (":".join(pairs), ":".join(reversed(pairs)))
    )


def is_allowed_uuid(uuid: str) -> bool:
    """Return whether UUID_CHECK accepts a UUID."""
    uuid = uuid.lower()
    if UUID_CHECK == "off" or uuid.endswith(BLUETOOTH_BASE_UUID_SUFFIX):
        return True
    if UUID_CHECK != "allow-list":
        return False
    return uuid in ALLOWED_UUIDS or uuid.endswith(ALLOWED_UUID_SUFFIXES)


def _compiles(pattern: str) -> bool:
    """Return whether a regular expression from the config block compiles."""
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


def config_problems() -> list[str]:
    """Return what is wrong with the per-repo config block, one line per problem."""
    suffixes = EXTRA_FORBIDDEN_SUFFIXES | EXTRA_TEXT_SUFFIXES | EXTRA_MEDIA_SUFFIXES
    checks = [
        (
            all(_ADDRESS_FORM_RE.fullmatch(value) for value in ALLOWED_ADDRESSES),
            "ALLOWED_ADDRESSES entries must look like aa:bb:cc:dd:ee:ff",
        ),
        (
            all(
                _ADDRESS_PREFIX_FORM_RE.fullmatch(value)
                for value in ALLOWED_ADDRESS_PREFIXES
            ),
            "ALLOWED_ADDRESS_PREFIXES entries must look like aa:bb:cc: (3 to 5 bytes)",
        ),
        (
            all(HEX32_RE.fullmatch(value) for value in ALLOWED_HEX32)
            and all(value == value.lower() for value in ALLOWED_HEX32),
            "ALLOWED_HEX32 entries must be 32 lower-case hex digits",
        ),
        (UUID_CHECK in UUID_MODES, f"UUID_CHECK must be one of {UUID_MODES}"),
        (
            all(UUID_RE.fullmatch(value) for value in ALLOWED_UUIDS)
            and all(value == value.lower() for value in ALLOWED_UUIDS),
            "ALLOWED_UUIDS entries must be lower-case UUIDs",
        ),
        (
            all(
                _UUID_SUFFIX_FORM_RE.fullmatch(value) for value in ALLOWED_UUID_SUFFIXES
            ),
            "ALLOWED_UUID_SUFFIXES entries must look like -0000-1000-8000-00805f9b34fb",
        ),
        (
            all(_SUFFIX_FORM_RE.fullmatch(value) for value in suffixes),
            "file suffixes must be lower case and start with a dot",
        ),
        (
            EXTRA_MEDIA_SUFFIXES.issubset(EXTRA_MEDIA_CHECKERS),
            "EXTRA_MEDIA_SUFFIXES may hold .gif and .mp4 only",
        ),
        (
            not FORBIDDEN_DIRS & SKIPPED_DIRS,
            "a directory cannot be in both FORBIDDEN_DIRS and SKIPPED_DIRS",
        ),
    ]
    problems = [message for passed, message in checks if not passed]
    expressions = [(rule[0], rule[1]) for rule in PAYLOAD_ADDRESS_RULES]
    problems.extend(
        f"the regular expression for {name!r} does not compile"
        for name, pattern in [*expressions, *EXTRA_TEXT_PATTERNS]
        if not _compiles(pattern)
    )
    return problems


def payload_addresses(text: str) -> list[tuple[int, str, str]]:
    """Return (line, rule name, bare address) for each configured payload found."""
    if not PAYLOAD_ADDRESS_RULES:
        return []
    lowered = _BYTE_PREFIX_RE.sub("  ", text.lower())
    found: dict[tuple[int, str, str], None] = {}
    for run in _HEX_RUN_RE.finditer(lowered):
        digits = _NOT_HEX_RE.sub("", run.group(0))
        for name, pattern, offset, backwards in PAYLOAD_ADDRESS_RULES:
            for begin in _address_offsets(digits, pattern, offset):
                pairs = _byte_pairs(digits[begin : begin + ADDRESS_DIGITS])
                address = "".join(reversed(pairs) if backwards else pairs)
                position = _digit_position(run.group(0), begin)
                line = _line_of(lowered, run.start() + position)
                found[line, name, address] = None
    return list(found)


def _address_offsets(digits: str, pattern: str, offset: int) -> list[int]:
    """Return where the address starts for each byte-aligned match of a rule."""
    expression = re.compile(pattern, re.IGNORECASE)
    offsets = []
    for start in range(0, len(digits), 2):
        match = expression.match(digits, start)
        if match is None:
            continue
        begin = (start if offset >= 0 else match.end()) + 2 * offset
        if begin >= start and begin + ADDRESS_DIGITS <= len(digits):
            offsets.append(begin)
    return offsets


def _digit_position(run: str, count: int) -> int:
    """Return the offset in a hex run of the hex digit with the given index."""
    seen = 0
    for position, character in enumerate(run):
        if _NOT_HEX_RE.match(character):
            continue
        if seen == count:
            return position
        seen += 1
    return 0


def _hex_digits(value: str) -> str:
    """Return the bare hex digits of a private value made of hex bytes, else nothing."""
    if _SEPARATED_BYTES_RE.fullmatch(value) or UUID_RE.fullmatch(value):
        return _NOT_HEX_RE.sub("", value)
    # A bare number is taken as written, unless it has the length of an address.
    numeric = value.isdigit() and len(value) != ADDRESS_DIGITS
    if _BARE_BYTES_RE.fullmatch(value) and not numeric:
        return value
    return ""


def private_needles(
    private_values: frozenset[str] | set[str],
) -> tuple[frozenset[str], tuple[str, ...], tuple[str, ...]]:
    """Return the whole words, the substrings and the bare hex forms to search for."""
    words = frozenset(value.lower() for value in private_values)
    substrings = tuple(sorted(word for word in words if len(word) >= SUBSTRING_MIN))
    hex_forms: set[str] = set()
    for word in words:
        pairs = _byte_pairs(_hex_digits(word))
        hex_forms.add("".join(pairs))
        hex_forms.add("".join(reversed(pairs)))
    return words, substrings, tuple(sorted(hex_forms - {""}))


def _private_lines(
    lines: list[str], private_values: frozenset[str] | set[str]
) -> set[int]:
    """Return the zero-based indexes of the lines that hold a private value."""
    if not private_values:
        return set()
    words, substrings, hex_forms = private_needles(private_values)
    lowered = [line.lower() for line in lines]
    compact = [_SEPARATOR_RE.sub("", line) for line in lowered]
    hits: set[int] = set()
    for index, line in enumerate(lowered):
        tokens = _TOKEN_RE.findall(line)
        if (
            any(token in words or token.strip(".-_:/") in words for token in tokens)
            or any(value in line for value in substrings)
            or any(value in compact[index] for value in hex_forms)
        ):
            hits.add(index)
    # A hex value can also be split over two lines.
    for index in range(len(compact) - 1):
        if index in hits or index + 1 in hits:
            continue
        joined = compact[index] + compact[index + 1]
        if any(value in joined for value in hex_forms):
            hits.update((index, index + 1))
    return hits


def _line_findings(line: str, *, uuids: bool) -> list[tuple[str, str]]:
    """Return (label, matched text) for each generic finding in one line."""
    found = [
        (label, match.group(0))
        for label, pattern in TEXT_PATTERNS
        if (match := pattern.search(line))
    ]
    found.extend(
        (label, match.group(0))
        for label, pattern in EXTRA_TEXT_PATTERNS
        if (match := re.search(pattern, line))
    )
    found.extend(
        (label, "") for label, pattern in SECRET_PATTERNS if pattern.search(line)
    )
    found.extend(
        ("Hardware address (MAC)", match.group(0))
        for match in ADDRESS_RE.finditer(line)
        if not is_placeholder(_NOT_HEX_RE.sub("", match.group(0).lower()))
    )
    found.extend(
        ("Potential 16-byte hex key", match.group(0))
        for match in HEX32_RE.finditer(line)
        if match.group(0).lower() not in ALLOWED_HEX32
    )
    if uuids:
        found.extend(
            ("Device identifier (UUID)", match.group(0))
            for match in UUID_RE.finditer(line)
            if not is_allowed_uuid(match.group(0))
        )
    return found


def scan_text(
    text: str,
    private_values: frozenset[str] | set[str] = frozenset(),
    *,
    generic: bool = True,
    uuids: bool = True,
) -> list[str]:
    """Return one "line: finding" string per finding, never echoing a private value."""
    lines = text.splitlines()
    private = _private_lines(lines, private_values)
    found: list[tuple[int, str, str]] = []
    if generic:
        found.extend(
            (number, label, shown)
            for number, line in enumerate(lines, start=1)
            for label, shown in _line_findings(line, uuids=uuids)
        )
        found.extend(
            (number, f"Hardware address inside {name}", ":".join(_byte_pairs(address)))
            for number, name, address in payload_addresses(text)
            if not is_placeholder(address)
        )
    issues = []
    for number, label, shown in sorted(found):
        if not shown:
            issues.append(f"{number}: {label}")
        elif number - 1 in private:
            issues.append(f"{number}: {label} -> {HIDDEN}")
        else:
            issues.append(f"{number}: {label} -> '{shown}'")
    issues.extend(
        f"{index + 1}: matched one of your private values" for index in sorted(private)
    )
    return issues


def scan_bytes_for_private_values(
    data: bytes, private_values: frozenset[str] | set[str]
) -> list[str]:
    """Return a finding when raw bytes hold a private value as text or as bytes."""
    if not private_values:
        return []
    _, substrings, hex_forms = private_needles(private_values)
    needles = {
        value.encode(encoding)
        for value in substrings
        for encoding in ("utf-8", "utf-16-le", "utf-16-be")
    }
    raw = set()
    for digits in hex_forms:
        pairs = _byte_pairs(digits)
        needles.update(
            separator.join(pairs).encode() for separator in ("", ":", "-", " ")
        )
        if len(pairs) >= ADDRESS_BYTES:
            raw.add(bytes.fromhex(digits))
    lowered = data.lower()
    if any(needle in lowered for needle in needles) or any(
        needle in data for needle in raw
    ):
        return ["raw bytes contain one of your private values"]
    return []


def _png_layout_issues(kinds: list[bytes], trailing: int) -> list[str]:
    """Return what is wrong with the order of the chunks of a PNG."""
    issues = []
    if kinds[:1] != [b"IHDR"] or kinds.count(b"IHDR") != 1:
        issues.append("PNG must start with exactly one IHDR chunk")
    if b"IDAT" not in kinds:
        issues.append("PNG has no IDAT chunk")
    if kinds[-1:] != [b"IEND"]:
        issues.append("PNG does not end with IEND")
    elif trailing:
        issues.append(f"PNG has {trailing} trailing byte(s) after IEND")
    return issues


def check_png(data: bytes) -> list[str]:
    """Return what a PNG holds besides its header, palette and pixel data."""
    if not data.startswith(PNG_SIGNATURE):
        return ["invalid PNG signature"]
    issues: list[str] = []
    index = len(PNG_SIGNATURE)
    kinds: list[bytes] = []
    while index < len(data) and kinds[-1:] != [b"IEND"]:
        length = struct.unpack(">I", data[index : index + 4].ljust(4, b"\xff"))[0]
        end = index + PNG_CHUNK_OVERHEAD + length
        if end > len(data):
            return [*issues, "truncated PNG chunk"]
        kind = data[index + 4 : index + 8]
        name = kind.decode("latin-1")
        if kind not in PNG_ALLOWED_CHUNKS:
            allowed = "only IHDR, PLTE, tRNS, IDAT and IEND are allowed"
            issues.append(f"PNG holds a {name!r} chunk ({allowed})")
        checksum = struct.unpack(">I", data[end - 4 : end])[0]
        if zlib.crc32(data[index + 4 : end - 4]) != checksum:
            issues.append(f"PNG {name!r} chunk has a bad CRC")
        kinds.append(kind)
        index = end
    return issues + _png_layout_issues(kinds, len(data) - index)


def _jpeg_segment_issues(marker: int, payload: bytes) -> list[str]:
    """Return a finding when a JPEG segment is neither picture data nor JFIF."""
    if marker == _JPEG_APP0:
        if payload.startswith((b"JFIF\x00", b"JFXX\x00")):
            return []
        return ["JPEG APP0 segment is not a JFIF header"]
    if marker in _JPEG_PICTURE:
        return []
    name = _JPEG_NAMES.get(marker, f"0x{marker:02X}")
    if marker not in _JPEG_NAMES and _JPEG_APP0 < marker <= _JPEG_APP15:
        name = f"APP{marker - _JPEG_APP0}"
    return [f"JPEG holds a {name} segment (0xFF{marker:02X})"]


def _jpeg_scan_end(data: bytes, index: int) -> int:
    """Return the offset of the first marker after the data of a JPEG scan."""
    while True:
        index = data.find(b"\xff", index)
        if index < 0 or index + 1 >= len(data):
            return len(data)
        if data[index + 1] not in _JPEG_IN_SCAN:
            return index
        index += 1


def check_jpeg(data: bytes) -> list[str]:
    """Return what a JPEG holds besides the JFIF header, its tables and its scans."""
    if not data.startswith(JPEG_SIGNATURE):
        return ["invalid JPEG header"]
    issues: list[str] = []
    index = len(JPEG_SIGNATURE)
    size = len(data)
    while True:
        if index + 2 > size or data[index] != _JPEG_MARK:
            return [*issues, "JPEG marker stream is broken or ends without EOI"]
        marker = data[index + 1]
        if marker == _JPEG_EOI:
            index += 2
            break
        if marker == _JPEG_MARK:  # a fill byte before the marker
            index += 1
        elif marker in _JPEG_STANDALONE:
            index += 2
        elif index + 4 > size:
            return [*issues, "truncated JPEG segment"]
        else:
            length = struct.unpack(">H", data[index + 2 : index + 4])[0]
            payload = data[index + 4 : index + 2 + length]
            issues.extend(_jpeg_segment_issues(marker, payload))
            index += 2 + length
            if marker == _JPEG_SOS:
                index = _jpeg_scan_end(data, index)
    if index != size:
        issues.append(f"JPEG has {size - index} trailing byte(s) after the end marker")
    return issues


def check_stl(
    data: bytes, private_values: frozenset[str] | set[str] = frozenset()
) -> list[str]:
    """Return what a binary STL holds besides triangles: header text or hidden data."""
    if len(data) < STL_PREFIX:
        return ["STL is shorter than a binary STL header"]
    triangles = struct.unpack("<I", data[STL_HEADER:STL_PREFIX])[0]
    if len(data) != STL_PREFIX + STL_TRIANGLE * triangles:
        if data[:5].lower() == b"solid":
            return ["ASCII STL: export it as binary STL so the header can be checked"]
        mismatch = f"size {len(data)} does not match its {triangles} triangles"
        return [f"binary STL {mismatch} (hidden trailing data?)"]
    issues: list[str] = []
    header = data[:STL_HEADER]
    if header.strip(b"\x00 "):
        if any(byte and byte not in _ASCII_PRINTABLE for byte in header):
            issues.append("binary STL header holds non-printable bytes")
        text = header.replace(b"\x00", b" ").decode("ascii", errors="replace")
        if "/" in text or "\\" in text:
            issues.append("binary STL header holds a file path")
        issues.extend(
            f"binary STL header: {issue.split(': ', 1)[1]}"
            for issue in scan_text(text, private_values)
        )
    attributes = range(STL_PREFIX + STL_TRIANGLE - 2, len(data), STL_TRIANGLE)
    if any(data[offset : offset + 2] != b"\x00\x00" for offset in attributes):
        issues.append("binary STL has non-zero per-triangle attribute bytes")
    return issues


def _gif_table_size(flags: int) -> int:
    """Return the size in bytes of the colour table that a GIF flag byte declares."""
    return 3 * 2 ** ((flags & 7) + 1) if flags & _GIF_TABLE_FLAG else 0


def _gif_skip_sub_blocks(data: bytes, index: int) -> int:
    """Return the offset after a chain of GIF data sub-blocks."""
    while index < len(data) and data[index]:
        index += 1 + data[index]
    return index + 1


def check_gif(data: bytes) -> list[str]:
    """Return what a GIF holds besides its frames: comments, text, application data."""
    if not data.startswith(GIF_SIGNATURES) or len(data) < GIF_HEADER:
        return ["invalid GIF header"]
    issues: dict[str, None] = {}
    index = GIF_HEADER + _gif_table_size(data[10])
    while index + 2 < len(data) and data[index] != _GIF_TRAILER:
        if data[index] == _GIF_IMAGE:
            flags = data[index + 9] if index + 9 < len(data) else 0
            index += _GIF_IMAGE_HEADER + _gif_table_size(flags) + 1
        elif data[index] == _GIF_EXTENSION:
            kind = data[index + 1]
            application = data[index + 3 : index + 14]
            looping = kind == _GIF_APPLICATION and application in _GIF_LOOP_APPLICATIONS
            if kind != _GIF_GRAPHIC_CONTROL and not looping:
                name = _GIF_EXTENSION_NAMES.get(kind, f"0x{kind:02X} extension")
                issues[f"GIF holds a {name} block"] = None
            index += 2
        else:
            return [*issues, "GIF block stream is broken"]
        index = _gif_skip_sub_blocks(data, index)
    if index >= len(data) or data[index] != _GIF_TRAILER:
        issues["GIF ends without a trailer"] = None
    elif index + 1 != len(data):
        issues[f"GIF has {len(data) - index - 1} trailing byte(s)"] = None
    return list(issues)


def check_mp4(data: bytes) -> list[str]:
    """Return the location, device and time metadata an MP4 holds around its media."""
    if data[4:8] != b"ftyp":
        return ["invalid MP4 header"]
    issues: list[str] = []
    around = bytearray()
    index = 0
    while index + MP4_BOX_HEADER <= len(data):
        size, kind = struct.unpack(">I4s", data[index : index + MP4_BOX_HEADER])
        if size == 1 and index + _MP4_LONG_BOX <= len(data):
            size = struct.unpack(">Q", data[index + 8 : index + _MP4_LONG_BOX])[0]
        elif size == 0:
            size = len(data) - index
        if size < MP4_BOX_HEADER or index + size > len(data):
            break
        if kind != b"mdat":
            around += data[index : index + size]
        index += size
    if index != len(data):
        issues.append("MP4 box structure is broken or has trailing bytes")
    issues.extend(
        f"MP4 holds {what}" for marker, what in _MP4_MARKERS.items() if marker in around
    )
    header = around.find(b"mvhd")
    if header >= 0:
        # Version 1 of the movie header has 64-bit times, version 0 has 32-bit ones.
        width = 16 if around[header + 4 : header + 5] == b"\x01" else 8
        if any(around[header + 8 : header + 8 + width]):
            issues.append("MP4 holds a creation or modification time")
    return list(dict.fromkeys(issues))


EXTRA_MEDIA_CHECKERS = {".gif": check_gif, ".mp4": check_mp4}


def _check_binary(
    suffix: str, data: bytes, private_values: frozenset[str] | set[str]
) -> list[str] | None:
    """Return the findings for a media or model file, or None for other types."""
    if suffix == ".png":
        issues = check_png(data)
    elif suffix in {".jpg", ".jpeg"}:
        issues = check_jpeg(data)
    elif suffix == ".stl":
        issues = check_stl(data, private_values)
    elif suffix in EXTRA_MEDIA_SUFFIXES and suffix in EXTRA_MEDIA_CHECKERS:
        issues = EXTRA_MEDIA_CHECKERS[suffix](data)
    else:
        return None
    return issues + scan_bytes_for_private_values(data, private_values)


def _shown_path(label: str, private_values: frozenset[str] | set[str]) -> str:
    """Return a path for messages, without the part that holds a private value."""
    if not _private_lines([label], private_values):
        return label
    parent = label.rpartition("/")[0]
    if parent and not _private_lines([parent], private_values):
        return f"{parent}/{HIDDEN_NAME}"
    return HIDDEN_PATH


def _refused(path: pathlib.Path) -> str:
    """Return why a file may not be in the repository at all, or an empty string."""
    name = path.name
    suffix = path.suffix.lower()
    allowed_names = {pathlib.Path(__file__).name, SECRETS_EXAMPLE_NAME}
    reasons = [
        (path.is_symlink(), "symbolic link (commit the file itself)"),
        (not path.is_file(), "not a regular file"),
        (
            name.startswith(".local-"),
            "local bench scratch file must live outside the repository",
        ),
        (
            suffix in FORBIDDEN_SUFFIXES | EXTRA_FORBIDDEN_SUFFIXES,
            f"forbidden file extension '{suffix}'",
        ),
        (
            "secret" in name.lower() and name not in allowed_names,
            "forbidden file name containing 'secret'",
        ),
        (
            suffix in OTHER_IMAGE_SUFFIXES - EXTRA_MEDIA_SUFFIXES,
            f"unsupported image type '{suffix}' (use a metadata-free PNG or JPEG)",
        ),
    ]
    return next((reason for refused, reason in reasons if refused), "")


def audit_file(
    path: pathlib.Path,
    root: pathlib.Path,
    private_values: frozenset[str] | set[str] = frozenset(),
) -> list[str]:
    """Return every finding for one file, each prefixed with its path."""
    label = _label(path, root)
    shown = _shown_path(label, private_values)
    refused = _refused(path)
    if refused:
        return [f"{shown}: {refused}"]
    issues = [
        f"{shown}: file name: {issue.split(': ', 1)[1]}"
        for issue in scan_text(label, private_values)
    ]
    suffix = path.suffix.lower()
    try:
        data = path.read_bytes()
    except OSError:
        return [*issues, f"{shown}: cannot be read"]
    binary = _check_binary(suffix, data, private_values)
    if binary is not None:
        return issues + [f"{shown}: {issue}" for issue in binary]
    if suffix not in TEXT_SUFFIXES | EXTRA_TEXT_SUFFIXES and (
        path.name not in TEXT_NAMES | EXTRA_TEXT_NAMES
    ):
        kind = "this name" if shown != label else repr(suffix or path.name)
        return [
            *issues,
            f"{shown}: unexpected file type {kind} (not on the allow-list)",
        ]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [*issues, f"{shown}: not valid UTF-8 text"]
    # This script holds the patterns, so it is checked for private values only.
    is_self = path.resolve() == pathlib.Path(__file__).resolve()
    uuids = label not in UUID_EXEMPT_FILES
    found = scan_text(text, private_values, generic=not is_self, uuids=uuids)
    return issues + [f"{shown}:{issue}" for issue in found]


def iter_files(root: pathlib.Path) -> list[pathlib.Path]:
    """Return every file and symbolic link under root, except the skipped ones."""
    found: list[pathlib.Path] = []
    for folder, dirnames, filenames in os.walk(root):
        here = pathlib.Path(folder)
        links = [name for name in dirnames if (here / name).is_symlink()]
        dirnames[:] = [
            name for name in dirnames if name not in SKIPPED_DIRS and name not in links
        ]
        found.extend(
            here / name for name in [*filenames, *links] if name not in SKIPPED_NAMES
        )
    return sorted(found)


def audit_tree(
    root: pathlib.Path, private_values: frozenset[str] | set[str] = frozenset()
) -> tuple[int, list[str]]:
    """Audit every file under root and return (files checked, findings)."""
    failures: list[str] = []
    checked = 0
    for path in iter_files(root):
        forbidden = FORBIDDEN_DIRS.intersection(path.relative_to(root).parts[:-1])
        if not forbidden:
            checked += 1
            failures.extend(audit_file(path, root, private_values))
        for name in sorted(forbidden):
            message = f"{name}/: forbidden folder (build output)"
            if message not in failures:
                failures.append(message)
    return checked, failures


def load_private_values(path: pathlib.Path) -> set[str]:
    """Return the values of a private-values file: one per line, # starts a comment."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    values = {line.strip().lower() for line in lines}
    return {
        value
        for value in values
        if len(value) >= PRIVATE_VALUE_MIN and not value.startswith("#")
    }


def _say(message: str, *, error: bool = False) -> None:
    """Write one line to standard output or to standard error."""
    stream = sys.stderr if error else sys.stdout
    stream.write(message + "\n")


def main(argv: list[str] | None = None) -> int:
    """Run the audit from the command line and return the exit status."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--private-values",
        default=os.environ.get("AUDIT_PRIVATE_VALUES"),
        help="file kept OUTSIDE the repository, one private value per line",
    )
    parser.add_argument(
        "--root",
        help="directory to audit (default: the repository that holds this script)",
    )
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).expanduser().resolve() if args.root else ROOT

    problems = config_problems()
    if not root.is_dir():
        problems.append("the directory to audit does not exist")
    private_values: set[str] = set()
    if args.private_values and not problems:
        values_path = pathlib.Path(args.private_values).expanduser().resolve()
        if root in values_path.parents:
            problems.append("the private-values file must live outside the repository")
        elif not values_path.is_file():
            problems.append("the private-values file does not exist")
        else:
            private_values = load_private_values(values_path)
    if problems:
        for problem in problems:
            _say(problem, error=True)
        return 2
    if not private_values:
        missing = "holds no usable value" if args.private_values else "given"
        _say(
            f"note: no --private-values file {missing}; "
            "only the generic patterns are checked",
            error=True,
        )

    checked, failures = audit_tree(root, private_values)
    if failures:
        _say(
            f"AUDIT FAILED ({len(failures)} issue(s) across {checked} files):",
            error=True,
        )
        for failure in failures:
            _say(f"  [FAIL] {failure}", error=True)
        return 1
    _say(
        f"AUDIT PASSED: {checked} files, {len(private_values)} private values "
        "checked, 0 pattern hits, 0 image metadata, 0 raw binaries."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
