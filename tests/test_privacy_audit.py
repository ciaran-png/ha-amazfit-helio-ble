"""The privacy audit passes on this repository and catches every kind of identifier.

Runs under pytest and under "python -m unittest". Text that the audit rejects
(addresses, paths, host names) is put together at run time, so this file stays
clean.
"""

import contextlib
import importlib.util
import io
import os
import pathlib
import struct
import tempfile
import unittest
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
AUDIT_PATH = ROOT / "scripts" / "audit_no_secrets.py"

# === PER-REPO TEST CONFIG ====================================================
# One sample for each PAYLOAD_ADDRESS_RULES entry of the audit script:
#   (rule name, hex digits before the address, hex digits after the address).
# The tests put an address between the two parts and expect the rule to judge
# it, so each sample must be a payload that the rule matches.
PAYLOAD_SAMPLES: list[tuple[str, str, str]] = [
    ("a Huami advertisement", "02020201" + "ff" * 13 + "03", ""),
]
# === END OF PER-REPO TEST CONFIG =============================================

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2

# Made at run time: six consecutive bytes that are in no placeholder range, a
# placeholder, a random-looking UUID and a 32-digit hex value.
OTHER_BYTES = [f"{value:02x}" for value in range(0x5A, 0x60)]
OTHER_ADDRESS = "".join(OTHER_BYTES)
PLACEHOLDER_BYTES = ["aa", "bb", "cc", "00", "11", "22"]
PLACEHOLDER_ADDRESS = "".join(PLACEHOLDER_BYTES)
UUID_GROUPS = ["1b2c3d4e", "5f60", "4a7b", "8c9d", OTHER_ADDRESS]
OTHER_UUID = "-".join(UUID_GROUPS)
OTHER_HEX32 = ("0f1e2d3c" + "4b5a6978") * 2

PRIVATE_NAME = "example-network-5g"
PRIVATE_SERIAL = "0abc1defg234567"
PRIVATE_SHORT = "zq7k"


SPEC = importlib.util.spec_from_file_location("audit_no_secrets", AUDIT_PATH)
assert SPEC is not None
assert SPEC.loader is not None
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)

BLUETOOTH_UUID = "0000fd44" + audit.BLUETOOTH_BASE_UUID_SUFFIX


class Configured:
    """Change values of the audit's config block for the length of a test."""

    def __init__(self, **settings: object) -> None:
        """Remember the values to set."""
        self.settings = settings
        self.saved: dict[str, object] = {}

    def __enter__(self) -> None:
        """Set the new values."""
        for name, value in self.settings.items():
            self.saved[name] = getattr(audit, name)
            setattr(audit, name, value)

    def __exit__(self, *_: object) -> None:
        """Put the old values back."""
        for name, value in self.saved.items():
            setattr(audit, name, value)


# The shared checks are tested with these values, so that the tests below do
# not depend on the config block of this repository.
ENGINE_DEFAULTS: dict[str, object] = {
    "ALLOWED_ADDRESSES": {"00:00:00:00:00:00"},
    "ALLOWED_ADDRESS_PREFIXES": ("aa:bb:cc:",),
    "ALLOWED_HEX32": {"0" * 32},
    "UUID_CHECK": "strict",
    "ALLOWED_UUIDS": set(),
    "ALLOWED_UUID_SUFFIXES": (),
    "UUID_EXEMPT_FILES": set(),
    "PAYLOAD_ADDRESS_RULES": [],
    "EXTRA_TEXT_PATTERNS": [],
    "EXTRA_FORBIDDEN_SUFFIXES": set(),
    "EXTRA_TEXT_SUFFIXES": set(),
    "EXTRA_TEXT_NAMES": set(),
    "EXTRA_MEDIA_SUFFIXES": set(),
    "SKIPPED_DIRS": {".git", "__pycache__"},
    "SKIPPED_NAMES": {".DS_Store"},
    "FORBIDDEN_DIRS": set(),
    "SECRETS_EXAMPLE_NAME": "secrets.example.yaml",
}


class EngineTest(unittest.TestCase):
    """Base class for tests of the shared checks, with a neutral config block."""

    def setUp(self) -> None:
        """Replace the settings of this repository for the length of the test."""
        self.enterContext(Configured(**ENGINE_DEFAULTS))


def run_cli(*arguments: str) -> tuple[int, str, str]:
    """Run the audit's command line in this process: (status, output, errors)."""
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        status = audit.main(list(arguments))
    return status, output.getvalue(), errors.getvalue()


def backwards(digits: str) -> str:
    """Return bare hex digits with their bytes in reverse order."""
    pairs = [digits[index : index + 2] for index in range(0, len(digits), 2)]
    return "".join(reversed(pairs))


def spaced(digits: str, separator: str = " ") -> str:
    """Return bare hex digits as separate bytes."""
    pairs = [digits[index : index + 2] for index in range(0, len(digits), 2)]
    return separator.join(pairs)


def png_chunk(kind: bytes, payload: bytes = b"") -> bytes:
    """Return one PNG chunk with a valid checksum."""
    checksum = struct.pack(">I", zlib.crc32(kind + payload))
    return struct.pack(">I", len(payload)) + kind + payload + checksum


def tiny_png(extra: bytes = b"") -> bytes:
    """Return a valid 1 x 1 PNG, with optional chunks before IEND."""
    header = png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    pixels = png_chunk(b"IDAT", zlib.compress(b"\x00\x10\x20\x30"))
    return audit.PNG_SIGNATURE + header + pixels + extra + png_chunk(b"IEND")


def jpeg_segment(marker: int, payload: bytes) -> bytes:
    """Return one JPEG segment with its length field."""
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def tiny_jpeg(extra: bytes = b"") -> bytes:
    """Return a well-formed JPEG marker stream, with optional extra segments."""
    parts = [
        b"\xff\xd8",
        jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"),
        extra,
        jpeg_segment(0xDB, bytes(65)),
        jpeg_segment(0xC0, bytes(11)),
        jpeg_segment(0xC4, bytes(20)),
        jpeg_segment(0xDA, bytes(8)) + b"\x12\xff\x00\x34\xff\xd0\x56",
        b"\xff\xd9",
    ]
    return b"".join(parts)


def tiny_stl(header: bytes = b"", triangles: int = 2) -> bytes:
    """Return a binary STL with the given header text and empty triangles."""
    count = struct.pack("<I", triangles)
    return header.ljust(80, b"\x00") + count + bytes(50 * triangles)


def tiny_gif(extra: bytes = b"") -> bytes:
    """Return a one-frame GIF, with optional extension blocks before the frame."""
    screen = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
    frame = b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x4c\x01\x00"
    return screen + extra + frame + b"\x3b"


def mp4_box(kind: bytes, payload: bytes = b"") -> bytes:
    """Return one MP4 box."""
    return struct.pack(">I", len(payload) + 8) + kind + payload


def tiny_mp4(extra: bytes = b"", movie_times: bytes = bytes(8)) -> bytes:
    """Return an MP4 box structure, with optional boxes inside the movie box."""
    movie = mp4_box(b"mvhd", bytes(4) + movie_times + bytes(88)) + extra
    parts = [
        mp4_box(b"ftyp", b"isom" + bytes(4) + b"isom"),
        mp4_box(b"moov", movie),
        mp4_box(b"mdat", b"\x00\x01\x02\x03"),
    ]
    return b"".join(parts)


def labels(issues: list[str]) -> str:
    """Return findings as one string, for readable assertion messages."""
    return "\n".join(issues) or "(no findings)"


class RepositoryTest(unittest.TestCase):
    """The repository itself is clean."""

    def test_config_block_is_valid(self) -> None:
        """The per-repo config block holds well-formed values."""
        assert audit.config_problems() == []
        assert not audit.is_placeholder(OTHER_ADDRESS)
        assert audit.is_placeholder(PLACEHOLDER_ADDRESS)

    def test_repository_passes_the_audit(self) -> None:
        """Nothing in the repository identifies a person, a device or a network."""
        status, output, errors = run_cli()
        assert status == EXIT_CLEAN, errors
        assert output.startswith("AUDIT PASSED"), output

    def test_every_file_is_audited(self) -> None:
        """The audit looks at this file and at the script itself."""
        files = audit.iter_files(ROOT)
        assert AUDIT_PATH in files
        assert pathlib.Path(__file__).resolve() in files

    def test_every_rule_of_this_repository_has_a_sample(self) -> None:
        """PAYLOAD_SAMPLES covers each configured rule."""
        configured_rules = {rule[0] for rule in audit.PAYLOAD_ADDRESS_RULES}
        assert {sample[0] for sample in PAYLOAD_SAMPLES} == configured_rules

    def test_rules_of_this_repository_judge_their_samples(self) -> None:
        """Each configured rule reports a foreign address and accepts a placeholder."""
        rules = {rule[0]: rule for rule in audit.PAYLOAD_ADDRESS_RULES}
        for name, before, after in PAYLOAD_SAMPLES:
            in_frame = backwards if rules[name][3] else str
            for notation in (str, spaced):
                with self.subTest(rule=name, notation=notation.__name__):
                    text = notation(before + in_frame(OTHER_ADDRESS) + after)
                    wanted = "inside " + name + " -> '" + spaced(OTHER_ADDRESS, ":")
                    issues = audit.scan_text(text)
                    assert any(wanted in issue for issue in issues), labels(issues)
                    text = notation(before + in_frame(PLACEHOLDER_ADDRESS) + after)
                    issues = audit.scan_text(text)
                    assert not any("inside " + name in i for i in issues), issues


class TextPatternTest(EngineTest):
    """Each kind of identifier in text is reported."""

    def test_identifiers_are_reported(self) -> None:
        """A line with an identifier gives a finding that names its kind."""
        cases = [
            ("Local user home path", "open('/" + "Users/someone/notes.txt')"),
            ("Local user home path", "cd /" + "home/someone/bench"),
            ("Local user home path", "C:" + "\\Users" + "\\someone\\bench"),
            ("Latitude/longitude", "at 40." + "712800, -74." + "006000"),
            ("IPv4", "host: 192." + "168.4.20"),
            ("IPv4", "gateway 10." + "0.0.1"),
            ("IPv4", "docker 172." + "16.5.4"),
            ("IPv4", "node 100." + "100.20.30"),
            ("hostname", "ping kitchen-proxy" + ".local"),
            ("hostname", "ssh box.tail1234" + ".ts.net"),
            ("Hardware address", "wifi " + spaced(OTHER_ADDRESS, ":")),
            ("Hardware address", "ble " + spaced(OTHER_ADDRESS, "-").upper()),
            ("hex key", "key " + OTHER_HEX32),
            ("hex key", "key 0x" + OTHER_HEX32.upper()),
            ("Device identifier (UUID)", "peripheral " + OTHER_UUID),
            ("Device identifier (UUID)", "peripheral " + OTHER_UUID.upper()),
        ]
        for label, line in cases:
            with self.subTest(label=label, line=line[:12]):
                issues = audit.scan_text("harmless\n" + line + "\n")
                assert any(label in issue for issue in issues), labels(issues)
                assert all(issue.startswith("2: ") for issue in issues), issues

    def test_secrets_are_reported_without_their_text(self) -> None:
        """A key header or an access token is named but never printed."""
        token = ".".join(
            ("eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "pc3MiOiJ4In0", "c2ln" * 4)
        )
        cases = [
            ("PEM certificate", "-----BEGIN " + "PRIVATE KEY-----"),
            ("Access token", "token: " + token),
            ("Access token", "ghp_" + "a1B2" * 9),
        ]
        for label, line in cases:
            with self.subTest(label=label):
                issues = audit.scan_text(line)
                assert any(label in issue for issue in issues), labels(issues)
                assert all(line[-12:] not in issue for issue in issues), issues

    def test_normal_content_passes(self) -> None:
        """Placeholders, versions, sizes and plain frames are not findings."""
        lines = [
            spaced(PLACEHOLDER_ADDRESS, ":") + " and " + spaced("0" * 12, ":"),
            spaced(PLACEHOLDER_ADDRESS, "-").upper() + " is a placeholder",
            spaced(backwards(PLACEHOLDER_ADDRESS), ":") + " is one read backwards",
            "service " + BLUETOOTH_UUID,
            "Home Assistant 2026.12.3, firmware 2.6.4.0, 84.6 x 90.8 x 43.8 mm",
            "af 01 0b 04 00 21 4e 64 01 ab",
            "key " + "0" * 32,
            "at 23:00:00 the light turns off; ratio 16:9; 0.834 A at 18 V",
            "public address 8.8.8.8, documentation range 203.0.113.7",
        ]
        for line in lines:
            with self.subTest(line=line[:24]):
                assert audit.scan_text(line) == [], labels(audit.scan_text(line))

    def test_extra_patterns_are_applied(self) -> None:
        """A pattern from EXTRA_TEXT_PATTERNS is reported under its label."""
        with Configured(EXTRA_TEXT_PATTERNS=[("Bench code", r"\bBENCH-\d{4}\b")]):
            issues = audit.scan_text("label BENCH-" + "0042")
            assert any("Bench code" in issue for issue in issues), labels(issues)
            assert audit.scan_text("label BENCH") == []


class UuidTest(EngineTest):
    """The three UUID modes and the per-file exemption."""

    def test_strict_mode_accepts_bluetooth_base_uuids_only(self) -> None:
        """In strict mode the allow-lists are ignored."""
        with Configured(UUID_CHECK="strict", ALLOWED_UUIDS={OTHER_UUID}):
            assert audit.scan_text(BLUETOOTH_UUID) == []
            assert audit.scan_text(OTHER_UUID) != []

    def test_allow_list_mode_accepts_listed_uuids_and_suffixes(self) -> None:
        """In allow-list mode a listed UUID or UUID range passes."""
        with Configured(UUID_CHECK="allow-list", ALLOWED_UUIDS={OTHER_UUID}):
            assert audit.scan_text(BLUETOOTH_UUID + " " + OTHER_UUID.upper()) == []
            assert audit.scan_text("0" + OTHER_UUID[1:]) != []
        suffixes = (OTHER_UUID[8:],)
        with Configured(UUID_CHECK="allow-list", ALLOWED_UUID_SUFFIXES=suffixes):
            assert audit.scan_text("0000" + OTHER_UUID[4:]) == []
            assert audit.scan_text(OTHER_UUID[:-1] + "0") != []

    def test_off_mode_accepts_every_uuid(self) -> None:
        """With the check off no UUID is a finding."""
        with Configured(UUID_CHECK="off"):
            assert audit.scan_text(OTHER_UUID) == []

    def test_exempt_file_is_still_checked_for_everything_else(self) -> None:
        """UUID_EXEMPT_FILES switches off the UUID check for one file only."""
        line = OTHER_UUID + " at " + spaced(OTHER_ADDRESS, ":") + "\n"
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            (root / "dump.txt").write_text(line, encoding="utf-8")
            (root / "notes.txt").write_text(line, encoding="utf-8")
            with Configured(UUID_CHECK="strict", UUID_EXEMPT_FILES={"dump.txt"}):
                _, failures = audit.audit_tree(root)
        found = labels(failures)
        assert "dump.txt:1: Hardware address" in found, found
        assert "dump.txt:1: Device identifier" not in found, found
        assert "notes.txt:1: Device identifier" in found, found


class PayloadRuleTest(EngineTest):
    """Addresses embedded in hex payloads."""

    RULES = (
        ("a test frame", r"7e01[0-9a-f]{18}7f", 3, False),
        ("a reversed frame", r"7d02[0-9a-f]{12}", 2, True),
        ("a trailing frame", r"7c03[0-9a-f]{16}", -6, False),
    )

    def frame(self, address: str) -> str:
        """Return a payload for the first test rule that holds the address."""
        return "7e01" + "05" + address + "0a0b" + "7f"

    def test_address_in_a_payload_is_reported_in_every_notation(self) -> None:
        """Contiguous, spaced, colon, prefixed, escaped, split and embedded forms."""
        frame = self.frame(OTHER_ADDRESS)
        half = len(frame) // 2
        notations = {
            "contiguous": frame,
            "upper case": frame.upper(),
            "spaced": spaced(frame),
            "colons": spaced(frame, ":"),
            "byte list": "0x" + spaced(frame, ", 0x"),
            "escapes": "\\x" + spaced(frame, "\\x"),
            "two literals": '"' + frame[:half] + '" "' + frame[half:] + '"',
            "two lines": '    "' + frame[:half] + '"\n    "' + frame[half:] + '"',
            "inside an advertisement": "0201061bff7500" + frame + "0a",
        }
        with Configured(PAYLOAD_ADDRESS_RULES=self.RULES):
            for name, text in notations.items():
                with self.subTest(notation=name):
                    issues = audit.scan_text("data = " + text)
                    wanted = "inside a test frame -> '" + spaced(OTHER_ADDRESS, ":")
                    assert any(wanted in issue for issue in issues), labels(issues)

    def test_placeholder_in_a_payload_passes(self) -> None:
        """A payload with a placeholder address, in either byte order, is fine."""
        with Configured(PAYLOAD_ADDRESS_RULES=self.RULES):
            for address in (PLACEHOLDER_ADDRESS, backwards(PLACEHOLDER_ADDRESS)):
                assert audit.scan_text(spaced(self.frame(address))) == []
            assert audit.scan_text("7e01 and 7f, then " + OTHER_ADDRESS) == []

    def test_reversed_and_trailing_addresses_are_read_correctly(self) -> None:
        """The reversed flag and a negative offset pick the right six bytes."""
        shown = spaced(OTHER_ADDRESS, ":")
        with Configured(PAYLOAD_ADDRESS_RULES=self.RULES):
            issues = audit.scan_text("7d02" + backwards(OTHER_ADDRESS))
            assert any("a reversed frame -> '" + shown in i for i in issues), issues
            issues = audit.scan_text("7c03" + "0102" + OTHER_ADDRESS)
            assert any("a trailing frame -> '" + shown in i for i in issues), issues
            assert audit.scan_text("7c03" + OTHER_ADDRESS + "0102") != []

    def test_line_number_is_the_line_of_the_address(self) -> None:
        """A payload split over two lines is reported where the address is."""
        frame = self.frame(OTHER_ADDRESS)
        text = "first\n" + frame[:6] + "\n" + frame[6:] + "\n"
        with Configured(PAYLOAD_ADDRESS_RULES=self.RULES):
            issues = audit.scan_text(text)
        assert any(issue.startswith("3: Hardware address inside") for issue in issues)


class PrivateValueTest(EngineTest):
    """Values from the private-values file."""

    def test_address_is_found_in_every_notation(self) -> None:
        """A hex value matches with any separator, in either byte order."""
        notations = {
            "colons": spaced(OTHER_ADDRESS, ":"),
            "hyphens, upper case": spaced(OTHER_ADDRESS, "-").upper(),
            "bare": OTHER_ADDRESS,
            "spaced": spaced(OTHER_ADDRESS),
            "byte list": "0x" + spaced(OTHER_ADDRESS, ", 0x"),
            "escapes": "\\x" + spaced(OTHER_ADDRESS, "\\x"),
            "reversed bare": backwards(OTHER_ADDRESS),
            "reversed colons": spaced(backwards(OTHER_ADDRESS), ":"),
            "inside a payload": "0201061bff" + OTHER_ADDRESS.upper() + "99",
            "inside a reversed payload": "0201 " + backwards(OTHER_ADDRESS) + "0a",
            "over two lines": OTHER_ADDRESS[:6] + '"\n    "' + OTHER_ADDRESS[6:],
        }
        for written in (OTHER_ADDRESS, spaced(OTHER_ADDRESS, ":").upper()):
            for name, text in notations.items():
                with self.subTest(written=written[:2], notation=name):
                    issues = audit.scan_text("x " + text, {written}, generic=False)
                    assert any("private value" in i for i in issues), labels(issues)
            assert audit.scan_text(PLACEHOLDER_ADDRESS, {written}, generic=False) == []

    def test_other_values_are_found_as_written(self) -> None:
        """A name matches in any case; a short value only as a whole word."""
        private = {PRIVATE_NAME, PRIVATE_SERIAL, PRIVATE_SHORT}
        hits = [
            "ssid: " + PRIVATE_NAME.upper(),
            "serial<" + PRIVATE_SERIAL + ">",
            "see " + PRIVATE_SHORT + ".",
        ]
        for line in hits:
            with self.subTest(line=line[:8]):
                assert audit.scan_text(line, private, generic=False) != []
        assert audit.scan_text("nothing private", private, generic=False) == []
        assert audit.scan_text("x" + PRIVATE_SHORT + "y", private, generic=False) == []

    def test_only_hex_bytes_are_matched_across_separators(self) -> None:
        """A UUID matches without its hyphens; a plain number only as written."""
        bare = OTHER_UUID.replace("-", "")
        assert audit.scan_text("ibeacon 0215" + bare, {OTHER_UUID}, generic=False) != []
        number = "20261222"
        assert audit.scan_text("serial " + number, {number}, generic=False) != []
        assert audit.scan_text("on 2026-12-22", {number}, generic=False) == []

    def test_private_value_is_never_printed(self) -> None:
        """Neither the private finding nor a generic one on that line shows it."""
        address = spaced(OTHER_ADDRESS, ":")
        text = "ssid " + PRIVATE_NAME + " on " + address + "\nother " + address
        with Configured(PAYLOAD_ADDRESS_RULES=PayloadRuleTest.RULES):
            issues = audit.scan_text(text, {PRIVATE_NAME, OTHER_ADDRESS})
        assert len(issues) >= len(text.splitlines()) * 2, labels(issues)
        for issue in issues:
            assert PRIVATE_NAME not in issue.lower(), issue
            assert OTHER_ADDRESS not in issue.lower().replace(":", ""), issue

    def test_raw_bytes_are_searched(self) -> None:
        """Binary data is searched for text, UTF-16 text and address bytes."""
        private = {PRIVATE_NAME, spaced(OTHER_ADDRESS, ":")}
        hits = {
            "text": PRIVATE_NAME.upper().encode(),
            "utf-16": PRIVATE_NAME.encode("utf-16-le"),
            "address text": spaced(OTHER_ADDRESS, "-").upper().encode(),
            "address bytes": bytes.fromhex(OTHER_ADDRESS),
            "reversed address bytes": bytes.fromhex(backwards(OTHER_ADDRESS)),
        }
        for name, needle in hits.items():
            with self.subTest(form=name):
                data = b"\x00\x01" + needle + b"\x02"
                assert audit.scan_bytes_for_private_values(data, private) != []
        assert audit.scan_bytes_for_private_values(b"\x00\x01\x02", private) == []
        assert audit.scan_bytes_for_private_values(b"\x00\x01\x02", set()) == []

    def test_file_names_are_checked(self) -> None:
        """A private value or an address in a file name is a finding."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            (root / ("capture-" + OTHER_ADDRESS + ".md")).write_text("x\n")
            (root / (spaced(OTHER_ADDRESS, "-") + ".txt")).write_text("x\n")
            _, failures = audit.audit_tree(root, {OTHER_ADDRESS})
        found = labels(failures)
        ending = "file name: matched one of your private values"
        matched = [failure for failure in failures if failure.endswith(ending)]
        assert len(matched) == len(failures) - 1, found
        assert "file name: Hardware address" in found, found
        assert OTHER_ADDRESS not in found.replace("-", ""), found

    def test_values_file_skips_comments_blank_and_short_lines(self) -> None:
        """load_private_values returns lower-case values of four characters or more."""
        with tempfile.TemporaryDirectory() as folder:
            values = pathlib.Path(folder) / "values.txt"
            lines = ["# my values", "", "abc", PRIVATE_NAME.upper(), "  bench-host  "]
            values.write_text("\n".join(lines) + "\n", encoding="utf-8")
            assert audit.load_private_values(values) == {PRIVATE_NAME, "bench-host"}


class FileTypeTest(EngineTest):
    """Files that may not be in the repository at all."""

    def audit_names(self, names: list[str]) -> tuple[int, list[str]]:
        """Audit a temporary tree that holds one small file per name."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            for name in names:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"{}\n")
            return audit.audit_tree(root)

    def test_capture_key_and_firmware_files_are_rejected(self) -> None:
        """Raw captures, logs, key material, firmware and archives are refused."""
        names = [
            "capture.jsonl", "dump.pcap", "trace.pklg", "hci.btsnoop", "boot.log",
            "server.pem", "device.key", "client.crt", "flash.bin", "app.elf",
            "plate.3mf", "bundle.zip", "session.har",
        ]  # fmt: skip
        checked, failures = self.audit_names(names)
        assert checked == len(names)
        assert len(failures) == len(names), labels(failures)
        assert all("forbidden file extension" in failure for failure in failures)

    def test_extra_forbidden_suffixes_are_rejected(self) -> None:
        """EXTRA_FORBIDDEN_SUFFIXES adds to the built-in list."""
        with Configured(EXTRA_FORBIDDEN_SUFFIXES={".txt"}):
            _, failures = self.audit_names(["notes.txt"])
        assert failures == ["notes.txt: forbidden file extension '.txt'"]

    def test_secret_scratch_and_unknown_files_are_rejected(self) -> None:
        """Only the example secrets file may have 'secret' in its name."""
        names = [
            "esphome/secrets.yaml", "esphome/secrets.example.yaml",
            ".local-capture.txt", "clip.mov", "photo.webp", "docs/ok.md",
            ".git/config", ".DS_Store", "__pycache__/x.pyc",
        ]  # fmt: skip
        checked, failures = self.audit_names(names)
        found = labels(failures)
        assert checked == len(names) - 3, found
        for expected in (
            "esphome/secrets.yaml: forbidden file name containing 'secret'",
            ".local-capture.txt: local bench scratch file",
            "clip.mov: unexpected file type '.mov'",
            "photo.webp: unsupported image type '.webp'",
        ):
            assert expected in found, found
        assert len(failures) == len(names) - 5, found

    def test_text_must_be_utf8_and_is_scanned(self) -> None:
        """A text file is decoded strictly and reported with its line number."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            (root / "latin.txt").write_bytes(b"caf\xe9\n")
            (root / "notes.md").write_text("fine\nrouter 192." + "168.1.1\n")
            checked, failures = audit.audit_tree(root)
        found = labels(failures)
        assert checked == len(failures), found
        assert "latin.txt: not valid UTF-8 text" in found, found
        assert "notes.md:2: Private LAN or CGNAT IPv4 address -> '" in found, found

    def test_symbolic_links_are_rejected(self) -> None:
        """A link is refused, because its target can be a private path."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            (root / "real.md").write_text("fine\n")
            try:
                (root / "link.md").symlink_to(root / "real.md")
                (root / "linked").symlink_to(root, target_is_directory=True)
            except OSError:
                self.skipTest("symbolic links are not available here")
            _, failures = audit.audit_tree(root)
        assert sorted(failures) == [
            "link.md: symbolic link (commit the file itself)",
            "linked: symbolic link (commit the file itself)",
        ]

    def test_forbidden_directories_are_reported_once(self) -> None:
        """A FORBIDDEN_DIRS folder is one finding, however many files it holds."""
        with Configured(FORBIDDEN_DIRS={"build-output"}):
            checked, failures = self.audit_names(
                ["build-output/a.txt", "esphome/build-output/b.txt", "ok.md"]
            )
        assert checked == 1
        assert failures == ["build-output/: forbidden folder (build output)"]


class MediaTest(EngineTest):
    """Images and models carry nothing but their picture or shape."""

    def test_clean_png_passes_and_metadata_chunks_do_not(self) -> None:
        """Text, EXIF, time, colour profile and other extra chunks are reported."""
        assert audit.check_png(tiny_png()) == []
        kinds = (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"iCCP", b"pHYs", b"gAMA")
        for kind in kinds:
            with self.subTest(chunk=kind):
                issues = audit.check_png(tiny_png(png_chunk(kind, b"Comment\x00desk")))
                assert any(kind.decode() in issue for issue in issues), labels(issues)

    def test_broken_png_is_reported(self) -> None:
        """Trailing bytes, a bad checksum and a cut-off file are findings."""
        assert any("trailing" in i for i in audit.check_png(tiny_png() + b"hidden"))
        broken = bytearray(tiny_png())
        broken[-5] ^= 0xFF
        assert any("CRC" in issue for issue in audit.check_png(bytes(broken)))
        assert audit.check_png(tiny_png()[:-6]) != []
        assert audit.check_png(b"not a png") == ["invalid PNG signature"]

    def test_clean_jpeg_passes_and_metadata_segments_do_not(self) -> None:
        """EXIF, XMP, ICC, IPTC, Adobe, vendor and comment segments are reported."""
        assert audit.check_jpeg(tiny_jpeg()) == []
        cases = {
            "APP1": jpeg_segment(0xE1, b"Exif\x00\x00II*\x00"),
            "APP1 EXIF/XMP": jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00"),
            "APP2": jpeg_segment(0xE2, b"ICC_PROFILE\x00\x01\x01"),
            "APP13": jpeg_segment(0xED, b"Photoshop 3.0\x00"),
            "APP14": jpeg_segment(0xEE, b"Adobe\x00"),
            "APP5": jpeg_segment(0xE5, b"vendor blob"),
            "COM": jpeg_segment(0xFE, b"shot on a workbench"),
        }
        for name, segment in cases.items():
            with self.subTest(segment=name):
                issues = audit.check_jpeg(tiny_jpeg(segment))
                assert any(name in issue for issue in issues), labels(issues)

    def test_broken_jpeg_is_reported(self) -> None:
        """Trailing bytes, a cut-off file and a wrong header are findings."""
        assert any("trailing" in i for i in audit.check_jpeg(tiny_jpeg() + b"\x00x"))
        assert audit.check_jpeg(tiny_jpeg()[:-2]) != []
        assert audit.check_jpeg(b"GIF89a") == ["invalid JPEG header"]

    def test_stl_header_and_size_are_checked(self) -> None:
        """A path or an identifier in the header, or hidden data, is a finding."""
        assert audit.check_stl(tiny_stl()) == []
        assert audit.check_stl(tiny_stl(b"enclosure tray, units mm")) == []
        home = ("/" + "Users/someone/models/box.stl").encode()
        issues = audit.check_stl(tiny_stl(home))
        assert any("file path" in issue for issue in issues), labels(issues)
        assert any("home path" in issue for issue in issues), labels(issues)
        assert any("does not match" in i for i in audit.check_stl(tiny_stl() + b"x"))
        marked = bytearray(tiny_stl())
        marked[84 + 48] = 0x41
        assert any("attribute" in issue for issue in audit.check_stl(bytes(marked)))
        assert any("non-printable" in i for i in audit.check_stl(tiny_stl(b"\x01\xff")))
        assert any("ASCII STL" in i for i in audit.check_stl(b"solid box\n" * 20))

    def test_gif_and_mp4_need_the_config_switch(self) -> None:
        """Other media types are refused unless EXTRA_MEDIA_SUFFIXES lists them."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            (root / "demo.gif").write_bytes(tiny_gif())
            (root / "demo.mp4").write_bytes(tiny_mp4())
            with Configured(EXTRA_MEDIA_SUFFIXES=set()):
                checked, failures = audit.audit_tree(root)
                assert len(failures) == checked, labels(failures)
            with Configured(EXTRA_MEDIA_SUFFIXES={".gif", ".mp4"}):
                assert audit.audit_tree(root) == (checked, [])

    def test_gif_comments_and_application_data_are_reported(self) -> None:
        """A GIF may hold frames, timing and the loop count only."""
        loop = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
        timing = b"\x21\xf9\x04\x00\x0a\x00\x00\x00"
        assert audit.check_gif(tiny_gif(loop + timing)) == []
        comment = b"\x21\xfe\x04desk\x00"
        assert any("comment" in i for i in audit.check_gif(tiny_gif(comment)))
        other = b"\x21\xff\x0bXMP DataXMP\x02hi\x00"
        assert any("application" in i for i in audit.check_gif(tiny_gif(other)))
        assert any("trailing" in i for i in audit.check_gif(tiny_gif() + b"more"))
        assert audit.check_gif(tiny_gif()[:-1]) != []
        assert audit.check_gif(b"not a gif at all") == ["invalid GIF header"]

    def test_mp4_location_device_and_time_are_reported(self) -> None:
        """An MP4 may not say where, when or on what it was recorded."""
        assert audit.check_mp4(tiny_mp4()) == []
        place = mp4_box(b"udta", mp4_box(b"\xa9xyz", b"+00.0000-000.0000/"))
        assert any("location" in i for i in audit.check_mp4(tiny_mp4(place)))
        maker = mp4_box(b"udta", mp4_box(b"\xa9mak", b"Example"))
        assert any("device make" in i for i in audit.check_mp4(tiny_mp4(maker)))
        dated = tiny_mp4(movie_times=b"\xe5\x00\x00\x00" * 2)
        assert any("time" in issue for issue in audit.check_mp4(dated))
        assert audit.check_mp4(tiny_mp4() + b"tail") != []
        assert audit.check_mp4(b"not an mp4 at all") == ["invalid MP4 header"]


class CommandLineTest(EngineTest):
    """Exit status and messages of the command line."""

    def setUp(self) -> None:
        """Give each test an empty directory and run it without a values file."""
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = pathlib.Path(folder).resolve()
        self.tree = self.folder / "tree"
        self.tree.mkdir()
        (self.tree / "notes.md").write_text("fine\n", encoding="utf-8")
        saved = os.environ.pop("AUDIT_PRIVATE_VALUES", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "AUDIT_PRIVATE_VALUES", saved)

    def test_clean_tree_exits_zero(self) -> None:
        """A clean tree passes and the missing values file is noted."""
        status, output, errors = run_cli("--root", str(self.tree))
        assert status == EXIT_CLEAN, errors
        assert output.startswith("AUDIT PASSED: 1 files, 0 private values checked")
        assert "note: no --private-values file given" in errors

    def test_findings_exit_one_and_hide_private_values(self) -> None:
        """Findings go to standard error and never show a private value."""
        values = self.folder / "values.txt"
        values.write_text(spaced(OTHER_ADDRESS, ":") + "\n", encoding="utf-8")
        leak = "tag " + spaced(OTHER_ADDRESS, "-") + "\n"
        (self.tree / "leak.md").write_text(leak, encoding="utf-8")
        arguments = ("--root", str(self.tree), "--private-values", str(values))
        status, output, errors = run_cli(*arguments)
        assert status == EXIT_FINDINGS
        assert output == ""
        assert errors.startswith("AUDIT FAILED (2 issue(s) across 2 files):"), errors
        assert "  [FAIL] leak.md:1: matched one of your private values" in errors
        assert OTHER_ADDRESS not in errors.lower().replace("-", "").replace(":", "")

    def test_values_file_from_the_environment_is_used(self) -> None:
        """AUDIT_PRIVATE_VALUES names the values file when the option is absent."""
        values = self.folder / "values.txt"
        values.write_text(PRIVATE_NAME + "\n", encoding="utf-8")
        os.environ["AUDIT_PRIVATE_VALUES"] = str(values)
        self.addCleanup(os.environ.pop, "AUDIT_PRIVATE_VALUES", None)
        status, output, _ = run_cli("--root", str(self.tree))
        assert status == EXIT_CLEAN
        assert "1 private values checked" in output
        values.write_text("# nothing yet\n", encoding="utf-8")
        status, _, errors = run_cli("--root", str(self.tree))
        assert status == EXIT_CLEAN
        assert "holds no usable value" in errors

    def test_values_file_inside_the_repository_is_refused(self) -> None:
        """The values file must live outside the audited directory."""
        inside = self.tree / "values.txt"
        inside.write_text(PRIVATE_NAME + "\n", encoding="utf-8")
        arguments = ("--root", str(self.tree), "--private-values", str(inside))
        status, _, errors = run_cli(*arguments)
        assert status == EXIT_USAGE
        assert "must live outside the repository" in errors
        status, _, errors = run_cli("--private-values", str(ROOT / "LICENSE"))
        assert status == EXIT_USAGE

    def test_missing_values_file_and_bad_config_are_usage_errors(self) -> None:
        """A wrong path or a wrong config block exits with status 2, not 1."""
        missing = str(self.folder / "absent.txt")
        status, _, errors = run_cli(
            "--root", str(self.tree), "--private-values", missing
        )
        assert status == EXIT_USAGE
        assert "does not exist" in errors
        with Configured(UUID_CHECK="sometimes"):
            status, _, errors = run_cli("--root", str(self.tree))
        assert status == EXIT_USAGE
        assert "UUID_CHECK" in errors
        with Configured(ALLOWED_ADDRESSES={spaced(OTHER_ADDRESS, ":").upper()}):
            assert run_cli("--root", str(self.tree))[0] == EXIT_USAGE


if __name__ == "__main__":
    unittest.main()
