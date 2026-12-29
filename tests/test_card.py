"""Checks for the Helio Strap dashboard card and the code that serves it."""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "amazfit_helio_ble"
CARD = COMPONENT / "frontend" / "amazfit-helio-card.js"


def test_card_file_is_small_and_self_contained() -> None:
    src = CARD.read_text(encoding="utf-8")
    assert len(src.encode()) < 64 * 1024
    # No outside requests: the only URL is the documentation link.
    urls = re.findall(r"https?://[^\s\"'`)]+", src)
    assert urls == ["https://github.com/ciaran-png/ha-amazfit-helio-ble#the-dashboard-card"]
    assert "import " not in re.sub(r"//.*|/\*[\s\S]*?\*/", "", src).split("(() =>")[0]
    assert "fetch(" not in src


def test_card_guards_double_load() -> None:
    src = CARD.read_text(encoding="utf-8")
    assert 'if (!customElements.get(TAG)) customElements.define(TAG' in src
    assert "window.customCards.some((c) => c.type === TAG)" in src


def test_card_copy_rules() -> None:
    src = CARD.read_text(encoding="utf-8")
    strings = re.findall(r'"([^"\n]{12,})"', src) + re.findall(r"`([^`\n]{12,})`", src)
    text = " ".join(strings)
    assert "—" not in src  # no em dashes anywhere
    for word in ("GATT", "HCI", "BLE"):
        assert word not in text
    assert "!" not in re.sub(r"!==?|!\w|!\(|!this|!c\.|!e|!s|!id|!hr|!last|!all", "", text)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_card_parses_and_registers() -> None:
    """Load the card in node with tiny DOM stand-ins and check what it registers."""
    script = f"""
      globalThis.window = globalThis;
      class HTMLElement {{ attachShadow() {{ return {{}}; }} }}
      globalThis.HTMLElement = HTMLElement;
      const defined = {{}};
      globalThis.customElements = {{ get: (n) => defined[n], define: (n, c) => {{ defined[n] = c; }} }};
      require({str(CARD)!r});
      require({str(CARD)!r}); // second load must be a no-op
      const C = defined["amazfit-helio-card"];
      const hass = {{ entities: {{
        "sensor.x_heart_rate": {{ entity_id: "sensor.x_heart_rate", platform: "amazfit_helio_ble", device_id: "dev1" }},
        "light.y": {{ entity_id: "light.y", platform: "hue", device_id: "dev2" }} }} }};
      const out = {{
        cards: window.customCards.length,
        stub: C.getStubConfig(hass),
        sugg: window.customCards[0].getEntitySuggestion(hass, "sensor.x_heart_rate"),
        none: window.customCards[0].getEntitySuggestion(hass, "light.y"),
        form: C.getConfigForm().schema.map((s) => s.name),
      }};
      let threw = false; try {{ C.getConfigForm().assertConfig({{}}); }} catch (e) {{ threw = true; }}
      out.assert = threw;
      console.log(JSON.stringify(out));
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    import json

    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["cards"] == 1
    assert out["stub"]["device"] == "dev1"
    assert out["stub"]["type"] == "custom:amazfit-helio-card"
    assert out["sugg"]["config"]["device"] == "dev1"
    assert out["sugg"]["config"]["type"] == "custom:amazfit-helio-card"
    assert out["none"] is None
    assert out["form"][:2] == ["device", "name"]
    assert out["assert"] is True


def test_manifest_loads_frontend_and_http() -> None:
    import json

    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    assert {"frontend", "http"} <= set(manifest["dependencies"])


def _load_frontend_module():
    pytest.importorskip("homeassistant")
    sys.path.insert(0, str(ROOT / "custom_components"))
    import importlib

    return importlib.import_module("amazfit_helio_ble.frontend")


def test_card_url_has_version_and_hash() -> None:
    fe = _load_frontend_module()
    assert fe.card_url("0.1.3", "abcd1234") == "/amazfit_helio_ble/frontend/amazfit-helio-card.js?v=0.1.3-abcd1234"
    assert len(fe._file_hash(fe.CARD_PATH)) == 8


def test_register_card_runs_once_and_tolerates_reregister() -> None:
    fe = _load_frontend_module()

    async def run() -> None:
        hass = MagicMock()
        hass.data = {}
        hass.async_add_executor_job = AsyncMock(return_value="deadbeef")
        hass.http.async_register_static_paths = AsyncMock(side_effect=RuntimeError("already"))
        integration = MagicMock(version="9.9.9")
        with (
            patch.object(fe, "async_get_integration", AsyncMock(return_value=integration)),
            patch.object(fe, "add_extra_js_url") as add_url,
        ):
            await fe.async_register_card(hass)
            await fe.async_register_card(hass)
        add_url.assert_called_once_with(hass, "/amazfit_helio_ble/frontend/amazfit-helio-card.js?v=9.9.9-deadbeef")
        assert hass.http.async_register_static_paths.await_count == 1

    asyncio.run(run())


def test_register_card_skips_when_file_missing() -> None:
    fe = _load_frontend_module()

    async def run() -> None:
        hass = MagicMock()
        hass.data = {}
        hass.async_add_executor_job = AsyncMock(side_effect=OSError("gone"))
        with patch.object(fe, "add_extra_js_url") as add_url:
            await fe.async_register_card(hass)
        add_url.assert_not_called()

    asyncio.run(run())


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("in_range", ["on", "off"])
def test_the_card_says_that_the_strap_is_left_to_the_phone(in_range: str) -> None:
    """In its header, whether or not the strap is still heard, and when a button is pressed that needs the strap."""
    script = f"""
      globalThis.window = globalThis;
      globalThis.HTMLElement = class {{ attachShadow() {{ return {{}}; }} }};
      const defined = {{}};
      globalThis.customElements = {{ get: (n) => defined[n], define: (n, c) => {{ defined[n] = c; }} }};
      require({str(CARD)!r});
      const card = new defined["amazfit-helio-card"]();
      const entities = {{}}, states = {{}};
      for (const [id, key, state] of [
        ["button.strap_sync_now", "sync_now", "unknown"], ["button.strap_vibrate_wrist", "vibrate_wrist", "unknown"],
        ["binary_sensor.strap_in_bluetooth_range", "in_range", {in_range!r}], ["switch.strap_pause_for_phone_app", "phone_pause", "on"],
      ]) {{
        entities[id] = {{ entity_id: id, platform: "amazfit_helio_ble", device_id: "one", translation_key: key }};
        states[id] = {{ state, attributes: {{}}, last_changed: "2026-01-01T00:00:00Z" }};
      }}
      Object.assign(card, {{ _config: {{ device: "one", layout: "full" }}, _live: {{}}, _renderActions() {{}}, _update() {{}} }});
      card.hass = {{ entities, states, callService: async () => {{ throw new Error("refused"); }} }};
      (async () => {{
        console.log(card._status().text);
        for (const key of ["sync", "buzz"]) {{ await card._press(key); console.log(card._feedback.error); }}
        process.exit(0);
      }})();
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    left = "The strap is left to your phone right now. Turn off Pause for Phone App first."
    assert res.stdout.splitlines() == ["Left to your phone", left, left]
