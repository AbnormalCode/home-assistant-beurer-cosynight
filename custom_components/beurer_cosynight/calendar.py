"""Calendar entity showing the heating schedules of a Beurer CosyNight device."""

from __future__ import annotations

import dataclasses
import datetime
import re
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import beurer_cosynight
from .beurer_cosynight import Timetable, TimetableSetting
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
    hub: beurer_cosynight.BeurerCosyNight = data["hub"]
    async_add_entities(ScheduleCalendar(account, hub, device) for device in devices)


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


_RRULE_DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
_UID_SEPARATOR = "@"
_LEVEL_HINT = 'Use a title like "Body 6, Feet 4" (levels 0-9).'


def series_uid(timetable_id: str | None, start: str, end: str) -> str:
    """Identify one repeating period of a timetable."""
    return f"{timetable_id}{_UID_SEPARATOR}{start}-{end}"


def _split_uid(uid: str) -> tuple[str, str, str]:
    try:
        timetable_id, times = uid.rsplit(_UID_SEPARATOR, 1)
        start, end = times.split("-")
    except ValueError as err:
        raise HomeAssistantError(f"{uid} is not a Beurer CosyNight schedule") from err
    return timetable_id, start, end


def _rrule_for(weekdays: list[int]) -> str:
    days = ",".join(_RRULE_DAYS[d - 1] for d in sorted(weekdays) if 1 <= d <= 7)
    return f"FREQ=WEEKLY;BYDAY={days}"


def _summary(body: int | None, feet: int | None) -> str:
    parts = []
    if body is not None:
        parts.append(f"Body {body}")
    if feet is not None:
        parts.append(f"Feet {feet}")
    return "Heating: " + ", ".join(parts)


def parse_levels(summary: str | None) -> tuple[int, int]:
    """Read ``(body, feet)`` levels from an event title.

    Accepts "Body 6, Feet 4" (either zone may be left out, meaning off) or a
    bare number such as "5" for both zones.
    """
    text = (summary or "").strip()
    if re.fullmatch(r"\d", text):
        return int(text), int(text)
    body = re.search(r"body\D{0,3}(\d)", text, re.IGNORECASE)
    feet = re.search(r"feet\D{0,3}(\d)", text, re.IGNORECASE)
    if not body and not feet:
        raise HomeAssistantError(
            f"Can't read heating levels from {text!r}. {_LEVEL_HINT}"
        )
    return (int(body[1]) if body else 0, int(feet[1]) if feet else 0)


def parse_weekdays(rrule: str, default: list[int]) -> list[int]:
    """Weekdays (1 = Monday) from a weekly repeat rule.

    ``default`` is used when the rule doesn't name days.
    """
    parts = dict(
        item.split("=", 1)
        for item in rrule.removeprefix("RRULE:").split(";")
        if "=" in item
    )
    if parts.get("FREQ") != "WEEKLY" or set(parts) - {"FREQ", "BYDAY"}:
        raise HomeAssistantError(
            "Beurer schedules only support repeating every week on chosen days "
            "(no interval, end date or count)."
        )
    if "BYDAY" not in parts:
        return default
    try:
        return sorted({_RRULE_DAYS.index(day) + 1 for day in parts["BYDAY"].split(",")})
    except ValueError as err:
        raise HomeAssistantError(f"Unsupported repeat days: {parts['BYDAY']}") from err


def _local(value: Any) -> datetime.datetime:
    if not isinstance(value, datetime.datetime):
        raise HomeAssistantError(
            "Heating periods need a start and end time, not all-day."
        )
    tz = dt_util.get_default_time_zone()
    return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)


def parse_period(
    event: dict[str, Any],
    existing: tuple[str, str, int | None, int | None] | None = None,
    existing_weekdays: list[int] | None = None,
) -> tuple[str, str, int, int, list[int]]:
    """Turn calendar event fields into ``(start, end, body, feet, weekdays)``.

    When updating, times and days that the event doesn't mention keep their
    current values (``existing`` and ``existing_weekdays``).
    """
    if "dtstart" in event or existing is None:
        start = _local(event.get("dtstart"))
        end = _local(event.get("dtend"))
        if not datetime.timedelta(0) < end - start < datetime.timedelta(days=1):
            raise HomeAssistantError("A heating period must be shorter than 24 hours.")
        start_text, end_text = start.strftime("%H:%M"), end.strftime("%H:%M")
        if start_text == end_text:
            raise HomeAssistantError(
                "A heating period needs different start and end times."
            )
        default_days = [start.isoweekday()]
    else:
        start_text, end_text = existing[0], existing[1]
        default_days = existing_weekdays or []
    if event.get("rrule"):
        weekdays = parse_weekdays(event["rrule"], existing_weekdays or default_days)
    elif existing_weekdays:
        weekdays = existing_weekdays
    else:
        raise HomeAssistantError(
            "Beurer schedules repeat every week: set the event to repeat weekly."
        )
    body, feet = parse_levels(event.get("summary"))
    return start_text, end_text, body, feet, weekdays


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
                        uid=series_uid(timetable.id, p_start, p_end),
                        recurrence_id=event_start.strftime("%Y%m%dT%H%M%S"),
                        rrule=_rrule_for(timetable.weekdays),
                    )
                )
        day += datetime.timedelta(days=1)
    events.sort(key=lambda event: (event.start, event.end))
    return events


class ScheduleCalendar(
    CoordinatorEntity[BeurerCosyNightAccountCoordinator], CalendarEntity
):
    """The device's enabled heating schedules as calendar events.

    Schedules that are switched off are not shown. Each event is one heating
    period that repeats weekly; creating, editing or deleting it changes the
    schedule in the Beurer account. Only weekly repeats are possible, so a
    single occurrence can't be changed on its own.
    """

    _attr_has_entity_name = True
    _attr_name = "Schedule"
    _attr_icon = "mdi:calendar-clock"
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(
        self,
        coordinator: BeurerCosyNightAccountCoordinator,
        hub: beurer_cosynight.BeurerCosyNight,
        device: beurer_cosynight.Device,
    ) -> None:
        super().__init__(coordinator)
        self._hub = hub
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

    # -- writing back to Beurer ------------------------------------------------

    def _timetable_for(self, uid: str) -> tuple[Timetable, tuple[str, str]]:
        timetable_id, start, end = _split_uid(uid)
        data = self.coordinator.data
        for timetable in data.timetables if data else []:
            if timetable.id == timetable_id and timetable.device_id == self._device_id:
                return timetable, (start, end)
        raise HomeAssistantError("This schedule no longer exists.")

    @staticmethod
    def _reject_partial(
        recurrence_id: str | None, recurrence_range: str | None
    ) -> None:
        if recurrence_id or recurrence_range:
            raise HomeAssistantError(
                "Beurer schedules repeat every week, so a single occurrence can't be "
                "changed. Edit or delete the whole repeating event instead."
            )

    async def _save(self, timetable: Timetable) -> None:
        try:
            await self.coordinator.async_call(self._hub.save_timetable, timetable)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    @staticmethod
    def _with_periods(
        timetable: Timetable,
        periods: list[tuple[str, str, int | None, int | None]],
        weekdays: list[int],
    ) -> Timetable:
        return Timetable(
            id=timetable.id,
            device_id=timetable.device_id,
            active=timetable.active,
            weekdays=weekdays,
            body=[TimetableSetting(s, e, b) for s, e, b, _ in periods if b is not None],
            feet=[TimetableSetting(s, e, f) for s, e, _, f in periods if f is not None],
        )

    async def async_create_event(self, **kwargs: Any) -> None:
        """Create a new weekly schedule with one heating period."""
        start, end, body, feet, weekdays = parse_period(kwargs)
        known = (
            {t.id for t in self.coordinator.data.timetables}
            if self.coordinator.data
            else set()
        )
        await self._save(
            Timetable(
                id=None,
                device_id=self._device_id,
                active=True,
                weekdays=weekdays,
                body=[TimetableSetting(start, end, body)],
                feet=[TimetableSetting(start, end, feet)],
            )
        )
        # Make sure the new schedule is on, so that it shows up here.
        for created in (
            self.coordinator.data.timetables if self.coordinator.data else []
        ):
            if created.id not in known and not created.active:
                await self.coordinator.async_call(
                    self._hub.set_timetable_active, created.id, True
                )

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Change one repeating period (its times, levels or days)."""
        self._reject_partial(recurrence_id, recurrence_range)
        timetable, key = self._timetable_for(uid)
        periods = _periods(timetable)
        current = next((p for p in periods if (p[0], p[1]) == key), None)
        if current is None:
            raise HomeAssistantError("This heating period no longer exists.")
        start, end, body, feet, weekdays = parse_period(
            event, current, timetable.weekdays
        )
        others = [p for p in periods if p is not current]
        new = (start, end, body, feet)
        if weekdays == timetable.weekdays or not others:
            await self._save(self._with_periods(timetable, others + [new], weekdays))
            return
        # The period moves to different days, but its siblings stay put: split it
        # into a schedule of its own.
        await self._save(self._with_periods(timetable, others, timetable.weekdays))
        await self._save(
            self._with_periods(dataclasses.replace(timetable, id=None), [new], weekdays)
        )

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Delete one repeating period, and its schedule if it was the last."""
        self._reject_partial(recurrence_id, recurrence_range)
        timetable, key = self._timetable_for(uid)
        others = [p for p in _periods(timetable) if (p[0], p[1]) != key]
        if others:
            await self._save(self._with_periods(timetable, others, timetable.weekdays))
        else:
            await self.coordinator.async_call(self._hub.delete_timetable, timetable.id)
