"""The card resource is written only when a strap is added, never before.

A strap shown in Discovered, the Add integration dialog, an abort, or Ignore
must leave Settings > Dashboards > Resources as it was. Only setting up a
real entry adds the one resource, and removing the last real strap removes
it. Every address and id here is invented.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_IGNORE, SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.data_entry_flow import AbortFlow  # noqa: E402

import custom_components.amazfit_helio_ble as integration  # noqa: E402
from custom_components.amazfit_helio_ble import config_flow as cf  # noqa: E402
from custom_components.amazfit_helio_ble import frontend as fe  # noqa: E402
from custom_components.amazfit_helio_ble.protocol import HELIO_DEFAULT_NAME  # noqa: E402

FAKE_ADDRESS = "AA:BB:CC:00:11:22"
OTHER_ADDRESS = "AA:BB:CC:33:44:55"


class FakeResources:
    """A storage resource collection that records every write."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.loaded = False
        self.writes: list[tuple[str, str]] = []

    async def async_get_info(self) -> dict[str, int]:
        self.loaded = True
        return {"resources": len(self.items)}

    def async_items(self) -> list[dict[str, Any]]:
        return list(self.items) if self.loaded else []

    async def async_create_item(self, data: dict[str, Any]) -> dict[str, Any]:
        item = {"id": f"id{len(self.items)}", "type": data["res_type"], "url": data["url"]}
        self.items.append(item)
        self.writes.append(("create", data["url"]))
        return item

    async def async_update_item(self, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        self.writes.append(("update", item_id))
        return {}

    async def async_delete_item(self, item_id: str) -> None:
        self.items = [i for i in self.items if i["id"] != item_id]
        self.writes.append(("delete", item_id))


def _entry(entry_id: str, unique_id: str, source: str = SOURCE_BLUETOOTH) -> SimpleNamespace:
    return SimpleNamespace(
        entry_id=entry_id,
        unique_id=unique_id,
        source=source,
        disabled_by=None,
        state=ConfigEntryState.NOT_LOADED,
        data={"address": unique_id},
        options={},
        async_on_unload=MagicMock(),
        add_update_listener=MagicMock(),
    )


def _hass(entries: list[SimpleNamespace] | None = None) -> tuple[MagicMock, FakeResources]:
    """A hass whose card loading runs for real against a storage resource store."""
    entries = entries if entries is not None else []
    resources = FakeResources()
    hass = MagicMock()
    hass.data = {"lovelace": SimpleNamespace(resource_mode="storage", resources=resources, dashboards={})}

    async def executor(func: Any, *args: Any) -> Any:
        return func(*args)

    def async_entries(
        domain: str | None = None, include_ignore: bool = True, include_disabled: bool = True
    ) -> list[SimpleNamespace]:
        return [e for e in entries if include_ignore or e.source != SOURCE_IGNORE]

    def create_task(coro: Any, *args: Any, **kwargs: Any) -> MagicMock:
        coro.close()
        return MagicMock()

    def entry_for_unique_id(domain: str, unique_id: str) -> SimpleNamespace | None:
        return next((e for e in entries if e.unique_id == unique_id), None)

    hass.async_add_executor_job = executor
    hass.config_entries.async_entry_for_domain_unique_id = entry_for_unique_id
    hass.http.async_register_static_paths = AsyncMock()
    hass.config_entries.async_entries = async_entries
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.async_create_task = create_task
    return hass, resources


@pytest.fixture(autouse=True)
def card_hooks(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Fresh card state per test; the YAML fallback hook is recorded, not run."""
    extra = MagicMock()
    monkeypatch.setattr(fe, "add_extra_js_url", extra)
    monkeypatch.setattr(fe, "async_get_integration", AsyncMock(return_value=SimpleNamespace(version="9.9.9")))
    return extra


def _flow(hass: MagicMock, source: str) -> cf.AmazfitHelioBleConfigFlow:
    flow = cf.AmazfitHelioBleConfigFlow()
    flow.hass = hass
    flow.context = {"source": source}
    flow.handler = "amazfit_helio_ble"
    flow.flow_id = "f1"
    return flow


def _advert(address: str = FAKE_ADDRESS, name: str = HELIO_DEFAULT_NAME) -> SimpleNamespace:
    return SimpleNamespace(address=address, name=name, manufacturer_data={}, service_uuids=[])


def _scanners(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    monkeypatch.setattr(cf.bluetooth, "async_scanner_count", lambda hass, connectable=True: count)


def _untouched(hass: MagicMock, resources: FakeResources, extra: MagicMock) -> None:
    assert resources.writes == [] and resources.items == []
    extra.assert_not_called()
    assert fe.DATA_CARD_REGISTERED not in hass.data


# ---------------------------------------------------------------- discovery
def test_discovered_strap_shown_in_discovered_writes_no_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    _scanners(monkeypatch, 1)
    hass, resources = _hass()
    result = asyncio.run(_flow(hass, SOURCE_BLUETOOTH).async_step_bluetooth(_advert()))
    assert result["type"] == "menu" and result["step_id"] == "choose"
    _untouched(hass, resources, card_hooks)


def test_not_supported_discovery_writes_no_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    _scanners(monkeypatch, 1)
    hass, resources = _hass()
    result = asyncio.run(_flow(hass, SOURCE_BLUETOOTH).async_step_bluetooth(_advert(name="Some other band")))
    assert result["type"] == "abort" and result["reason"] == "not_supported"
    _untouched(hass, resources, card_hooks)


def test_already_configured_discovery_writes_no_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    _scanners(monkeypatch, 1)
    hass, resources = _hass([_entry("e1", FAKE_ADDRESS)])
    with pytest.raises(AbortFlow) as aborted:
        asyncio.run(_flow(hass, SOURCE_BLUETOOTH).async_step_bluetooth(_advert()))
    assert aborted.value.reason == "already_configured"
    _untouched(hass, resources, card_hooks)


def test_discovery_without_bluetooth_writes_no_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    _scanners(monkeypatch, 0)
    hass, resources = _hass()
    result = asyncio.run(_flow(hass, SOURCE_BLUETOOTH).async_step_bluetooth(_advert()))
    assert result["type"] == "abort" and result["reason"] == "no_bluetooth"
    _untouched(hass, resources, card_hooks)


# ---------------------------------------------------------------- Add integration dialog
def test_add_dialog_opening_writes_no_resource(monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock) -> None:
    _scanners(monkeypatch, 1)
    monkeypatch.setattr(cf, "async_discovered_service_info", lambda hass, connectable=True: [_advert(OTHER_ADDRESS)])
    hass, resources = _hass()
    result = asyncio.run(_flow(hass, SOURCE_USER).async_step_user(None))
    assert result["type"] == "menu" and result["step_id"] == "choose"
    _untouched(hass, resources, card_hooks)


def test_add_dialog_without_bluetooth_writes_no_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    _scanners(monkeypatch, 0)
    hass, resources = _hass()
    result = asyncio.run(_flow(hass, SOURCE_USER).async_step_user(None))
    assert result["type"] == "abort" and result["reason"] == "no_bluetooth"
    _untouched(hass, resources, card_hooks)


# ---------------------------------------------------------------- Ignore
def test_ignore_loads_the_integration_but_writes_no_resource(card_hooks: MagicMock) -> None:
    """Ignore creates an ignored entry, and Home Assistant then runs async_setup.

    It never calls async_setup_entry or async_remove_entry for that entry, so
    a resource written here would stay forever. This calls async_setup the way
    Home Assistant does for the ignored entry.
    """
    hass, resources = _hass([_entry("ignored", FAKE_ADDRESS, SOURCE_IGNORE)])
    assert asyncio.run(integration.async_setup(hass, {})) is True
    _untouched(hass, resources, card_hooks)


# ---------------------------------------------------------------- a real strap
def _set_up(monkeypatch: pytest.MonkeyPatch, hass: MagicMock, entry: SimpleNamespace) -> None:
    coordinator = MagicMock()
    coordinator.async_start = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    monkeypatch.setattr(integration, "HelioBleCoordinator", lambda hass, entry: coordinator)
    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True


def test_a_real_strap_adds_the_resource_once(monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock) -> None:
    first, second = _entry("e1", FAKE_ADDRESS), _entry("e2", OTHER_ADDRESS)
    hass, resources = _hass([first, second])
    asyncio.run(integration.async_setup(hass, {}))
    _set_up(monkeypatch, hass, first)
    _set_up(monkeypatch, hass, second)
    assert [w[0] for w in resources.writes] == ["create"]
    assert len(resources.items) == 1 and resources.items[0]["url"].startswith(fe.CARD_URL)
    card_hooks.assert_not_called()


def test_removing_the_last_strap_removes_the_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    first, second = _entry("e1", FAKE_ADDRESS), _entry("e2", OTHER_ADDRESS)
    entries = [first, second]
    hass, resources = _hass(entries)
    _set_up(monkeypatch, hass, first)
    _set_up(monkeypatch, hass, second)

    entries.remove(first)
    asyncio.run(integration.async_remove_entry(hass, first))
    assert len(resources.items) == 1  # another strap still uses it

    entries.remove(second)
    asyncio.run(integration.async_remove_entry(hass, second))
    assert resources.items == []


def test_an_ignored_strap_does_not_keep_the_resource(
    monkeypatch: pytest.MonkeyPatch, card_hooks: MagicMock
) -> None:
    """An ignored discovery is not a strap: removing the last real one still cleans up."""
    real = _entry("e1", FAKE_ADDRESS)
    entries = [real, _entry("ignored", OTHER_ADDRESS, SOURCE_IGNORE)]
    hass, resources = _hass(entries)
    _set_up(monkeypatch, hass, real)
    assert len(resources.items) == 1

    entries.remove(real)
    asyncio.run(integration.async_remove_entry(hass, real))
    assert resources.items == []
