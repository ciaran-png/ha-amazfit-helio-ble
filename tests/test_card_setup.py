"""Loading the card and adding it to a dashboard. Runs without Home Assistant.

card_setup.py is loaded straight from its file, so the package (which needs
Home Assistant) is not imported. Every id and name here is invented.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODULE = next(ROOT.glob("custom_components/*/card_setup.py"))
_spec = importlib.util.spec_from_file_location("card_setup_under_test", MODULE)
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)

CARD_TYPE = "custom:test-card"
DEVICE = "device0001"
URL_BASE = "/test_domain/frontend/test-card.js"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ------------------------------------------------------------------ fakes
class ConfigNotFound(Exception):
    pass


class FakeDashboard:
    def __init__(self, config: Any, mode: str = "storage", title: str | None = None, fail_save: bool = False):
        self._config = config
        self.mode = mode
        self.config = {"title": title} if title else None
        self.saved: list[dict] = []
        self.fail_save = fail_save

    async def async_load(self, force: bool) -> dict:
        if self._config is None:
            raise ConfigNotFound
        return self._config

    async def async_save(self, config: dict) -> None:
        if self.fail_save:
            raise RuntimeError("disk full")
        self.saved.append(config)
        self._config = config


class FakeResources:
    def __init__(self, items: list[dict] | None = None):
        self._stored = items or []
        self.loaded = False
        self.calls: list[tuple] = []

    async def async_get_info(self) -> dict:
        self.loaded = True
        return {"resources": len(self._stored)}

    def async_items(self) -> list[dict]:
        return list(self._stored) if self.loaded else []

    async def async_create_item(self, data: dict) -> dict:
        assert self.loaded
        item = {"id": f"id{len(self._stored)}", "type": data["res_type"], "url": data["url"]}
        self._stored.append(item)
        self.calls.append(("create", data["url"]))
        return item

    async def async_update_item(self, item_id: str, data: dict) -> dict:
        for item in self._stored:
            if item["id"] == item_id:
                item["url"] = data["url"]
        self.calls.append(("update", item_id, data["url"]))
        return {}

    async def async_delete_item(self, item_id: str) -> None:
        self._stored = [i for i in self._stored if i["id"] != item_id]
        self.calls.append(("delete", item_id))


def hass_with(dashboards: dict | None = None, resources: Any = None, mode: str = "storage") -> Any:
    data = SimpleNamespace(resource_mode=mode, resources=resources or FakeResources(), dashboards=dashboards or {})
    return SimpleNamespace(data={"lovelace": data})


SECTIONS = {"views": [{"type": "sections", "title": "Home", "sections": [{"type": "grid", "cards": []}]}]}
MASONRY = {"views": [{"title": "Home", "cards": [{"type": "entities", "entities": []}]}]}
PANEL = {"views": [{"type": "panel", "cards": [{"type": "map"}]}]}
STRATEGY = {"strategy": {"type": "original-states"}}
VIEW_STRATEGY = {"views": [{"strategy": {"type": "areas"}}]}


# ------------------------------------------------------------ dashboard kinds
def test_sections_view_gets_a_new_section_at_the_end() -> None:
    new = cs.with_card(SECTIONS, {"type": CARD_TYPE, "device": DEVICE})
    sections = new["views"][0]["sections"]
    assert len(sections) == 2
    assert sections[-1] == {"type": "grid", "cards": [{"type": CARD_TYPE, "device": DEVICE}]}
    assert sections[0] == SECTIONS["views"][0]["sections"][0]
    assert len(SECTIONS["views"][0]["sections"]) == 1, "the original is not changed"


def test_masonry_view_gets_the_card_at_the_end() -> None:
    new = cs.with_card(MASONRY, {"type": CARD_TYPE, "device": DEVICE})
    assert new["views"][0]["cards"][-1] == {"type": CARD_TYPE, "device": DEVICE}
    assert new["views"][0]["cards"][0] == MASONRY["views"][0]["cards"][0]


@pytest.mark.parametrize("config", [PANEL, STRATEGY, VIEW_STRATEGY, {"views": []}, {}, None, "x"])
def test_dashboards_without_a_safe_place_are_not_offered(config: Any) -> None:
    assert cs.target_view(config) is None
    if isinstance(config, dict):
        assert cs.with_card(config, {"type": CARD_TYPE, "device": DEVICE}) is None


def test_panel_first_then_sections_uses_the_sections_view() -> None:
    config = {"views": [PANEL["views"][0], SECTIONS["views"][0]]}
    assert cs.target_view(config) == 1


def test_choices_keep_only_storage_dashboards_with_saved_views() -> None:
    dashboards = {
        None: FakeDashboard(None),  # auto-generated
        "lovelace": FakeDashboard(SECTIONS, title="Home"),
        "masonry-one": FakeDashboard(MASONRY, title="Wall"),
        "strategy-one": FakeDashboard(STRATEGY, title="Areas"),
        "panel-one": FakeDashboard(PANEL, title="Map"),
        "yaml-one": FakeDashboard(SECTIONS, mode="yaml", title="Demo"),
        "missing": FakeDashboard(None, title="Empty"),
    }
    choices = run(cs.async_dashboard_choices(hass_with(dashboards)))
    assert choices == [("lovelace", "Home"), ("masonry-one", "Wall")]
    assert cs.pick_default(choices) == "lovelace"
    assert cs.pick_default([("masonry-one", "Wall")]) == "masonry-one"


def test_a_dashboard_hidden_from_the_sidebar_is_offered_only_as_a_last_resort() -> None:
    hidden = FakeDashboard(SECTIONS, title="Old overview")
    hidden.config["show_in_sidebar"] = False
    wall = FakeDashboard(MASONRY, title="Wall")
    choices = run(cs.async_dashboard_choices(hass_with({"lovelace": hidden, "wall": wall})))
    assert choices == [("wall", "Wall")]
    assert run(cs.async_dashboard_choices(hass_with({"lovelace": hidden}))) == [("lovelace", "Old overview")]


def test_old_default_dashboard_is_offered_as_overview() -> None:
    choices = run(cs.async_dashboard_choices(hass_with({None: FakeDashboard(MASONRY)})))
    assert choices == [("lovelace", "Overview")]


def test_no_lovelace_means_no_choices() -> None:
    assert run(cs.async_dashboard_choices(SimpleNamespace(data={}))) == []


# ------------------------------------------------------------------ writing
def test_add_card_writes_once_and_never_twice() -> None:
    dash = FakeDashboard(SECTIONS, title="Home")
    hass = hass_with({"lovelace": dash})
    card = {"type": CARD_TYPE, "device": DEVICE}
    assert run(cs.async_add_card(hass, "lovelace", card)) == cs.ADDED
    assert run(cs.async_add_card(hass, "lovelace", card)) == cs.ALREADY_THERE
    assert len(dash.saved) == 1


def test_card_nested_in_a_stack_counts_as_there() -> None:
    config = {"views": [{"cards": [{"type": "vertical-stack", "cards": [{"type": CARD_TYPE, "device": DEVICE}]}]}]}
    assert cs.has_card(config, CARD_TYPE, DEVICE)
    assert not cs.has_card(config, CARD_TYPE, "device0002")


@pytest.mark.parametrize("key", ["gone", "strategy-one", "yaml-one"])
def test_add_card_refuses_dashboards_that_do_not_qualify(key: str) -> None:
    dashboards = {"strategy-one": FakeDashboard(STRATEGY), "yaml-one": FakeDashboard(SECTIONS, mode="yaml")}
    assert run(cs.async_add_card(hass_with(dashboards), key, {"type": CARD_TYPE, "device": DEVICE})) == cs.FAILED
    assert all(not d.saved for d in dashboards.values())


def test_save_failure_is_reported_not_raised() -> None:
    dash = FakeDashboard(MASONRY, fail_save=True)
    assert run(cs.async_add_card(hass_with({"lovelace": dash}), "lovelace", {"type": CARD_TYPE, "device": DEVICE})) == cs.FAILED


# ------------------------------------------------------------------ finishing
def _result(description: str = "ready") -> dict:
    return {"description": description, "description_placeholders": {"name": "Test"}, "result": SimpleNamespace(entry_id="e1")}


def test_finish_says_where_the_card_went(monkeypatch: pytest.MonkeyPatch) -> None:
    dash = FakeDashboard(SECTIONS, title="Home")
    monkeypatch.setattr(cs, "device_id_for_entry", lambda hass, entry_id: DEVICE)
    result = run(cs.async_finish_card(hass_with({"lovelace": dash}), _result(), "lovelace", CARD_TYPE))
    assert result["description"] == "ready_card"
    assert result["description_placeholders"] == {"name": "Test", "dashboard": "Home"}
    assert cs.has_card(dash.saved[-1], CARD_TYPE, DEVICE)


@pytest.mark.parametrize("choice", [None, cs.NOT_NOW])
def test_finish_without_a_choice_changes_nothing(choice: str | None) -> None:
    result = run(cs.async_finish_card(hass_with({}), _result(), choice, CARD_TYPE))
    assert result == _result() | {"result": result["result"]}


def test_finish_without_a_device_tells_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    dash = FakeDashboard(SECTIONS, title="Home")
    monkeypatch.setattr(cs, "device_id_for_entry", lambda hass, entry_id: None)
    result = run(cs.async_finish_card(hass_with({"lovelace": dash}), _result("commissioned"), "lovelace", CARD_TYPE))
    assert result["description"] == "commissioned_card_failed"
    assert not dash.saved


def test_finish_survives_any_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(hass: Any, entry_id: str) -> str:
        raise RuntimeError("registry gone")

    monkeypatch.setattr(cs, "device_id_for_entry", boom)
    result = run(cs.async_finish_card(hass_with({}), _result(), "lovelace", CARD_TYPE))
    assert result["description"] == "ready_card_failed"


# ------------------------------------------------------------------ resources
def test_resource_is_created_once() -> None:
    res = FakeResources([{"id": "other", "type": "module", "url": "/local/someone-else.js"}])
    hass = hass_with(resources=res)
    assert run(cs.async_use_resource(hass, f"{URL_BASE}?v=1.0-aaaa"))
    assert run(cs.async_use_resource(hass, f"{URL_BASE}?v=1.0-aaaa"))
    assert res.calls == [("create", f"{URL_BASE}?v=1.0-aaaa")]
    assert [i["url"] for i in res._stored] == ["/local/someone-else.js", f"{URL_BASE}?v=1.0-aaaa"]


def test_resource_url_is_updated_when_the_file_changes() -> None:
    res = FakeResources([{"id": "mine", "type": "module", "url": f"{URL_BASE}?v=0.9-old"}])
    assert run(cs.async_use_resource(hass_with(resources=res), f"{URL_BASE}?v=1.0-new"))
    assert res.calls == [("update", "mine", f"{URL_BASE}?v=1.0-new")]
    assert len(res._stored) == 1


def test_resource_added_by_hand_is_reused_not_doubled() -> None:
    res = FakeResources([{"id": "hand", "type": "module", "url": URL_BASE}])
    assert run(cs.async_use_resource(hass_with(resources=res), f"{URL_BASE}?v=1.0-new"))
    assert [c[0] for c in res.calls] == ["update"]
    assert len(res._stored) == 1


def test_resource_is_removed_and_others_stay() -> None:
    res = FakeResources(
        [{"id": "other", "type": "module", "url": "/local/someone-else.js"}, {"id": "mine", "type": "module", "url": f"{URL_BASE}?v=1"}]
    )
    run(cs.async_remove_resource(hass_with(resources=res), URL_BASE))
    assert [i["id"] for i in res._stored] == ["other"]


@pytest.mark.parametrize("hass", [hass_with(mode="yaml"), SimpleNamespace(data={})])
def test_yaml_mode_or_no_lovelace_falls_back(hass: Any) -> None:
    assert run(cs.async_use_resource(hass, f"{URL_BASE}?v=1")) is False
    run(cs.async_remove_resource(hass, URL_BASE))  # nothing to do, no error


def test_resource_failure_raises_for_the_caller_to_fall_back() -> None:
    class Broken(FakeResources):
        async def async_create_item(self, data: dict) -> dict:
            raise RuntimeError("store locked")

    with pytest.raises(RuntimeError):
        run(cs.async_use_resource(hass_with(resources=Broken()), f"{URL_BASE}?v=1"))


# ------------------------------------------------------------ dead cards
DEAD = "device0dead"
LIVE_OTHER = "device0002"


def _with_cards(*cards: dict) -> dict:
    return {"views": [{"type": "sections", "sections": [{"type": "grid", "cards": list(cards)}]}]}


def _live(*ids: str):
    return lambda device_id: device_id in ids


def test_dead_card_is_pointed_at_the_new_device_in_place() -> None:
    old = {"type": CARD_TYPE, "device": DEAD, "name": "Drill", "layout": "compact"}
    config = _with_cards({"type": "entities"}, old, {"type": "markdown"})
    new = cs.with_dead_card_repointed(config, CARD_TYPE, DEVICE, _live(DEVICE))
    cards = new["views"][0]["sections"][0]["cards"]
    assert cards[1] == {"type": CARD_TYPE, "device": DEVICE, "name": "Drill", "layout": "compact"}
    assert len(cards) == 3 and len(new["views"][0]["sections"]) == 1
    assert config["views"][0]["sections"][0]["cards"][1]["device"] == DEAD, "the original is not changed"


def test_a_card_for_a_device_that_still_exists_is_left_alone() -> None:
    config = _with_cards({"type": CARD_TYPE, "device": LIVE_OTHER})
    assert cs.with_dead_card_repointed(config, CARD_TYPE, DEVICE, _live(DEVICE, LIVE_OTHER)) is None


def test_only_the_first_dead_card_moves_and_other_types_never() -> None:
    config = _with_cards(
        {"type": "custom:other-card", "device": DEAD},
        {"type": CARD_TYPE, "device": DEAD},
        {"type": CARD_TYPE, "device": "device0dea2"},
        {"type": CARD_TYPE},
    )
    new = cs.with_dead_card_repointed(config, CARD_TYPE, DEVICE, _live(DEVICE))
    cards = new["views"][0]["sections"][0]["cards"]
    assert [c.get("device") for c in cards] == [DEAD, DEVICE, "device0dea2", None]


def test_nothing_moves_when_the_new_device_already_has_a_card() -> None:
    config = _with_cards({"type": CARD_TYPE, "device": DEAD}, {"type": CARD_TYPE, "device": DEVICE})
    assert cs.with_dead_card_repointed(config, CARD_TYPE, DEVICE, _live(DEVICE)) is None


def test_add_card_repoints_a_dead_card_instead_of_adding(monkeypatch: pytest.MonkeyPatch) -> None:
    dash = FakeDashboard(_with_cards({"type": CARD_TYPE, "device": DEAD, "name": "Drill"}), title="Home")
    monkeypatch.setattr(cs, "live_device_check", lambda hass: _live(DEVICE))
    hass = hass_with({"lovelace": dash})
    card = {"type": CARD_TYPE, "device": DEVICE}
    assert run(cs.async_add_card(hass, "lovelace", card)) == cs.REPOINTED
    assert dash.saved[-1] == _with_cards({"type": CARD_TYPE, "device": DEVICE, "name": "Drill"})
    assert run(cs.async_add_card(hass, "lovelace", card)) == cs.ALREADY_THERE
    assert len(dash.saved) == 1


def test_add_card_appends_when_the_other_card_is_live(monkeypatch: pytest.MonkeyPatch) -> None:
    dash = FakeDashboard(_with_cards({"type": CARD_TYPE, "device": LIVE_OTHER}))
    monkeypatch.setattr(cs, "live_device_check", lambda hass: _live(DEVICE, LIVE_OTHER))
    assert run(cs.async_add_card(hass_with({"lovelace": dash}), "lovelace", {"type": CARD_TYPE, "device": DEVICE})) == cs.ADDED
    sections = dash.saved[-1]["views"][0]["sections"]
    assert sections[0]["cards"] == [{"type": CARD_TYPE, "device": LIVE_OTHER}]
    assert sections[-1]["cards"] == [{"type": CARD_TYPE, "device": DEVICE}]


def test_a_failing_registry_check_falls_back_to_appending(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(hass: Any) -> Any:
        raise RuntimeError("registry gone")

    dash = FakeDashboard(_with_cards({"type": CARD_TYPE, "device": DEAD}))
    monkeypatch.setattr(cs, "live_device_check", boom)
    assert run(cs.async_add_card(hass_with({"lovelace": dash}), "lovelace", {"type": CARD_TYPE, "device": DEVICE})) == cs.ADDED
    assert len(dash.saved[-1]["views"][0]["sections"]) == 2


def test_registry_is_not_read_without_another_card(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(hass: Any) -> Any:
        raise AssertionError("no lookup needed")

    monkeypatch.setattr(cs, "live_device_check", never)
    dash = FakeDashboard(SECTIONS)
    assert run(cs.async_add_card(hass_with({"lovelace": dash}), "lovelace", {"type": CARD_TYPE, "device": DEVICE})) == cs.ADDED


def test_finish_after_a_repoint_uses_the_card_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    dash = FakeDashboard(_with_cards({"type": CARD_TYPE, "device": DEAD}), title="Home")
    monkeypatch.setattr(cs, "device_id_for_entry", lambda hass, entry_id: DEVICE)
    monkeypatch.setattr(cs, "live_device_check", lambda hass: _live(DEVICE))
    result = run(cs.async_finish_card(hass_with({"lovelace": dash}), _result(), "lovelace", CARD_TYPE))
    assert result["description"] == "ready_card"
    assert dash.saved[-1] == _with_cards({"type": CARD_TYPE, "device": DEVICE})
