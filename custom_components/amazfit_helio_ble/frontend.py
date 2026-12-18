"""Serve the Helio Strap dashboard card from the integration folder.

The card is one plain JavaScript file in ``frontend/``, served as a static
file. In storage resource mode it is a dashboard resource, which the frontend
reads when a page first opens a dashboard, so a page that was open during
setup still gets it. In YAML resource mode it falls back to the extra module
hook (see card_setup.py). The URL carries the version and a short file hash,
so browsers drop an old copy after an update and a restart.

The resource is added when a strap is set up, and removed with the last
strap. A strap that is only shown in Discovered, ignored, or left unfinished
in the setup dialog adds nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .card_setup import async_remove_resource, async_use_resource
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILENAME = "amazfit-helio-card.js"
CARD_PATH = Path(__file__).parent / "frontend" / CARD_FILENAME
CARD_URL = f"/{DOMAIN}/frontend/{CARD_FILENAME}"
DATA_CARD_REGISTERED = f"{DOMAIN}_card_registered"
DATA_CARD_LOCK = f"{DOMAIN}_card_lock"
DATA_CARD_URL = f"{DOMAIN}_card_url"
CARD_TYPE = "custom:amazfit-helio-card"


def _file_hash(path: Path) -> str:
    """Return the first 8 hex characters of the file's sha256."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def card_url(version: str | None, file_hash: str) -> str:
    """Return the cache-busting URL the frontend loads."""
    return f"{CARD_URL}?v={version or '0'}-{file_hash}"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and make sure dashboards load it.

    Called only from each entry's setup, so nothing is written to the
    dashboard resources until a strap has been added: discovery, the setup
    dialog and Ignore never call it. Safe to repeat. Storage resource mode
    gets one resource entry; YAML resource mode, or any failure, falls back
    to the extra module hook.
    """
    lock: asyncio.Lock = hass.data.setdefault(DATA_CARD_LOCK, asyncio.Lock())
    async with lock:
        how = hass.data.get(DATA_CARD_REGISTERED)
        if how == "extra":
            return
        if how is None:
            try:
                file_hash = await hass.async_add_executor_job(_file_hash, CARD_PATH)
            except OSError:
                _LOGGER.warning("The Helio Strap card file is missing, so the card is not offered")
                hass.data[DATA_CARD_REGISTERED] = "extra"
                return
            try:
                await hass.http.async_register_static_paths(
                    [StaticPathConfig(CARD_URL, str(CARD_PATH), True)]
                )
            except RuntimeError:
                # Already registered by an earlier load in this run.
                pass
            integration = await async_get_integration(hass, DOMAIN)
            hass.data[DATA_CARD_URL] = card_url(str(integration.version), file_hash)
        url: str = hass.data[DATA_CARD_URL]
        try:
            as_resource = await async_use_resource(hass, url)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not add the card as a dashboard resource", exc_info=True)
            as_resource = False
        if as_resource:
            hass.data[DATA_CARD_REGISTERED] = "resource"
            return
        if how == "resource":
            # Already loading as a resource this run; adding the hook too would load it twice.
            return
        add_extra_js_url(hass, url)
        hass.data[DATA_CARD_REGISTERED] = "extra"


async def async_unregister_card(hass: HomeAssistant, removed_entry_id: str) -> None:
    """Remove the card resource when the last strap is removed.

    Ignored discoveries are not straps, so they do not keep the resource.
    """
    others = [
        e
        for e in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if e.entry_id != removed_entry_id
    ]
    if not others and hass.data.get(DATA_CARD_REGISTERED) != "extra":
        await async_remove_resource(hass, CARD_URL)
