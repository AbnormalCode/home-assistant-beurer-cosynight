"""Tests for the schedule calendar entity."""

from __future__ import annotations

import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.beurer_cosynight.beurer_cosynight import (
    Device,
    Timetable,
    TimetableSetting,
)
from custom_components.beurer_cosynight.calendar import (
    ScheduleCalendar,
    async_setup_entry,
    events_between,
)
from custom_components.beurer_cosynight.const import DOMAIN
from custom_components.beurer_cosynight.coordinator import AccountData

from .conftest import MOCK_DEVICE_ID

UTC = datetime.timezone.utc


def dt(y, m, d, hh=0, mm=0):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=UTC)


def make_timetable(tid="t1", **overrides):
    values = dict(
        id=tid,
        device_id=MOCK_DEVICE_ID,
        active=True,
        weekdays=[1, 2, 3, 4, 5],
        body=[TimetableSetting("23:00", "03:00", 6)],
        feet=[TimetableSetting("23:00", "03:00", 4)],
    )
    values.update(overrides)
    return Timetable(**values)


# 2026-01-05 is a Monday.
MON = dt(2026, 1, 5)


class TestEventsBetween:
    def test_period_past_midnight_runs_into_next_day(self):
        events = events_between(
            [make_timetable(weekdays=[1])], MOCK_DEVICE_ID, MON, dt(2026, 1, 12), UTC
        )
        assert len(events) == 1
        assert events[0].start == dt(2026, 1, 5, 23)
        assert events[0].end == dt(2026, 1, 6, 3)
        assert events[0].summary == "Heating: Body 6, Feet 4"

    def test_only_scheduled_weekdays(self):
        events = events_between(
            [make_timetable()], MOCK_DEVICE_ID, MON, dt(2026, 1, 12), UTC
        )
        assert [e.start.isoweekday() for e in events] == [1, 2, 3, 4, 5]

    def test_period_started_before_window_is_included(self):
        # The Monday 23:00 period is still running at 01:00 on Tuesday.
        events = events_between(
            [make_timetable(weekdays=[1])],
            MOCK_DEVICE_ID,
            dt(2026, 1, 6, 1),
            dt(2026, 1, 6, 2),
            UTC,
        )
        assert [e.start for e in events] == [dt(2026, 1, 5, 23)]

    def test_inactive_timetable_is_skipped(self):
        events = events_between(
            [make_timetable(active=False)], MOCK_DEVICE_ID, MON, dt(2026, 1, 12), UTC
        )
        assert events == []

    def test_other_device_is_skipped(self):
        events = events_between(
            [make_timetable(device_id="other")], MOCK_DEVICE_ID, MON, dt(2026, 1, 12), UTC
        )
        assert events == []

    def test_same_day_period(self):
        tt = make_timetable(
            weekdays=[1],
            body=[TimetableSetting("08:00", "09:30", 2)],
            feet=[TimetableSetting("08:00", "09:30", 1)],
        )
        (event,) = events_between([tt], MOCK_DEVICE_ID, MON, dt(2026, 1, 6), UTC)
        assert (event.start, event.end) == (dt(2026, 1, 5, 8), dt(2026, 1, 5, 9, 30))

    def test_differing_zone_periods_become_separate_events(self):
        tt = make_timetable(
            weekdays=[1],
            body=[TimetableSetting("22:00", "23:00", 5)],
            feet=[TimetableSetting("22:30", "23:00", 3)],
        )
        events = events_between([tt], MOCK_DEVICE_ID, MON, dt(2026, 1, 6), UTC)
        assert [e.summary for e in events] == ["Heating: Body 5", "Heating: Feet 3"]

    def test_ordered_and_unique_ids(self):
        events = events_between(
            [make_timetable("b"), make_timetable("a")],
            MOCK_DEVICE_ID,
            MON,
            dt(2026, 1, 12),
            UTC,
        )
        assert events == sorted(events, key=lambda e: (e.start, e.end))
        assert len({e.uid for e in events}) == len(events)

    def test_bad_time_is_ignored(self):
        tt = make_timetable(body=[TimetableSetting("nonsense", "03:00", 6)], feet=[])
        assert events_between([tt], MOCK_DEVICE_ID, MON, dt(2026, 1, 12), UTC) == []

    def test_window_end_is_exclusive(self):
        events = events_between(
            [make_timetable(weekdays=[1])], MOCK_DEVICE_ID, MON, dt(2026, 1, 5, 23), UTC
        )
        assert events == []


@pytest.fixture
def device():
    return Device(
        active=True, id=MOCK_DEVICE_ID, name="My Mattress Pad", requiresUpdate=False
    )


@pytest.fixture
def account(device):
    coord = MagicMock()
    coord.data = AccountData(
        devices={device.id: device}, timetables=[make_timetable(weekdays=[1])]
    )
    return coord


class TestScheduleCalendar:
    def test_identity(self, account, device):
        cal = ScheduleCalendar(account, device)
        assert cal.unique_id == f"beurer_cosynight_{device.id}_schedule_calendar"
        assert cal.name == "Schedule"
        assert cal.device_info["identifiers"] == {(DOMAIN, device.id)}

    def test_event_is_current_period(self, account, device):
        cal = ScheduleCalendar(account, device)
        with patch(
            "custom_components.beurer_cosynight.calendar.dt_util.now",
            return_value=dt(2026, 1, 6, 1),
        ), patch(
            "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
            return_value=UTC,
        ):
            event = cal.event
        assert event is not None
        assert event.start == dt(2026, 1, 5, 23)

    def test_event_is_next_period(self, account, device):
        cal = ScheduleCalendar(account, device)
        with patch(
            "custom_components.beurer_cosynight.calendar.dt_util.now",
            return_value=dt(2026, 1, 6, 12),
        ), patch(
            "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
            return_value=UTC,
        ):
            event = cal.event
        assert event.start == dt(2026, 1, 12, 23)

    def test_no_event_without_schedules(self, account, device):
        account.data.timetables.clear()
        assert ScheduleCalendar(account, device).event is None

    def test_no_event_without_data(self, account, device):
        account.data = None
        assert ScheduleCalendar(account, device).event is None

    async def test_get_events(self, account, device):
        cal = ScheduleCalendar(account, device)
        with patch(
            "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
            return_value=UTC,
        ):
            events = await cal.async_get_events(
                MagicMock(), MON, dt(2026, 1, 20)
            )
        assert [e.start for e in events] == [
            dt(2026, 1, 5, 23),
            dt(2026, 1, 12, 23),
            dt(2026, 1, 19, 23),
        ]


async def test_setup_adds_one_calendar_per_device(account, device):
    hass = MagicMock()
    hass.data = {
        DOMAIN: {"e1": {"devices": [device], "account_coordinator": account}}
    }
    entry = MagicMock(entry_id="e1")
    add = MagicMock()
    await async_setup_entry(hass, entry, add)
    (entities,) = add.call_args.args
    entities = list(entities)
    assert len(entities) == 1
    assert isinstance(entities[0], ScheduleCalendar)
