"""Serve the Helio Strap dashboard card from the integration folder.

The card is one plain JavaScript file in ``frontend/``. It is served as a
static file and added to every frontend page through Home Assistant's extra
module hook, so it works in storage and YAML dashboards with no resource
entry. The URL carries the version and a short file hash, so browsers drop
an old copy after an update and a restart.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILENAME = "amazfit-helio-card.js"
CARD_PATH = Path(__file__).parent / "frontend" / CARD_FILENAME
CARD_URL = f"/{DOMAIN}/frontend/{CARD_FILENAME}"
DATA_CARD_REGISTERED = f"{DOMAIN}_card_registered"


def _file_hash(path: Path) -> str:
    """Return the first 8 hex characters of the file's sha256."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def card_url(version: str | None, file_hash: str) -> str:
    """Return the cache-busting URL the frontend loads."""
    return f"{CARD_URL}?v={version or '0'}-{file_hash}"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and load it on every frontend page, once per run."""
    if hass.data.get(DATA_CARD_REGISTERED):
        return
    hass.data[DATA_CARD_REGISTERED] = True
    try:
        file_hash = await hass.async_add_executor_job(_file_hash, CARD_PATH)
    except OSError:
        _LOGGER.warning("The Helio Strap card file is missing, so the card is not offered")
        return
    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(CARD_PATH), True)]
        )
    except RuntimeError:
        # Already registered by an earlier load in this run.
        pass
    integration = await async_get_integration(hass, DOMAIN)
    add_extra_js_url(hass, card_url(str(integration.version), file_hash))
