"""Shared helpers for Beurer CosyNight integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo

from . import beurer_cosynight
from .const import DOMAIN


def token_path_for(hass: HomeAssistant, entry_id: str) -> str:
    """Return the path of a config entry's stored login state."""
    return hass.config.path(f".storage/beurer_cosynight_{entry_id}")


def device_info_for(device: beurer_cosynight.Device) -> DeviceInfo:
    """Return consistent DeviceInfo for a CosyNight device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device.id)},
        name=device.name,
        manufacturer="Beurer",
        model="CosyNight",
        sw_version=device.deviceFirmware,
    )
