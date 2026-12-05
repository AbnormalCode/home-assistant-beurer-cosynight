"""Calendar entity showing the heating schedules of a Beurer CosyNight device."""

from __future__ import annotations

import datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import beurer_cosynight
from .beurer_cosynight import Timetable
from .const import DOMAIN
from .coordinator import BeurerCosyNightAccountCoordinator
from .helpers import device_info_for

# How far ahead ``event`` (the "current or next" event) looks.
LOOKAHEAD = datetime.timedelta(days=8)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one schedule calendar per device."""
    data = hass.data[DOMAIN][entry.entry_id]
    devices: list[beurer_cosynight.Device] = data["devices"]
    account: BeurerCosyNightAccountCoordinator = data["account_coordinator"]
    async_add_entities(ScheduleCalendar(account, device) for device in devices)


def _parse_time(value: str) -> datetime.time | None:
    try:
        hours, minutes = value.split(":")[:2]
        return datetime.time(int(hours), int(minutes))
    except (ValueError, AttributeError):
        return None


def _periods(timetable: Timetable) -> list[tuple[str, str, int | None, int | None]]:
    """Merge body and feet periods that share the same times.

    Returns ``(start, end, body_level, feet_level)`` tuples; a zone without a
    period at those times has ``None`` as its level.
    """
    merged: dict[tuple[str, str], list[int | None]] = {}
    for index, settings in enumerate((timetable.body, timetable.feet)):
        for setting in settings:
            merged.setdefault((setting.start, setting.end), [None, None])[index] = (
                setting.level
            )
    return [(s, e, levels[0], levels[1]) for (s, e), levels in sorted(merged.items())]


def _summary(body: int | None, feet: int | None) -> str:
    parts = []
    if body is not None:
        parts.append(f"Body {body}")
    if feet is not None:
        parts.append(f"Feet {feet}")
    return "Heating: " + ", ".join(parts)


def events_between(
    timetables: list[Timetable],
    device_id: str,
    start: datetime.datetime,
    end: datetime.datetime,
    tz: datetime.tzinfo,
) -> list[CalendarEvent]:
    """Expand the active weekly timetables of a device into dated events.

    A period belongs to the weekday it starts on; one that ends at or before
    its start time runs past midnight into the next day.
    """
    events: list[CalendarEvent] = []
    # Start a day early so a period running past midnight is still included.
    day = start.astimezone(tz).date() - datetime.timedelta(days=1)
    last_day = end.astimezone(tz).date()
    while day <= last_day:
        for timetable in timetables:
            if (
                timetable.device_id != device_id
                or not timetable.active
                or day.isoweekday() not in timetable.weekdays
            ):
                continue
            for p_start, p_end, body, feet in _periods(timetable):
                begin = _parse_time(p_start)
                finish = _parse_time(p_end)
                if begin is None or finish is None:
                    continue
                event_start = datetime.datetime.combine(day, begin, tzinfo=tz)
                event_end = datetime.datetime.combine(day, finish, tzinfo=tz)
                if event_end <= event_start:
                    event_end += datetime.timedelta(days=1)
                if event_end <= start or event_start >= end:
                    continue
                events.append(
                    CalendarEvent(
                        start=event_start,
                        end=event_end,
                        summary=_summary(body, feet),
                        uid=f"{timetable.id}-{day.isoformat()}-{p_start}",
                    )
                )
        day += datetime.timedelta(days=1)
    events.sort(key=lambda event: (event.start, event.end))
    return events


class ScheduleCalendar(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], CalendarEntity
):
    """The device's enabled heating schedules as calendar events.

    Schedules that are switched off are not shown. The calendar is read-only;
    use the schedule services to change schedules.
    """

    _attr_has_entity_name = True
    _attr_name = "Schedule"
    _attr_icon = "mdi:calendar-clock"

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device.id
        self._attr_unique_id = f"beurer_cosynight_{device.id}_schedule_calendar"
        self._attr_device_info = device_info_for(device)

    def _events(
        self, start: datetime.datetime, end: datetime.datetime
    ) -> list[CalendarEvent]:
        if self.coordinator.data is None:
            return []
        return events_between(
            self.coordinator.data.timetables,
            self._device_id,
            start,
            end,
            dt_util.get_default_time_zone(),
        )

    @property
    def event(self) -> CalendarEvent | None:
        """The heating period in progress, or the next one."""
        now = dt_util.now()
        for event in self._events(now, now + LOOKAHEAD):
            if event.end > now:
                return event
        return None

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime.datetime,
        end_date: datetime.datetime,
    ) -> list[CalendarEvent]:
        return self._events(start_date, end_date)
