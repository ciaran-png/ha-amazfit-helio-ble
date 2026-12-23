"""One Endpoint 0x004B log transfer, start to close, against a scripted strap."""
from __future__ import annotations

import asyncio
import datetime as dt
import struct
import sys
import zlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import coordinator as co  # noqa: E402

SINCE = dt.datetime(2026, 3, 10, 6, 30, tzinfo=dt.timezone(dt.timedelta(hours=-5)))
DATA = bytes(range(256)) * 4  # 1024 bytes: five packets of up to 243
SUCCESS = b"\x10\x02\x01" + struct.pack("<I", zlib.crc32(DATA))
CUT_SHORT = b"\x10\x02\x32\x00\x00\x00\x00"


def _packets(data: bytes = DATA, size: int = 243) -> list[bytes]:
    return [bytes([i & 0xFF]) + data[off : off + size] for i, off in enumerate(range(0, len(data), size))]


class ScriptedStrap:
    """Answers the three commands of a transfer the way the strap does."""

    def __init__(self, coord, *, packets=None, closing=SUCCESS, late=0, announced=len(DATA)) -> None:
        self.coord, self.closing, self.late, self.announced = coord, closing, late, announced
        self.packets = _packets() if packets is None else packets
        self.sent: list[bytes] = []

    def _reply(self, header: bytes) -> None:
        if self.coord._4b_expected_cmd in (None, header[1]):
            self.coord._4b_last_hdr = header
            self.coord._4b_event.set()

    async def send(self, _client, _codec, _endpoint, payload: bytes, encrypt=None) -> None:
        self.sent.append(payload)
        if payload[0] == 0x01:
            self._reply(b"\x10\x01\x01" + struct.pack("<I", self.announced) + payload[2:10])
        elif payload[0] == 0x02:
            on_time = len(self.packets) - self.late
            self.coord._4b_packets.extend(self.packets[:on_time])
            if self.closing is not None:
                self._reply(self.closing)
            # A proxy can hand over the last packets after the closing reply
            asyncio.get_running_loop().call_later(0.01, self.coord._4b_packets.extend, self.packets[on_time:])
        elif payload[0] == 0x03:
            self._reply(b"\x10\x03\x01")


def _coordinator() -> co.HelioBleCoordinator:
    coord = co.HelioBleCoordinator.__new__(co.HelioBleCoordinator)
    coord._4b_packets, coord._4b_last_hdr, coord._4b_expected_cmd = [], b"", None
    coord._4b_event = asyncio.Event()
    coord._4b_unsettled = False
    return coord


async def _read(coord, strap, client=None, **timeouts) -> dict:
    coord._send_zepp = strap.send
    if client is None:
        client = MagicMock()
        client.is_connected = True
    timeouts = {"start_timeout": 0.2, "complete_timeout": 0.2, "drain_s": 0.05, **timeouts}
    return await coord._fetch_4b_transaction(client, MagicMock(), 0x2E, SINCE, **timeouts)


def _transfer(**script) -> tuple[dict, ScriptedStrap]:
    async def run():
        coord = _coordinator()
        strap = ScriptedStrap(coord, **script)
        result = await _read(coord, strap)
        assert coord._4b_unsettled is (result["error"] is not None)
        return result, strap

    return asyncio.run(run())


def test_a_whole_transfer_is_checked_and_closed_without_moving_the_cursor() -> None:
    result, strap = _transfer()
    assert result["raw"] == DATA and result["error"] is None
    assert (result["seq_ok"], result["crc_ok"], result["declared_units"]) == (True, True, len(DATA))
    assert [p[:1] for p in strap.sent] == [b"\x01", b"\x02", b"\x03"]
    assert strap.sent[0][1] == 0x2E and strap.sent[-1] == b"\x03\x00"


def test_packets_that_land_after_the_closing_reply_still_count() -> None:
    result, _ = _transfer(late=2)
    assert result["raw"] == DATA


def test_a_repeated_packet_is_dropped() -> None:
    packets = _packets()
    result, _ = _transfer(packets=[*packets[:2], packets[1], *packets[2:]])
    assert result["raw"] == DATA and result["duplicates"] == 1


@pytest.mark.parametrize(
    ("script", "error", "kept"),
    [
        pytest.param({"packets": _packets()[:3], "closing": CUT_SHORT}, "the strap ended the transfer early", 729, id="cut short by the strap"),
        pytest.param({"packets": _packets()[:3], "closing": CUT_SHORT, "late": 1}, "the strap ended the transfer early", 729, id="cut short, last packet late"),
        pytest.param({"packets": _packets()[:2], "closing": None}, "no completion reply from the strap", 486, id="no closing reply"),
        pytest.param({"packets": [p for i, p in enumerate(_packets()) if i != 2]}, "sequence mismatch", 486, id="a packet missing"),
        pytest.param({"packets": [], "closing": CUT_SHORT}, "the strap ended the transfer early", 0, id="nothing sent"),
        pytest.param(
            {"packets": [p for i, p in enumerate(_packets()) if i != 2], "closing": CUT_SHORT},
            "the strap ended the transfer early",
            486,
            id="cut short with a packet missing",
        ),
        pytest.param(
            {"packets": [p for i, p in enumerate(_packets()) if i != 1], "closing": None},
            "no completion reply from the strap",
            243,
            id="no closing reply and a packet missing",
        ),
    ],
)
def test_a_transfer_that_fails_keeps_only_its_in_order_start(script, error, kept) -> None:
    result, strap = _transfer(**script)
    assert result["raw"] == b"" and result["error"] == error
    assert result["partial"] == DATA[:kept]
    assert strap.sent[-1] == b"\x03\x00"


def test_a_wrong_checksum_keeps_nothing() -> None:
    result, _ = _transfer(closing=b"\x10\x02\x01" + struct.pack("<I", zlib.crc32(DATA) ^ 1))
    assert (result["raw"], result["partial"], result["error"]) == (b"", b"", "CRC mismatch")


def test_an_empty_log_asks_for_no_data() -> None:
    result, strap = _transfer(announced=0, packets=[])
    assert result["declared_units"] == 0 and result["raw"] == b"" and result["error"] is None
    assert [p[:1] for p in strap.sent] == [b"\x01", b"\x03"]


def test_an_unknown_log_type_is_reported() -> None:
    async def run():
        coord = _coordinator()

        async def send(_client, _codec, _endpoint, payload, encrypt=None):
            coord._4b_last_hdr = b"\x10\x01\x03"
            coord._4b_event.set()

        coord._send_zepp = send
        client = MagicMock()
        client.is_connected = True
        return await coord._fetch_4b_transaction(client, MagicMock(), 0xEE, SINCE, start_timeout=0.2)

    result = asyncio.run(run())
    assert result["error"] == "unexpected start reply from the strap" and result["raw"] == b""


def test_what_arrived_before_the_link_dropped_is_kept_as_the_in_order_start() -> None:
    async def run():
        coord = _coordinator()
        strap = ScriptedStrap(coord, packets=_packets()[:2], closing=None)
        client = MagicMock()
        client.is_connected = True

        async def send(*args, **kw):
            await strap.send(*args, **kw)
            if args[3][0] == 0x02:
                client.is_connected = False

        coord._send_zepp = send
        result = await coord._fetch_4b_transaction(
            client, MagicMock(), 0x2E, SINCE, start_timeout=0.2, complete_timeout=3.0, drain_s=0.05
        )
        return result, strap

    result, strap = asyncio.run(run())
    assert result["raw"] == b"" and result["partial"] == DATA[:486]
    assert strap.sent[-1] == b"\x02"  # nothing more is written to a link that is gone


# --- a reply that comes late must not answer the next read ---------------------------------------


class SlowStrap(ScriptedStrap):
    """Answers the first start command only after the reader has given up on it."""

    def __init__(self, coord, *, late_by: float) -> None:
        super().__init__(coord)
        self.late_by, self.starts = late_by, 0

    async def send(self, _client, _codec, _endpoint, payload: bytes, encrypt=None) -> None:
        if payload[0] == 0x01:
            self.starts += 1
            if self.starts == 1:
                self.sent.append(payload)
                # The answer to this request: 4330 units from a quarter of an hour earlier
                late = b"\x10\x01\x01" + struct.pack("<I", 4330) + bytes(8)
                asyncio.get_running_loop().call_later(self.late_by, self._reply, late)
                return
        await super().send(_client, _codec, _endpoint, payload, encrypt)


def test_a_late_reply_is_waited_out_before_the_next_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(co, "_4B_SETTLE_QUIET_S", 0.15)

    async def run():
        coord = _coordinator()
        strap = SlowStrap(coord, late_by=0.3)
        first = await _read(coord, strap)
        assert first["error"] == "no start reply from the strap" and coord._4b_unsettled is True
        second = await _read(coord, strap)
        return second, strap, coord

    second, strap, coord = asyncio.run(run())
    # Without the wait the second read would have taken the 4330-unit header for its own
    assert second["declared_units"] == len(DATA) and second["raw"] == DATA
    assert [p[:1] for p in strap.sent] == [b"\x01", b"\x03", b"\x01", b"\x02", b"\x03"]
    assert coord._4b_unsettled is False


def test_the_wait_ends_on_its_own_when_the_strap_never_falls_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(co, "_4B_SETTLE_QUIET_S", 0.05)
    monkeypatch.setattr(co, "_4B_SETTLE_MAX_S", 0.3)

    async def run():
        coord = _coordinator()
        coord._4b_unsettled = True
        strap = ScriptedStrap(coord)
        coord._send_zepp = strap.send
        client = MagicMock()
        client.is_connected = True
        loop = asyncio.get_running_loop()
        started = loop.time()

        def chatter() -> None:
            coord._4b_packets.append(b"\x09stray")
            if loop.time() - started < 1.0:
                loop.call_later(0.02, chatter)

        chatter()
        await coord._settle_4b(client, MagicMock())
        return loop.time() - started, coord

    took, coord = asyncio.run(run())
    assert 0.25 < took < 0.9
    assert coord._4b_unsettled is False and coord._4b_packets == []


def test_a_read_that_raises_leaves_the_channel_marked() -> None:
    async def run():
        coord = _coordinator()

        async def send(*_args, **_kw):
            raise RuntimeError("write failed")

        coord._send_zepp = send
        client = MagicMock()
        client.is_connected = True
        with pytest.raises(RuntimeError):
            await coord._fetch_4b_transaction(client, MagicMock(), 0x2E, SINCE)
        return coord

    assert asyncio.run(run())._4b_unsettled is True


def _reply(count: int, first: dt.datetime) -> dict:
    local = first.astimezone(SINCE.tzinfo)
    header = b"\x10\x01\x01" + struct.pack(
        "<IHBBBBBb", count, local.year, local.month, local.day, local.hour, local.minute, local.second, -20
    )
    return {"start_header": header + b"\x00"}


NOW = SINCE + dt.timedelta(minutes=10)


@pytest.mark.parametrize(
    ("count", "first", "record_size", "fits"),
    [
        pytest.param(80, SINCE, 8, True, id="ten minutes from the requested minute"),
        pytest.param(80, SINCE - dt.timedelta(seconds=45), 8, True, id="from the top of the requested minute"),
        pytest.param(80, SINCE - dt.timedelta(minutes=5), 8, False, id="from before the request"),
        pytest.param(80, NOW + dt.timedelta(minutes=30), 8, False, id="from the future"),
        pytest.param(4330, SINCE, 8, False, id="not a whole number of records"),
        pytest.param(8 * 70, SINCE, 8, False, id="more minutes than have passed"),
        pytest.param(4330, SINCE + dt.timedelta(minutes=2), None, True, id="a log of timed records of any length"),
        pytest.param(4330, SINCE - dt.timedelta(days=1), None, False, id="timed records from before the request"),
    ],
)
def test_a_reply_is_checked_against_the_request(count, first, record_size, fits) -> None:
    coord = _coordinator()
    found = coord._first_record_time(0x2E, _reply(count, first), SINCE, NOW, record_size)
    assert (found == first) if fits else (found is None)
    assert coord._4b_unsettled is (not fits)


def test_a_reply_without_a_readable_time_is_not_the_answer() -> None:
    coord = _coordinator()
    assert coord._first_record_time(0x2E, {"start_header": b"\x10\x01\x01\x05"}, SINCE, NOW) is None
    assert coord._first_record_time(0x2E, {"start_header": b""}, SINCE, NOW) is None
