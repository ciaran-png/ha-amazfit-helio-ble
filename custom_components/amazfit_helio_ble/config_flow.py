"""Config flow for Amazfit Helio Strap BLE.

Setup is one menu after the strap is found:
  1. Sign in to Zepp once: Home Assistant fetches the strap's key, then forgets the password.
  2. Paste a key you already have.
  3. Heart rate and battery only, no key.
Any key is checked against the strap before it is saved. Reauth and reconfigure use the same screens.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .card_setup import NOT_NOW, async_dashboard_choices, async_finish_card, pick_default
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
from .frontend import CARD_TYPE, async_register_card
from .key_check import async_check_auth_key
from .protocol import (
    HELIO_DEFAULT_NAME,
    HELIO_MFG_PREFIX,
    HUAMI_COMPANY_ID,
    UUID_SVC_HUAMI_FEE0,
    parse_auth_key_hex,
)
from .zepp_account import (
    ZeppAccountError,
    ZeppDevice,
    ZeppInvalidAuth,
    async_fetch_devices,
    devices_with_keys,
    pick_device,
)

_LOGGER = logging.getLogger(__name__)

SEARCH_TIMEOUT_S = 30
CONF_ZEPP_DEVICE = "zepp_device"
SETUP_URL_BLUETOOTH = "https://my.home-assistant.io/redirect/config_flow_start/?domain=bluetooth"
MENU_KEY_CHOICES = ["zepp_sign_in", "paste_key", "heart_rate_only"]
CONF_DASHBOARD = "dashboard"
ZEPP_FAILURES = (
    "invalid_auth",
    "invalid_auth_tries",
    "cannot_reach_zepp",
    "rate_limited",
    "zepp_changed",
    "no_devices",
    "no_key_on_account",
)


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


def _short(address: str) -> str:
    return address.replace(":", "")[-4:].upper()


async def _async_load_card(hass: Any) -> None:
    """Make sure dashboards load the card. Never stops the setup dialog."""
    try:
        await async_register_card(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not load the card", exc_info=True)


class AmazfitHelioBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Bluetooth discovery, manual add, reauth and reconfigure for the Helio Strap."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str = DEFAULT_NAME
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        # The only secret kept across steps is the strap key itself.
        self._key: str | None = None
        self._zepp_devices: list[ZeppDevice] = []
        self._zepp_error: str | None = None
        self._tries_left: int | None = None
        self._task: asyncio.Task[Any] | None = None
        self._check_result: str | None = None
        self._entry_paused: bool = False
        # Dashboards offered for the card, and the one picked (first setup only).
        self._card_choices: list[tuple[str, str]] | None = None
        self._card_dashboard: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AmazfitHelioBleOptionsFlow()

    # ------------------------------------------------------------------ helpers
    def _placeholders(self) -> dict[str, str]:
        return {
            "name": self._name,
            "tries_left": str(self._tries_left) if self._tries_left is not None else "",
            "bluetooth_url": SETUP_URL_BLUETOOTH,
        }

    def _bluetooth_abort(self) -> ConfigFlowResult | None:
        if bluetooth.async_scanner_count(self.hass, connectable=True) > 0:
            return None
        if bluetooth.async_scanner_count(self.hass, connectable=False) > 0:
            return self.async_abort(reason="no_connectable_bluetooth")
        return self.async_abort(
            reason="no_bluetooth", description_placeholders={"bluetooth_url": SETUP_URL_BLUETOOTH}
        )

    def _existing_entry(self) -> ConfigEntry | None:
        if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            return self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return None

    async def _pause_entry(self) -> None:
        """A loaded entry holds the strap's only connection slot, so free it during the check."""
        entry = self._existing_entry()
        if entry is not None and entry.state is ConfigEntryState.LOADED:
            # Marked first and shielded, so closing the dialog mid-unload still puts the entry back.
            self._entry_paused = True
            await asyncio.shield(self.hass.config_entries.async_unload(entry.entry_id))

    async def _resume_entry(self) -> None:
        entry = self._existing_entry()
        if self._entry_paused and entry is not None:
            self._entry_paused = False
            await self.hass.config_entries.async_setup(entry.entry_id)

    @callback
    def async_remove(self) -> None:
        """The dialog was closed: put a paused entry back."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        if self._entry_paused:
            entry = self._existing_entry()
            self._entry_paused = False
            if entry is not None:
                # Reload waits for an unload still running, then sets the entry up with its saved key.
                self.hass.async_create_task(self.hass.config_entries.async_reload(entry.entry_id))

    # ---------------------------------------------------------------- discovery
    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        # A strap found at boot starts here before any entry exists, so load the card now.
        await _async_load_card(self.hass)
        if not _is_helio_discovery(discovery_info):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address.upper()
        self._name = discovery_info.name or DEFAULT_NAME
        self.context["title_placeholders"] = {"name": self._name}
        if (abort := self._bluetooth_abort()) is not None:
            return abort
        return await self.async_step_choose()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is None:
            await _async_load_card(self.hass)
        if (abort := self._bluetooth_abort()) is not None:
            return abort
        if user_input is not None:
            return await self._select_address(user_input[CONF_ADDRESS])

        configured = self._async_current_ids(include_ignore=False)
        nearby = [
            info for info in async_discovered_service_info(self.hass, connectable=True) if _is_helio_discovery(info)
        ]
        self._discovered = {
            info.address.upper(): info for info in nearby if info.address.upper() not in configured
        }
        if len(self._discovered) == 1:
            return await self._select_address(next(iter(self._discovered)))
        if not self._discovered:
            if nearby:
                # Every strap in view is set up already: say so now instead of searching for 30 seconds.
                return self.async_abort(reason="all_nearby_configured")
            return await self.async_step_searching()

        options = [
            SelectOptionDict(value=addr, label=f"{info.name or DEFAULT_NAME}, ends in {_short(addr)}")
            for addr, info in self._discovered.items()
        ]
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def _select_address(self, address: str) -> ConfigFlowResult:
        address = address.upper()
        await self.async_set_unique_id(address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        info = self._discovered.get(address)
        self._address = address
        self._name = (info.name if info else None) or DEFAULT_NAME
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_choose()

    async def async_step_searching(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(self._search())
        if not self._task.done():
            return self.async_show_progress(
                step_id="searching", progress_action="searching", progress_task=self._task
            )
        found: BluetoothServiceInfoBleak | None = None
        try:
            found = self._task.result()
        except Exception:  # noqa: BLE001
            found = None
        self._task = None
        if found is None:
            return self.async_show_progress_done(next_step_id="not_found")
        self._discovered = {found.address.upper(): found}
        self._address = found.address.upper()
        return self.async_show_progress_done(next_step_id="found")

    async def _search(self) -> BluetoothServiceInfoBleak | None:
        configured = self._async_current_ids(include_ignore=False)

        def _match(info: BluetoothServiceInfoBleak) -> bool:
            return info.address.upper() not in configured and _is_helio_discovery(info)

        try:
            return await bluetooth.async_process_advertisements(
                self.hass,
                _match,
                {"connectable": True},
                bluetooth.BluetoothScanningMode.ACTIVE,
                SEARCH_TIMEOUT_S,
            )
        except TimeoutError:
            return None

    async def async_step_not_found(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="no_devices_found")

    async def async_step_found(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._address is not None
        return await self._select_address(self._address)

    # -------------------------------------------------------------- key choice
    async def async_step_choose(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="choose", menu_options=MENU_KEY_CHOICES, description_placeholders=self._placeholders()
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        entry = self._existing_entry()
        assert entry is not None
        self._address = str(entry.data[CONF_ADDRESS]).upper()
        self._name = entry.title or DEFAULT_NAME
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reauth_confirm", menu_options=MENU_KEY_CHOICES, description_placeholders=self._placeholders()
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._existing_entry()
        assert entry is not None
        self._address = str(entry.data[CONF_ADDRESS]).upper()
        self._name = entry.title or DEFAULT_NAME
        return self.async_show_menu(
            step_id="reconfigure", menu_options=MENU_KEY_CHOICES, description_placeholders=self._placeholders()
        )

    # ------------------------------------------------------------- Zepp sign-in
    async def async_step_zepp_sign_in(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            # Email and password go straight into the task and are not kept on the flow.
            self._zepp_error = None
            self._task = self.hass.async_create_task(
                self._fetch_key_from_zepp(user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            )
            return await self.async_step_fetching_key()

        return self.async_show_form(
            step_id="zepp_sign_in",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
                    ),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
                    ),
                }
            ),
            description_placeholders=self._placeholders(),
            last_step=False,
        )

    async def _fetch_key_from_zepp(self, email: str, password: str) -> None:
        """Runs as the progress task. Leaves only a key, a device list or an error code behind."""
        self._tries_left = None
        self._zepp_devices = []
        try:
            devices = await async_fetch_devices(async_get_clientsession(self.hass), email, password)
        except ZeppInvalidAuth as err:
            self._tries_left = err.tries_left
            self._zepp_error = "invalid_auth_tries" if err.tries_left is not None else "invalid_auth"
            return
        except ZeppAccountError as err:
            self._zepp_error = err.code
            return
        except Exception as err:  # noqa: BLE001 - never surface response text
            _LOGGER.debug("Zepp sign-in failed: %s", type(err).__name__)
            self._zepp_error = "cannot_reach_zepp"
            return
        finally:
            del email, password
        assert self._address is not None
        match = pick_device(devices, self._address)
        if match is not None and match.auth_key is not None:
            self._key = match.auth_key.hex()
            return
        candidates = devices_with_keys(devices)
        if not candidates:
            self._zepp_error = "no_key_on_account"
            return
        self._zepp_devices = candidates

    async def async_step_fetching_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._task is not None
        if not self._task.done():
            return self.async_show_progress(
                step_id="fetching_key", progress_action="fetching_key", progress_task=self._task
            )
        self._task = None
        if self._zepp_error:
            code = self._zepp_error if self._zepp_error in ZEPP_FAILURES else "cannot_reach_zepp"
            self._zepp_error = None
            return self.async_show_progress_done(next_step_id=f"zepp_failed_{code}")
        if self._key is None and self._zepp_devices:
            return self.async_show_progress_done(next_step_id="pick_zepp_device")
        return self.async_show_progress_done(next_step_id="checking_key")

    async def _zepp_failed(self, code: str) -> ConfigFlowResult:
        """Every Zepp failure lands on a menu, so the way forward is on the same screen."""
        return self.async_show_menu(
            step_id=f"zepp_failed_{code}",
            menu_options=MENU_KEY_CHOICES,
            description_placeholders=self._placeholders(),
        )

    async def async_step_pick_zepp_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        by_address = {d.address: d for d in self._zepp_devices}
        if user_input is not None:
            chosen = by_address.get(user_input[CONF_ZEPP_DEVICE])
            if chosen is not None and chosen.auth_key is not None:
                self._key = chosen.auth_key.hex()
                self._zepp_devices = []
                return await self.async_step_checking_key()
        options = [
            SelectOptionDict(
                value=d.address,
                label=f"Device ending in {d.short_address}" + ("" if d.active else " (not in use)"),
            )
            for d in self._zepp_devices
        ]
        return self.async_show_form(
            step_id="pick_zepp_device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ZEPP_DEVICE): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
            description_placeholders={**self._placeholders(), "short": _short(self._address or "")},
            last_step=False,
        )

    # ---------------------------------------------------------------- paste key
    async def async_step_paste_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                key = _validate_auth_key(user_input.get(CONF_AUTH_KEY, ""))
            except ValueError:
                key = ""
            if key:
                self._key = key
                return await self.async_step_checking_key()
            errors[CONF_AUTH_KEY] = "invalid_auth_key"
        return self.async_show_form(
            step_id="paste_key",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_AUTH_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
                    )
                }
            ),
            errors=errors,
            description_placeholders=self._placeholders(),
            last_step=False,
        )

    # ---------------------------------------------------------------- key check
    async def async_step_checking_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._address is not None and self._key is not None
        if self._task is None:
            self._check_result = None
            self._task = self.hass.async_create_task(self._run_key_check(self._address, self._key))
        if not self._task.done():
            return self.async_show_progress(
                step_id="checking_key",
                progress_action="checking_key",
                progress_task=self._task,
                description_placeholders=self._placeholders(),
            )
        self._task = None
        if self._check_result == "ok":
            return self.async_show_progress_done(next_step_id="finish")
        if self._check_result == "rejected":
            self._key = None
            return self.async_show_progress_done(next_step_id="key_rejected")
        return self.async_show_progress_done(next_step_id="check_failed")

    async def _run_key_check(self, address: str, key_hex: str) -> None:
        try:
            await self._pause_entry()
            self._check_result = await async_check_auth_key(self.hass, address, bytes.fromhex(key_hex))
        finally:
            # On success the entry stays paused: finishing reloads it with the new key. Resuming it
            # here would start it with the old key, which fails and opens a second reauth.
            if self._check_result != "ok":
                await self._resume_entry()

    async def async_step_key_rejected(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="key_rejected", menu_options=MENU_KEY_CHOICES, description_placeholders=self._placeholders()
        )

    async def async_step_check_failed(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="check_failed",
            menu_options=["checking_key", "save_unchecked"],
            description_placeholders=self._placeholders(),
        )

    async def async_step_save_unchecked(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_finish()

    async def async_step_heart_rate_only(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._key = ""
        return await self.async_step_finish()

    # ------------------------------------------------------------------ finish
    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._address is not None
        key = self._key or ""
        entry = self._existing_entry()
        if entry is not None:
            self._entry_paused = False
            options = {k: v for k, v in entry.options.items() if k != CONF_AUTH_KEY}
            return self.async_update_reload_and_abort(
                entry,
                data={**entry.data, CONF_AUTH_KEY: key},
                options=options,
                reason="reauth_successful" if self.source == SOURCE_REAUTH else "reconfigure_successful",
            )
        if self._card_choices is None:
            try:
                self._card_choices = await async_dashboard_choices(self.hass)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Could not list dashboards for the card", exc_info=True)
                self._card_choices = []
            if self._card_choices:
                return await self.async_step_add_card()
        return self._create_entry()

    async def async_step_add_card(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Last, optional step of a first setup: put the card on a dashboard."""
        assert self._card_choices
        if user_input is not None:
            self._card_dashboard = user_input[CONF_DASHBOARD]
            return self._create_entry()
        options = [SelectOptionDict(value=key, label=title) for key, title in self._card_choices]
        options.append(SelectOptionDict(value=NOT_NOW, label="Not now"))
        return self.async_show_form(
            step_id="add_card",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DASHBOARD, default=pick_default(self._card_choices)): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST, translation_key="add_card"
                        )
                    )
                }
            ),
            last_step=True,
            description_placeholders=self._placeholders(),
        )

    def _create_entry(self) -> ConfigFlowResult:
        assert self._address is not None
        key = self._key or ""
        return self.async_create_entry(
            title=self._name,
            data={CONF_ADDRESS: self._address, CONF_AUTH_KEY: key, CONF_CONTINUOUS_HR: False},
            description="ready" if key else "ready_hr_only",
            description_placeholders=self._placeholders(),
        )

    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """The entry is set up and its device exists: add the card if asked. Never fails setup."""
        try:
            return await async_finish_card(self.hass, result, self._card_dashboard, CARD_TYPE)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not add the card", exc_info=True)
            return result


def _make_zepp_failed_step(code: str):
    async def _step(self: AmazfitHelioBleConfigFlow, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._zepp_failed(code)

    _step.__name__ = f"async_step_zepp_failed_{code}"
    return _step


for _code in ZEPP_FAILURES:
    setattr(AmazfitHelioBleConfigFlow, f"async_step_zepp_failed_{_code}", _make_zepp_failed_step(_code))


class AmazfitHelioBleOptionsFlow(OptionsFlow):
    """Live heart rate and how often to check in. The key is changed with Reconfigure."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_CONTINUOUS_HR: bool(user_input.get(CONF_CONTINUOUS_HR, False)),
                    CONF_POLL_INTERVAL: int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)),
                },
            )
        cur_hr = entry.options.get(CONF_CONTINUOUS_HR, entry.data.get(CONF_CONTINUOUS_HR, False))
        cur_poll = entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        schema = vol.Schema(
            {
                vol.Optional(CONF_CONTINUOUS_HR, default=bool(cur_hr)): bool,
                vol.Optional(CONF_POLL_INTERVAL, default=int(cur_poll)): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_POLL_INTERVAL,
                        max=MAX_POLL_INTERVAL,
                        step=10,
                        unit_of_measurement="seconds",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
