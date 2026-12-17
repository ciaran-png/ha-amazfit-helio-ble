"""Base entity for the Amazfit Helio Strap BLE integration."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import HelioBleCoordinator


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
