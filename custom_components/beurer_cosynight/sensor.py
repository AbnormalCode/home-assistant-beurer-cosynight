"""Sensor entities for Beurer CosyNight integration."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import beurer_cosynight
from .const import DOMAIN
from .coordinator import (
    BeurerCosyNightAccountCoordinator,
    BeurerCosyNightCoordinator,
    BeurerCosyNightMetricsCoordinator,
)
from .helpers import device_info_for


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Beurer CosyNight sensor entities from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    devices: list[beurer_cosynight.Device] = data["devices"]
    coordinators: dict[str, BeurerCosyNightCoordinator] = data["coordinators"]

    account: BeurerCosyNightAccountCoordinator = data["account_coordinator"]
    metrics: dict[str, BeurerCosyNightMetricsCoordinator] = data["metrics_coordinators"]

    entities: list[SensorEntity] = []
    for device in devices:
        entities.append(DeviceTimerSensor(coordinators[device.id], device))
        entities.append(FirmwareVersionSensor(account, device))
        entities.append(LatestDayEnergySensor(metrics[device.id], device))
        entities.append(LatestDayCostSensor(metrics[device.id], device, hass))
        entities.append(MonthEnergySensor(metrics[device.id], device))
        entities.append(MonthCostSensor(metrics[device.id], device, hass))
    async_add_entities(entities)


class DeviceTimerSensor(CoordinatorEntity[BeurerCosyNightCoordinator], SensorEntity):
    """Sensor showing remaining session time on the device."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_icon = "mdi:timer-sand"

    def __init__(
        self,
        coordinator: BeurerCosyNightCoordinator,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._attr_name = "Remaining Time"
        self._attr_unique_id = f"beurer_cosynight_{device.id}_remaining_time"
        self._attr_device_info = device_info_for(device)

    @property
    def native_value(self) -> int | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.timer


class FirmwareVersionSensor(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], SensorEntity
):
    """Sensor showing the firmware version installed on the device."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device.id
        self._attr_name = "Firmware"
        self._attr_unique_id = f"beurer_cosynight_{device.id}_firmware"
        self._attr_device_info = device_info_for(device)

    def _device(self) -> beurer_cosynight.Device | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.devices.get(self._device_id)

    @property
    def native_value(self) -> str | None:
        device = self._device()
        return device.deviceFirmware if device else None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        device = self._device()
        if device is None or device.availableFirmware is None:
            return None
        return {"available_firmware": device.availableFirmware}


def _month_days(
    data: beurer_cosynight.DeviceMetrics | None,
) -> list[beurer_cosynight.DayMetric]:
    """Return the entries that fall in the same month as the latest entry."""
    if data is None or not data.days:
        return []
    latest = data.days[-1].date
    return [
        d
        for d in data.days
        if (d.date.year, d.date.month) == (latest.year, latest.month)
    ]


class _MetricsSensor(
    CoordinatorEntity[BeurerCosyNightMetricsCoordinator], SensorEntity
):
    """Base class for statistics sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BeurerCosyNightMetricsCoordinator,
        device: beurer_cosynight.Device,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = f"beurer_cosynight_{device.id}_{key}"
        self._attr_device_info = device_info_for(device)


class _EnergySensor(_MetricsSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3  # Source data is whole watt-hours


class _CostSensor(_MetricsSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 4  # A day's heating costs a few pence

    def __init__(self, coordinator, device, key, name, hass) -> None:
        super().__init__(coordinator, device, key, name)
        self._attr_native_unit_of_measurement = hass.config.currency


class LatestDayEnergySensor(_EnergySensor):
    """Energy used on the most recent day with statistics."""

    def __init__(self, coordinator, device) -> None:
        super().__init__(
            coordinator, device, "energy_latest_day", "Energy (latest day)"
        )

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        return data.days[-1].kwh if data and data.days else None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        data = self.coordinator.data
        if not data or not data.days:
            return None
        return {"date": data.days[-1].date.date().isoformat()}


class LatestDayCostSensor(_CostSensor):
    """Cost of the most recent day with statistics."""

    def __init__(self, coordinator, device, hass) -> None:
        super().__init__(
            coordinator, device, "cost_latest_day", "Cost (latest day)", hass
        )

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        return data.days[-1].cost if data and data.days else None


class MonthEnergySensor(_EnergySensor):
    """Energy used in the most recent month with statistics."""

    def __init__(self, coordinator, device) -> None:
        super().__init__(coordinator, device, "energy_month", "Energy (this month)")

    @property
    def native_value(self) -> float | None:
        days = _month_days(self.coordinator.data)
        return round(sum(d.kwh for d in days), 4) if days else None


class MonthCostSensor(_CostSensor):
    """Cost in the most recent month with statistics."""

    def __init__(self, coordinator, device, hass) -> None:
        super().__init__(coordinator, device, "cost_month", "Cost (this month)", hass)

    @property
    def native_value(self) -> float | None:
        days = _month_days(self.coordinator.data)
        return round(sum(d.cost for d in days), 4) if days else None
