"""Base entity for the Amazfit Helio Strap BLE integration."""
from __future__ import annotations

from collections.abc import Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import HelioBleCoordinator
from .protocol import ZeppSetting


class HelioBleEntity(CoordinatorEntity[HelioBleCoordinator]):
    """Base entity binding all Helio Strap entities to one Home Assistant BLE device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HelioBleCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        # Lets cards find entities by role. Names stay explicit, so nothing is renamed.
        self._attr_translation_key = key

    @property
    def device_info(self) -> DeviceInfo:
        st = self.coordinator.state
        return DeviceInfo(
            connections={(dr.CONNECTION_BLUETOOTH, st.address)},
            identifiers={(DOMAIN, st.address)},
            name=st.name,
            manufacturer=st.manufacturer,
            model=st.model,
            hw_version=st.hw_version,
            sw_version=st.fw_version,
        )


class HelioStrapSettingEntity(HelioBleEntity):
    """One of the strap's own settings: shown as the strap reports it, and changed on the strap."""

    def __init__(self, coordinator: HelioBleCoordinator, key: str, group: int, code: int) -> None:
        super().__init__(coordinator, key)
        self._group = group
        self._code = code

    @staticmethod
    def is_offered(setting: ZeppSetting) -> bool:
        """Whether the strap's answer holds what this entity needs."""
        return True

    @property
    def setting(self) -> ZeppSetting | None:
        return self.coordinator.state.strap_settings.get((self._group, self._code))

    @property
    def available(self) -> bool:
        setting = self.setting
        return super().available and setting is not None and self.is_offered(setting)

    async def _async_change(self, value: bool | int | tuple[int, ...]) -> None:
        await self.coordinator.async_change_setting(self._group, self._code, value, str(self.entity_description.name))


@callback
def async_add_offered_settings(
    coordinator: HelioBleCoordinator,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    entities: Iterable[HelioStrapSettingEntity],
) -> None:
    """Add each of these once the strap has listed its setting, now or at a later sync.

    A strap that does not have a setting gets no entity for it.
    """
    waiting = list(entities)

    @callback
    def _add_offered() -> None:
        offered = [e for e in waiting if (setting := e.setting) is not None and e.is_offered(setting)]
        if offered:
            waiting[:] = [e for e in waiting if e not in offered]
            async_add_entities(offered)

    _add_offered()
    entry.async_on_unload(coordinator.async_add_listener(_add_offered))
