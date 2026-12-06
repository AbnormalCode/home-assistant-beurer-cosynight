"""Binary sensor entities for Beurer CosyNight integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import beurer_cosynight
from .const import DOMAIN
from .coordinator import BeurerCosyNightAccountCoordinator
from .helpers import device_info_for


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Beurer CosyNight binary sensors from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    devices: list[beurer_cosynight.Device] = data["devices"]
    account: BeurerCosyNightAccountCoordinator = data["account_coordinator"]

    entities: list[BinarySensorEntity] = []
    for device in devices:
        entities.append(FirmwareUpdateSensor(account, device))
        entities.append(ActiveDeviceSensor(account, device))
    async_add_entities(entities)


class _AccountBinarySensor(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], BinarySensorEntity
):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        device: beurer_cosynight.Device,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device.id
        self._attr_name = name
        self._attr_unique_id = f"beurer_cosynight_{device.id}_{key}"
        self._attr_device_info = device_info_for(device)

    def _device(self) -> beurer_cosynight.Device | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.devices.get(self._device_id)


class FirmwareUpdateSensor(_AccountBinarySensor):
    """On when the cloud reports a newer firmware for the device.

    Firmware itself can only be installed from the official app (Bluetooth).
    """

    _attr_device_class = BinarySensorDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device) -> None:
        super().__init__(coordinator, device, "firmware_update", "Firmware update")

    @property
    def is_on(self) -> bool | None:
        device = self._device()
        return device.requiresUpdate if device else None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        device = self._device()
        if device is None:
            return None
        attrs = {
            key: value
            for key, value in (
                ("installed_firmware", device.deviceFirmware),
                ("available_firmware", device.availableFirmware),
            )
            if value is not None
        }
        return attrs or None


class ActiveDeviceSensor(_AccountBinarySensor):
    """On when this device is the account's active device in the app."""

    _attr_icon = "mdi:check-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device) -> None:
        super().__init__(coordinator, device, "active_device", "Active device")

    @property
    def is_on(self) -> bool | None:
        device = self._device()
        return device.active if device else None
