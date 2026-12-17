"""Setup copy stays in step with the code, and the key migration keeps every setting."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "amazfit_helio_ble"
sys.path.insert(0, str(COMP))

from migration import migrate_key_to_data

STRINGS = json.loads((COMP / "strings.json").read_text())
FLOW_SRC = (COMP / "config_flow.py").read_text()
FLOW_PLACEHOLDERS = {"dashboard", "name", "tries_left", "bluetooth_url", "short"}


def test_strings_match_english_translation() -> None:
    assert STRINGS == json.loads((COMP / "translations" / "en.json").read_text())


def test_every_step_and_key_used_in_code_has_text() -> None:
    cfg = STRINGS["config"]
    for step in re.findall(r'(?<!next_)step_id="([a-z_]+)"', FLOW_SRC):
        assert step in cfg["step"] or step in STRINGS["options"]["step"], step
    for action in re.findall(r'progress_action="([a-z_]+)"', FLOW_SRC):
        assert action in cfg["progress"], action
    for reason in re.findall(r'reason="([a-z_]+)"', FLOW_SRC):
        assert reason in cfg["abort"], reason
    assert "invalid_auth_key" in cfg["error"]
    failures = re.search(r"ZEPP_FAILURES = \(([^)]*)\)", FLOW_SRC).group(1)
    codes = re.findall(r'"([a-z_]+)"', failures)
    assert {"invalid_auth", "rate_limited", "zepp_changed", "no_devices", "cannot_reach_zepp"} <= set(codes)
    for code in codes:
        assert f"zepp_failed_{code}" in cfg["step"], code
    for menu_step in ("choose", "reauth_confirm", "reconfigure", "key_rejected", *(f"zepp_failed_{c}" for c in codes)):
        assert set(cfg["step"][menu_step]["menu_options"]) == {"zepp_sign_in", "paste_key", "heart_rate_only"}


def _walk(node: object):
    if isinstance(node, dict):
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, str):
        yield node


def test_placeholders_are_ones_the_flow_supplies() -> None:
    for text in _walk(STRINGS["config"]) :
        for ph in re.findall(r"{([a-z_]+)}", text):
            assert ph in FLOW_PLACEHOLDERS, (ph, text)


def test_abort_texts_only_use_placeholders_their_abort_supplies() -> None:
    for reason, text in STRINGS["config"]["abort"].items():
        allowed = {"bluetooth_url"} if reason == "no_bluetooth" else set()
        assert set(re.findall(r"{([a-z_]+)}", text)) <= allowed, (reason, text)


def test_copy_rules() -> None:
    for text in _walk({k: STRINGS[k] for k in ("config", "options")}):
        assert "—" not in text and "!" not in text, text
        for word in ("GATT", "HCI", "BLE", "hex", "handshake"):
            assert word not in text, (word, text)


def test_migration_moves_key_from_options() -> None:
    data = {"address": "AA:BB:CC:00:11:22", "auth_key": "", "continuous_hr": False}
    options = {"auth_key": "00112233445566778899aabbccddeeff", "continuous_hr": True, "poll_interval": 120}
    new_data, new_options = migrate_key_to_data(data, options)
    assert new_data["auth_key"] == options["auth_key"]
    assert new_options == {"continuous_hr": True, "poll_interval": 120}
    # An older version reads options first, then data: it still finds the same key.
    assert new_options.get("auth_key", new_data.get("auth_key")) == options["auth_key"]


def test_migration_leaves_data_only_entries_alone() -> None:
    data = {"address": "AA:BB:CC:00:11:22", "auth_key": "00112233445566778899aabbccddeeff"}
    assert migrate_key_to_data(data, {}) == (data, {})
    assert migrate_key_to_data({"address": "x"}, {})[0]["auth_key"] == ""


def test_every_done_screen_has_card_variants() -> None:
    done = STRINGS["config"]["create_entry"]
    for base in ("ready", "ready_hr_only"):
        assert "{dashboard}" in done[f"{base}_card"]
        assert "{dashboard}" in done[f"{base}_card_failed"]
        assert "Community" in done[base] and "By card" in done[base]
    step = STRINGS["config"]["step"]["add_card"]
    assert step["data"]["dashboard"] and step["data_description"]["dashboard"]
    assert STRINGS["selector"]["add_card"]["options"]["not_now"] == "Not now"
