"""Config flow for Amazfit Helio Strap BLE."""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback

from .const import (
    CONF_AUTH_KEY,
    CONF_CONTINUOUS_HR,
    CONF_POLL_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)
from .protocol import (
    HELIO_DEFAULT_NAME,
    HELIO_MFG_PREFIX,
    HUAMI_COMPANY_ID,
    UUID_SVC_HUAMI_FEE0,
    parse_auth_key_hex,
)

_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


def _is_helio_discovery(info: BluetoothServiceInfoBleak) -> bool:
    nm = (info.name or "").strip()
    if nm:
        return nm == HELIO_DEFAULT_NAME
    mfg = info.manufacturer_data.get(HUAMI_COMPANY_ID, b"")
    uuids = {u.lower() for u in info.service_uuids}
    return mfg.startswith(HELIO_MFG_PREFIX) and UUID_SVC_HUAMI_FEE0 in uuids


def _validate_auth_key(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    return parse_auth_key_hex(cleaned).hex()


class AmazfitHelioBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle Bluetooth discovery, manual setup, and reauth for Amazfit Helio Strap."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._reauth_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AmazfitHelioBleOptionsFlow(config_entry)

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        if not _is_helio_discovery(discovery_info):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {
            "name": discovery_info.name or DEFAULT_NAME
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery_info is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                norm_key = _validate_auth_key(user_input.get(CONF_AUTH_KEY, ""))
            except ValueError:
                errors[CONF_AUTH_KEY] = "invalid_auth_key"
            else:
                addr = self._discovery_info.address.upper()
                return self.async_create_entry(
                    title=self._discovery_info.name or DEFAULT_NAME,
                    data={
                        CONF_ADDRESS: addr,
                        CONF_AUTH_KEY: norm_key,
                        CONF_CONTINUOUS_HR: bool(user_input.get(CONF_CONTINUOUS_HR, False)),
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(CONF_AUTH_KEY, default=""): str,
                vol.Optional(CONF_CONTINUOUS_HR, default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=schema,
            description_placeholders={"name": self._discovery_info.name or DEFAULT_NAME},
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        configured = self._async_current_ids()
        discovered: dict[str, str] = {}
        for info in async_discovered_service_info(self.hass, connectable=True):
            addr = info.address.upper()
            if addr not in configured and _is_helio_discovery(info):
                discovered[addr] = f"{info.name or DEFAULT_NAME} ({addr})"

        if user_input is not None:
            addr = user_input[CONF_ADDRESS].strip().upper()
            if not _MAC_RE.match(addr):
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                try:
                    norm_key = _validate_auth_key(user_input.get(CONF_AUTH_KEY, ""))
                except ValueError:
                    errors[CONF_AUTH_KEY] = "invalid_auth_key"
                else:
                    await self.async_set_unique_id(addr, raise_on_progress=False)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=DEFAULT_NAME,
                        data={
                            CONF_ADDRESS: addr,
                            CONF_AUTH_KEY: norm_key,
                            CONF_CONTINUOUS_HR: bool(user_input.get(CONF_CONTINUOUS_HR, False)),
                        },
                    )

        addr_field = vol.In(discovered) if discovered else str
        schema = vol.Schema(
            {
                vol.Required(CONF_ADDRESS): addr_field,
                vol.Optional(CONF_AUTH_KEY, default=""): str,
                vol.Optional(CONF_CONTINUOUS_HR, default=False): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._reauth_entry is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                norm_key = _validate_auth_key(user_input.get(CONF_AUTH_KEY, ""))
            except ValueError:
                errors[CONF_AUTH_KEY] = "invalid_auth_key"
            else:
                new_data = {**self._reauth_entry.data, CONF_AUTH_KEY: norm_key}
                new_opts = {**self._reauth_entry.options}
                if CONF_AUTH_KEY in new_opts:
                    new_opts[CONF_AUTH_KEY] = norm_key
                return self.async_update_reload_and_abort(
                    self._reauth_entry,
                    data=new_data,
                    options=new_opts,
                )

        schema = vol.Schema({vol.Optional(CONF_AUTH_KEY, default=""): str})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            description_placeholders={"name": self._reauth_entry.title},
            errors=errors,
        )


class AmazfitHelioBleOptionsFlow(OptionsFlow):
    """Options flow for Amazfit Helio Strap BLE."""

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                norm_key = _validate_auth_key(user_input.get(CONF_AUTH_KEY, ""))
            except ValueError:
                errors[CONF_AUTH_KEY] = "invalid_auth_key"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_AUTH_KEY: norm_key,
                        CONF_CONTINUOUS_HR: bool(user_input.get(CONF_CONTINUOUS_HR, False)),
                        CONF_POLL_INTERVAL: int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)),
                    },
                )

        cur_key = self._entry.options.get(CONF_AUTH_KEY, self._entry.data.get(CONF_AUTH_KEY, ""))
        cur_hr = self._entry.options.get(CONF_CONTINUOUS_HR, self._entry.data.get(CONF_CONTINUOUS_HR, False))
        cur_poll = self._entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_AUTH_KEY, description={"suggested_value": cur_key}
                ): str,
                vol.Optional(CONF_CONTINUOUS_HR, default=cur_hr): bool,
                vol.Optional(
                    CONF_POLL_INTERVAL, default=cur_poll
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
