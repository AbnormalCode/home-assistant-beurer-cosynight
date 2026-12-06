"""Switch entities for Beurer CosyNight timetables."""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import beurer_cosynight
from .beurer_cosynight import WEEKDAYS, Timetable
from .const import DOMAIN, TIMETABLE_UNIQUE_ID_PREFIX
from .coordinator import BeurerCosyNightAccountCoordinator
from .helpers import device_info_for

_LOGGER = logging.getLogger(__name__)


def describe_timetable(timetable: Timetable) -> str:
    """Return a short label such as ``Mon-Fri 23:00-07:00``."""
    days = timetable.weekdays
    if days == list(range(1, 8)):
        day_text = "Every day"
    elif days and days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        day_text = f"{WEEKDAYS[days[0] - 1].title()}-{WEEKDAYS[days[-1] - 1].title()}"
    else:
        day_text = ", ".join(WEEKDAYS[d - 1].title() for d in days if 1 <= d <= 7)
    slots = timetable.body + timetable.feet
    if slots:
        start = min(s.start for s in slots)
        end = max(s.end for s in slots)
        return f"{day_text} {start}-{end}".strip()
    return day_text or "Schedule"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up timetable switches and keep them in sync with the account."""
    data = hass.data[DOMAIN][entry.entry_id]
    account: BeurerCosyNightAccountCoordinator = data["account_coordinator"]
    hub: beurer_cosynight.BeurerCosyNight = data["hub"]
    known: dict[str, TimetableSwitch] = {}

    @callback
    def _sync() -> None:
        if account.data is None:
            return
        current = {t.id: t for t in account.data.timetables if t.id}

        new_entities: list[TimetableSwitch] = []
        for timetable_id, timetable in current.items():
            if timetable_id in known:
                continue
            device = account.data.devices.get(timetable.device_id)
            if device is None:
                continue
            switch = TimetableSwitch(account, hub, device, timetable_id)
            known[timetable_id] = switch
            new_entities.append(switch)
        if new_entities:
            async_add_entities(new_entities)

        # Drop switches for timetables deleted elsewhere (e.g. in the app).
        registry = er.async_get(hass)
        for timetable_id in [t for t in known if t not in current]:
            known.pop(timetable_id)
            entity_id = registry.async_get_entity_id(
                "switch", DOMAIN, f"{TIMETABLE_UNIQUE_ID_PREFIX}{timetable_id}"
            )
            if entity_id:
                registry.async_remove(entity_id)

    _sync()
    entry.async_on_unload(account.async_add_listener(_sync))


class TimetableSwitch(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], SwitchEntity
):
    """Enable or disable one of the device's heating timetables."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:calendar-clock"

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        hub: beurer_cosynight.BeurerCosyNight,
        device: beurer_cosynight.Device,
        timetable_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._hub = hub
        self._timetable_id = timetable_id
        self._attr_unique_id = f"{TIMETABLE_UNIQUE_ID_PREFIX}{timetable_id}"
        self._attr_device_info = device_info_for(device)

    def _timetable(self) -> Timetable | None:
        if self.coordinator.data is None:
            return None
        for timetable in self.coordinator.data.timetables:
            if timetable.id == self._timetable_id:
                return timetable
        return None

    @property
    def name(self) -> str:
        timetable = self._timetable()
        label = describe_timetable(timetable) if timetable else "Schedule"
        return f"Schedule {label}"

    @property
    def available(self) -> bool:
        return super().available and self._timetable() is not None

    @property
    def is_on(self) -> bool | None:
        timetable = self._timetable()
        return timetable.active if timetable else None

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        timetable = self._timetable()
        if timetable is None:
            return None
        return {
            "timetable_id": timetable.id,
            "weekdays": [WEEKDAYS[d - 1] for d in timetable.weekdays if 1 <= d <= 7],
            "body": [
                {"start": s.start, "end": s.end, "level": s.level}
                for s in timetable.body
            ],
            "feet": [
                {"start": s.start, "end": s.end, "level": s.level}
                for s in timetable.feet
            ],
        }

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_call(
            self._hub.set_timetable_active, self._timetable_id, True
        )

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_call(
            self._hub.set_timetable_active, self._timetable_id, False
        )
