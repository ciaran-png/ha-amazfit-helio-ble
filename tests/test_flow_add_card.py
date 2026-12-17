"""The add-card step: only in a first setup, and nothing of it is saved. Values are invented."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_REAUTH, SOURCE_RECONFIGURE  # noqa: E402

from custom_components.amazfit_helio_ble import config_flow as cf  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"
FAKE_KEY = "00112233445566778899aabbccddeeff"


def _flow(source: str = SOURCE_BLUETOOTH) -> cf.AmazfitHelioBleConfigFlow:
    flow = cf.AmazfitHelioBleConfigFlow()
    flow.hass = MagicMock()
    flow.context = {"source": source}
    flow.handler = "amazfit_helio_ble"
    flow.flow_id = "f1"
    flow._address = FAKE_ADDRESS
    flow._key = FAKE_KEY
    return flow


def _choices(monkeypatch: pytest.MonkeyPatch, choices: list[tuple[str, str]]) -> list[int]:
    calls: list[int] = []

    async def fake(hass: object) -> list[tuple[str, str]]:
        calls.append(1)
        return choices

    monkeypatch.setattr(cf, "async_dashboard_choices", fake)
    return calls


def test_first_setup_asks_then_creates_with_nothing_extra_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    _choices(monkeypatch, [("wall", "Wall"), ("lovelace", "Home")])
    flow = _flow()
    form = asyncio.run(flow.async_step_finish())
    assert form["type"] == "form" and form["step_id"] == "add_card"
    schema = form["data_schema"].schema
    (key,) = schema
    assert key.default() == "lovelace"
    options = [o["value"] for o in schema[key].config["options"]]
    assert options == ["wall", "lovelace", cf.NOT_NOW]
    done = asyncio.run(flow.async_step_add_card({"dashboard": "wall"}))
    assert done["type"] == "create_entry"
    assert set(done["data"]) == {"address", "auth_key", "continuous_hr"}
    assert "wall" not in repr(done["data"]) and not done.get("options")
    assert flow._card_dashboard == "wall"


def test_no_dashboard_that_qualifies_skips_the_step(monkeypatch: pytest.MonkeyPatch) -> None:
    _choices(monkeypatch, [])
    done = asyncio.run(_flow().async_step_finish())
    assert done["type"] == "create_entry" and done["description"] == "ready"


@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
def test_reauth_and_reconfigure_never_ask(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    calls = _choices(monkeypatch, [("lovelace", "Home")])
    flow = _flow(source)
    entry = SimpleNamespace(entry_id="e1", data={"address": FAKE_ADDRESS}, options={})
    monkeypatch.setattr(flow, "_existing_entry", lambda: entry)
    monkeypatch.setattr(flow, "async_update_reload_and_abort", lambda *a, **k: {"type": "abort", "reason": k["reason"]})
    result = asyncio.run(flow.async_step_finish())
    assert result["type"] == "abort" and not calls


def test_hook_adds_the_card_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple] = []

    async def fake_finish(hass: object, result: dict, key: str | None, card_type: str) -> dict:
        seen.append((key, card_type))
        raise RuntimeError("anything")

    monkeypatch.setattr(cf, "async_finish_card", fake_finish)
    flow = _flow()
    flow._card_dashboard = "wall"
    result = {"type": "create_entry", "description": "ready"}
    assert asyncio.run(flow.async_on_create_entry(result)) is result
    assert seen == [("wall", "custom:amazfit-helio-card")]
