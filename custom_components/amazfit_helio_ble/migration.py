"""Config entry data migrations, kept free of Home Assistant imports so they test on their own."""
from __future__ import annotations

from typing import Any

CONF_AUTH_KEY = "auth_key"


def migrate_key_to_data(data: dict[str, Any], options: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Move the strap key from options to data. Options win, because older versions read them first."""
    new_data = dict(data)
    new_options = dict(options)
    if CONF_AUTH_KEY in new_options:
        new_data[CONF_AUTH_KEY] = str(new_options.pop(CONF_AUTH_KEY) or "")
    new_data.setdefault(CONF_AUTH_KEY, "")
    return new_data, new_options
