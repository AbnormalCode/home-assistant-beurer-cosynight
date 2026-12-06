"""Button entities for Beurer CosyNight integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import beurer_cosynight
from .const import DOMAIN
from .coordinator import (
    BeurerCosyNightAccountCoordinator,
    BeurerCosyNightCoordinator,
)
from .helpers import device_info_for


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Beurer CosyNight button entities from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    devices: list[beurer_cosynight.Device] = data["devices"]
    coordinators: dict[str, BeurerCosyNightCoordinator] = data["coordinators"]

    account: BeurerCosyNightAccountCoordinator = data["account_coordinator"]

    entities: list[ButtonEntity] = []
    for device in devices:
        entities.append(StopButton(coordinators[device.id], device))
        entities.append(SetActiveButton(account, data["hub"], device))
    async_add_entities(entities)


class StopButton(CoordinatorEntity[BeurerCosyNightCoordinator], ButtonEntity):
    """Button to stop an active heating session."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:stop-circle-outline"

    def __init__(
        self,
        coordinator: BeurerCosyNightCoordinator,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._device = device
        self._attr_name = "Stop"
        self._attr_unique_id = f"beurer_cosynight_{device.id}_stop"
        self._attr_device_info = device_info_for(device)

    async def async_press(self) -> None:
        """Stop the heating session by setting both zones to 0."""
        qs = beurer_cosynight.Quickstart(
            bodySetting=0,
            feetSetting=0,
            id=self._device.id,
            timespan=0,
        )
        await self.coordinator.execute_quickstart(qs)


class SetActiveButton(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], ButtonEntity
):
    """Button to make this device the account's active device (as in the app)."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:check-circle-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        hub: beurer_cosynight.BeurerCosyNight,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._hub = hub
        self._device = device
        self._attr_name = "Set as active device"
        self._attr_unique_id = f"beurer_cosynight_{device.id}_set_active"
        self._attr_device_info = device_info_for(device)

    async def async_press(self) -> None:
        await self.coordinator.async_call(self._hub.set_active_device, self._device.id)
