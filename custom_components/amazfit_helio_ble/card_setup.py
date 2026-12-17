"""Load the card early, and put it on a dashboard when the user asks.

The same file ships in the Amazfit Helio Strap, DEWALT Tool Connect and
Milwaukee ONE-KEY integrations, word for word.

Loading. In storage resource mode (the default) the card is a Lovelace
resource, because the frontend reads resources when a page first opens a
dashboard, so a page that was open during setup still gets the card. In YAML
resource mode, or if anything goes wrong, the card falls back to
``add_extra_js_url``, which reaches pages loaded afterwards. Only one of the
two is used in a run, so the card never loads twice.

Adding. Only storage dashboards with their own saved views qualify. The card
is appended: a new section at the end of a sections view, or a new card at
the end of a masonry view. Nothing else in the dashboard changes, with one
exception: when the dashboard already holds a card of the same type for a
device that is no longer in the device registry (the device was removed, for
example to add a replacement), that one card is pointed at the new device
instead, in its place and with its other settings kept, so no dead card is
left beside the new one.

The pure helpers at the top take plain dicts so they test without Home
Assistant. Home Assistant is imported inside the functions that need it.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable
from typing import Any

_LOGGER = logging.getLogger(__name__)

LOVELACE = "lovelace"
DEFAULT_DASHBOARD = "lovelace"
NOT_NOW = "not_now"
WRITE_TIMEOUT = 10

ADDED = "added"
REPOINTED = "repointed"
ALREADY_THERE = "already_there"
FAILED = "failed"


# --------------------------------------------------------------- pure helpers
def url_path_of(url: str) -> str:
    """Return a resource URL without its query string."""
    return url.split("?", 1)[0]


def view_kind(view: Any) -> str | None:
    """Return 'sections' or 'masonry' for a view the card can be added to."""
    if not isinstance(view, dict) or "strategy" in view or view.get("subview"):
        return None
    kind = view.get("type")
    if kind == "sections":
        return "sections"
    if kind in (None, "masonry") and isinstance(view.get("cards", []), list):
        return "masonry"
    return None


def target_view(config: Any) -> int | None:
    """Return the index of the first view the card can go in, or None."""
    if not isinstance(config, dict) or "strategy" in config:
        return None
    views = config.get("views")
    if not isinstance(views, list):
        return None
    for index, view in enumerate(views):
        if view_kind(view) is not None:
            return index
    return None


def has_card(node: Any, card_type: str, device_id: str) -> bool:
    """Return True if a card of this type for this device is anywhere in node."""
    if isinstance(node, dict):
        if node.get("type") == card_type and node.get("device") == device_id:
            return True
        return any(has_card(value, card_type, device_id) for value in node.values())
    if isinstance(node, list):
        return any(has_card(value, card_type, device_id) for value in node)
    return False


def _cards_of_type(node: Any, card_type: str) -> list[dict[str, Any]]:
    """Return every card of this type in node, in dashboard order."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == card_type:
            found.append(node)
        for value in node.values():
            found.extend(_cards_of_type(value, card_type))
    elif isinstance(node, list):
        for value in node:
            found.extend(_cards_of_type(value, card_type))
    return found


def other_devices(config: Any, card_type: str, device_id: str) -> list[str]:
    """Return the device ids of cards of this type that point at another device."""
    return [
        card["device"]
        for card in _cards_of_type(config, card_type)
        if isinstance(card.get("device"), str) and card["device"] and card["device"] != device_id
    ]


def with_dead_card_repointed(
    config: dict[str, Any], card_type: str, device_id: str, is_live: Callable[[str], bool]
) -> dict[str, Any] | None:
    """Return a copy of config with the first dead card pointed at device_id, or None.

    A dead card is a card of this type whose device is_live says is gone. Only
    that card's device changes; its place and other settings stay.
    """
    if has_card(config, card_type, device_id):
        return None
    new = copy.deepcopy(config)
    for card in _cards_of_type(new, card_type):
        old = card.get("device")
        if isinstance(old, str) and old and old != device_id and not is_live(old):
            card["device"] = device_id
            return new
    return None


def with_card(config: dict[str, Any], card: dict[str, Any]) -> dict[str, Any] | None:
    """Return a copy of config with the card appended, or None if it has no place."""
    index = target_view(config)
    if index is None:
        return None
    new = copy.deepcopy(config)
    view = new["views"][index]
    if view_kind(view) == "sections":
        sections = view.get("sections")
        if not isinstance(sections, list):
            sections = view["sections"] = []
        sections.append({"type": "grid", "cards": [card]})
    else:
        view.setdefault("cards", []).append(card)
    return new


def pick_default(choices: list[tuple[str, str]]) -> str:
    """Preselect the main dashboard when it is offered, else the first one."""
    keys = [key for key, _title in choices]
    return DEFAULT_DASHBOARD if DEFAULT_DASHBOARD in keys else keys[0]


# --------------------------------------------------------------- resources
def _lovelace_data(hass: Any) -> Any:
    return getattr(hass, "data", {}).get(LOVELACE)


async def async_use_resource(hass: Any, url: str) -> bool:
    """Make the card a storage resource. Return False when that is not possible.

    Creates the entry, or updates the URL of an entry that already points at
    the card file (an older version, or one the user added by hand). Never
    adds a second entry and never touches other entries.
    """
    data = _lovelace_data(hass)
    if data is None or getattr(data, "resource_mode", None) != "storage":
        return False
    resources = data.resources
    if not hasattr(resources, "async_create_item"):
        return False
    # The storage collection loads on first use; reading it before then
    # returns nothing and would add a duplicate.
    await resources.async_get_info()
    base = url_path_of(url)
    mine = [item for item in resources.async_items() if url_path_of(item.get("url", "")) == base]
    if not mine:
        await resources.async_create_item({"res_type": "module", "url": url})
        _LOGGER.debug("Added the card as a dashboard resource: %s", url)
    elif mine[0].get("url") != url:
        await resources.async_update_item(mine[0]["id"], {"res_type": "module", "url": url})
        _LOGGER.debug("Updated the card resource to %s", url)
    return True


async def async_remove_resource(hass: Any, base_url: str) -> None:
    """Remove the card's resource entries, leaving every other entry alone."""
    data = _lovelace_data(hass)
    if data is None or getattr(data, "resource_mode", None) != "storage":
        return
    resources = data.resources
    if not hasattr(resources, "async_delete_item"):
        return
    try:
        await resources.async_get_info()
        for item in list(resources.async_items()):
            if url_path_of(item.get("url", "")) == base_url:
                await resources.async_delete_item(item["id"])
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Could not remove the card from the dashboard resources", exc_info=True)


# --------------------------------------------------------------- dashboards
async def _async_load(dashboard: Any) -> dict[str, Any] | None:
    """Return the saved config of a storage dashboard, or None."""
    if getattr(dashboard, "mode", None) != "storage":
        return None
    try:
        config = await dashboard.async_load(False)
    except Exception:  # noqa: BLE001 - ConfigNotFound means auto-generated
        return None
    return config if isinstance(config, dict) else None


def _key_and_title(url_path: str | None, dashboard: Any) -> tuple[str, str]:
    info = getattr(dashboard, "config", None) or {}
    if url_path is None:
        return DEFAULT_DASHBOARD, info.get("title") or "Overview"
    return url_path, info.get("title") or url_path


def _dashboards(hass: Any) -> dict[str | None, Any]:
    data = _lovelace_data(hass)
    return dict(getattr(data, "dashboards", None) or {})


async def async_dashboard_choices(hass: Any) -> list[tuple[str, str]]:
    """Return (key, title) for each dashboard the card can safely be added to.

    A dashboard hidden from the sidebar is offered only when nothing else
    qualifies, so the card never lands where the user would not look.
    """
    shown: list[tuple[str, str]] = []
    hidden: list[tuple[str, str]] = []
    seen: set[str] = set()
    dashboards = _dashboards(hass)
    for url_path, dashboard in dashboards.items():
        if url_path is None and DEFAULT_DASHBOARD in dashboards:
            continue
        config = await _async_load(dashboard)
        if config is None or target_view(config) is None:
            continue
        key, title = _key_and_title(url_path, dashboard)
        if key in seen:
            continue
        seen.add(key)
        info = getattr(dashboard, "config", None) or {}
        (hidden if info.get("show_in_sidebar") is False else shown).append((key, title))
    return shown or hidden


def _find_dashboard(hass: Any, key: str) -> Any:
    dashboards = _dashboards(hass)
    if key in dashboards:
        return dashboards[key]
    if key == DEFAULT_DASHBOARD:
        return dashboards.get(None)
    return None


def dashboard_title(hass: Any, key: str) -> str:
    """Return the name the sidebar shows for a dashboard key."""
    dashboards = _dashboards(hass)
    if key in dashboards:
        return _key_and_title(key, dashboards[key])[1]
    if key == DEFAULT_DASHBOARD and None in dashboards:
        return _key_and_title(None, dashboards[None])[1]
    return key


async def async_add_card(hass: Any, key: str, card: dict[str, Any]) -> str:
    """Put the card on a dashboard once. Return ADDED, REPOINTED, ALREADY_THERE or FAILED.

    A dead card of the same type is pointed at the new device (REPOINTED)
    rather than adding a second card. If that check fails for any reason, the
    card is appended as usual.
    """
    try:
        async with asyncio.timeout(WRITE_TIMEOUT):
            dashboard = _find_dashboard(hass, key)
            config = await _async_load(dashboard) if dashboard is not None else None
            if config is None:
                return FAILED
            if has_card(config, card["type"], card["device"]):
                return ALREADY_THERE
            repointed = None
            if other_devices(config, card["type"], card["device"]):
                try:
                    repointed = with_dead_card_repointed(
                        config, card["type"], card["device"], live_device_check(hass)
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Could not check the dashboard for an old card", exc_info=True)
            if repointed is not None:
                await dashboard.async_save(repointed)
                return REPOINTED
            new = with_card(config, card)
            if new is None:
                return FAILED
            await dashboard.async_save(new)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Could not add the card to the %s dashboard", key, exc_info=True)
        return FAILED
    return ADDED


def live_device_check(hass: Any) -> Callable[[str], bool]:
    """Return a test for whether a device id is still in the device registry."""
    from homeassistant.helpers import device_registry as dr  # noqa: PLC0415

    registry = dr.async_get(hass)
    return lambda device_id: registry.async_get(device_id) is not None


def device_id_for_entry(hass: Any, entry_id: str) -> str | None:
    """Return the id of the device a config entry made, if there is one."""
    from homeassistant.helpers import device_registry as dr  # noqa: PLC0415

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    return devices[0].id if devices else None


async def async_finish_card(
    hass: Any, result: dict[str, Any], dashboard_key: str | None, card_type: str
) -> dict[str, Any]:
    """After the entry is set up, add the card if the user chose a dashboard.

    The result's description switches to its ``_card`` variant on success, or
    its ``_card_failed`` variant when the card could not be added. Setup has
    already succeeded either way; this never raises.
    """
    if not dashboard_key or dashboard_key == NOT_NOW:
        return result
    base = result.get("description")
    outcome = FAILED
    title = dashboard_key
    try:
        entry = result.get("result")
        device_id = device_id_for_entry(hass, entry.entry_id) if entry is not None else None
        title = dashboard_title(hass, dashboard_key)
        if device_id is not None:
            outcome = await async_add_card(hass, dashboard_key, {"type": card_type, "device": device_id})
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Could not add the card", exc_info=True)
        outcome = FAILED
    if base:
        result["description"] = f"{base}_card" if outcome in (ADDED, REPOINTED, ALREADY_THERE) else f"{base}_card_failed"
    placeholders = dict(result.get("description_placeholders") or {})
    placeholders["dashboard"] = title
    result["description_placeholders"] = placeholders
    return result
