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
from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.exceptions import HomeAssistantError

from custom_components.beurer_cosynight.calendar import (
    ScheduleCalendar,
    async_setup_entry,
    events_between,
    parse_levels,
    parse_weekdays,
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
        assert events[0].uid == "t1@23:00-03:00"
        assert events[0].recurrence_id == "20260105T230000"
        assert events[0].rrule == "FREQ=WEEKLY;BYDAY=MO"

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
            [make_timetable(device_id="other")],
            MOCK_DEVICE_ID,
            MON,
            dt(2026, 1, 12),
            UTC,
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
        assert len({(e.uid, e.recurrence_id) for e in events}) == len(events)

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
        cal = ScheduleCalendar(account, MagicMock(), device)
        assert cal.unique_id == f"beurer_cosynight_{device.id}_schedule_calendar"
        assert cal.name == "Schedule"
        assert cal.device_info["identifiers"] == {(DOMAIN, device.id)}

    def test_event_is_current_period(self, account, device):
        cal = ScheduleCalendar(account, MagicMock(), device)
        with (
            patch(
                "custom_components.beurer_cosynight.calendar.dt_util.now",
                return_value=dt(2026, 1, 6, 1),
            ),
            patch(
                "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
                return_value=UTC,
            ),
        ):
            event = cal.event
        assert event is not None
        assert event.start == dt(2026, 1, 5, 23)

    def test_event_is_next_period(self, account, device):
        cal = ScheduleCalendar(account, MagicMock(), device)
        with (
            patch(
                "custom_components.beurer_cosynight.calendar.dt_util.now",
                return_value=dt(2026, 1, 6, 12),
            ),
            patch(
                "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
                return_value=UTC,
            ),
        ):
            event = cal.event
        assert event.start == dt(2026, 1, 12, 23)

    def test_no_event_without_schedules(self, account, device):
        account.data.timetables.clear()
        assert ScheduleCalendar(account, MagicMock(), device).event is None

    def test_no_event_without_data(self, account, device):
        account.data = None
        assert ScheduleCalendar(account, MagicMock(), device).event is None

    async def test_get_events(self, account, device):
        cal = ScheduleCalendar(account, MagicMock(), device)
        with patch(
            "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
            return_value=UTC,
        ):
            events = await cal.async_get_events(MagicMock(), MON, dt(2026, 1, 20))
        assert [e.start for e in events] == [
            dt(2026, 1, 5, 23),
            dt(2026, 1, 12, 23),
            dt(2026, 1, 19, 23),
        ]


async def test_setup_adds_one_calendar_per_device(account, device):
    hass = MagicMock()
    hass.data = {
        DOMAIN: {
            "e1": {
                "devices": [device],
                "account_coordinator": account,
                "hub": MagicMock(),
            }
        }
    }
    entry = MagicMock(entry_id="e1")
    add = MagicMock()
    await async_setup_entry(hass, entry, add)
    (entities,) = add.call_args.args
    entities = list(entities)
    assert len(entities) == 1
    assert isinstance(entities[0], ScheduleCalendar)


class TestParsing:
    @pytest.mark.parametrize(
        ("text", "levels"),
        [
            ("Heating: Body 6, Feet 4", (6, 4)),
            ("body 3", (3, 0)),
            ("Feet: 9", (0, 9)),
            ("5", (5, 5)),
        ],
    )
    def test_levels(self, text, levels):
        assert parse_levels(text) == levels

    @pytest.mark.parametrize("text", ["", None, "Sleep", "Body ten"])
    def test_levels_rejected(self, text):
        with pytest.raises(HomeAssistantError, match="heating levels"):
            parse_levels(text)

    def test_weekdays(self):
        assert parse_weekdays("FREQ=WEEKLY;BYDAY=FR,MO", [3]) == [1, 5]
        assert parse_weekdays("RRULE:FREQ=WEEKLY", [3]) == [3]

    @pytest.mark.parametrize(
        "rule",
        [
            "FREQ=DAILY",
            "FREQ=WEEKLY;INTERVAL=2",
            "FREQ=WEEKLY;COUNT=3",
            "FREQ=WEEKLY;BYDAY=1MO",
        ],
    )
    def test_weekdays_rejected(self, rule):
        with pytest.raises(HomeAssistantError):
            parse_weekdays(rule, [1])


@pytest.fixture
def writable(device):
    """A calendar over two timetables, with a recording coordinator."""
    two_periods = make_timetable(
        "t2",
        weekdays=[6, 7],
        body=[
            TimetableSetting("08:00", "09:00", 2),
            TimetableSetting("22:00", "23:00", 5),
        ],
        feet=[
            TimetableSetting("08:00", "09:00", 1),
            TimetableSetting("22:00", "23:00", 3),
        ],
    )
    coord = MagicMock()
    coord.data = AccountData(
        devices={device.id: device}, timetables=[make_timetable(), two_periods]
    )
    coord.async_call = AsyncMock()
    hub = MagicMock()
    cal = ScheduleCalendar(coord, hub, device)
    with patch(
        "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
        return_value=UTC,
    ):
        yield cal, coord, hub


def saved(coord, index=0):
    func, timetable = coord.async_call.await_args_list[index].args
    return func, timetable


class TestWriting:
    def test_features(self, account, device):
        cal = ScheduleCalendar(account, MagicMock(), device)
        assert cal.supported_features == (
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT
        )

    async def test_create(self, writable):
        cal, coord, hub = writable
        await cal.async_create_event(
            dtstart=dt(2026, 1, 5, 21, 30),
            dtend=dt(2026, 1, 6, 1),
            summary="Body 7, Feet 2",
            rrule="FREQ=WEEKLY;BYDAY=MO,WE",
        )
        func, timetable = saved(coord)
        assert func == hub.save_timetable
        assert timetable.id is None
        assert timetable.device_id == MOCK_DEVICE_ID
        assert timetable.weekdays == [1, 3]
        assert timetable.body == [TimetableSetting("21:30", "01:00", 7)]
        assert timetable.feet == [TimetableSetting("21:30", "01:00", 2)]

    async def test_create_converts_to_local_time(self, writable):
        cal, coord, _ = writable
        tz = datetime.timezone(datetime.timedelta(hours=2))
        with patch(
            "custom_components.beurer_cosynight.calendar.dt_util.get_default_time_zone",
            return_value=tz,
        ):
            await cal.async_create_event(
                dtstart=datetime.datetime(2026, 1, 5, 22, 0),  # naive = local
                dtend=datetime.datetime(2026, 1, 6, 6, 0),
                summary="5",
                rrule="FREQ=WEEKLY",
            )
        _, timetable = saved(coord)
        assert timetable.body == [TimetableSetting("22:00", "06:00", 5)]
        assert timetable.weekdays == [1]

    async def test_create_switches_on_a_schedule_the_server_left_off(self, writable):
        cal, coord, hub = writable

        async def fake_call(func, *args):
            if func == hub.save_timetable:
                coord.data.timetables.append(make_timetable("new", active=False))

        coord.async_call.side_effect = fake_call
        await cal.async_create_event(
            dtstart=dt(2026, 1, 5, 21),
            dtend=dt(2026, 1, 5, 22),
            summary="5",
            rrule="FREQ=WEEKLY",
        )
        assert coord.async_call.await_args_list[-1].args == (
            hub.set_timetable_active,
            "new",
            True,
        )

    @pytest.mark.parametrize(
        "bad",
        [
            dict(rrule=None),
            dict(rrule="FREQ=DAILY"),
            dict(summary="Sleep"),
            dict(dtend=dt(2026, 1, 5, 21)),
            dict(dtend=dt(2026, 1, 7, 21)),
            dict(dtstart=datetime.date(2026, 1, 5), dtend=datetime.date(2026, 1, 6)),
        ],
    )
    async def test_create_rejects_what_beurer_cannot_store(self, writable, bad):
        cal, coord, _ = writable
        event = dict(
            dtstart=dt(2026, 1, 5, 21),
            dtend=dt(2026, 1, 5, 22),
            summary="Body 5, Feet 5",
            rrule="FREQ=WEEKLY",
        )
        event.update(bad)
        with pytest.raises(HomeAssistantError):
            await cal.async_create_event(**event)
        coord.async_call.assert_not_awaited()

    async def test_api_validation_error_is_surfaced(self, writable):
        cal, coord, _ = writable
        coord.async_call.side_effect = ValueError("periods overlap")
        with pytest.raises(HomeAssistantError, match="periods overlap"):
            await cal.async_create_event(
                dtstart=dt(2026, 1, 5, 21),
                dtend=dt(2026, 1, 5, 22),
                summary="5",
                rrule="FREQ=WEEKLY",
            )

    async def test_update_in_place(self, writable):
        cal, coord, hub = writable
        await cal.async_update_event(
            "t1@23:00-03:00",
            {
                "dtstart": dt(2026, 1, 5, 22, 30),
                "dtend": dt(2026, 1, 6, 4),
                "summary": "Body 8, Feet 1",
                "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            },
        )
        func, timetable = saved(coord)
        assert func == hub.save_timetable
        assert timetable.id == "t1"
        assert timetable.weekdays == [1, 2, 3, 4, 5]
        assert timetable.body == [TimetableSetting("22:30", "04:00", 8)]
        assert timetable.feet == [TimetableSetting("22:30", "04:00", 1)]

    async def test_update_keeps_sibling_periods(self, writable):
        cal, coord, _ = writable
        await cal.async_update_event(
            "t2@08:00-09:00",
            {
                "dtstart": dt(2026, 1, 10, 8),
                "dtend": dt(2026, 1, 10, 9, 30),
                "summary": "Body 4, Feet 4",
                "rrule": "FREQ=WEEKLY;BYDAY=SA,SU",
            },
        )
        _, timetable = saved(coord)
        assert coord.async_call.await_count == 1
        assert {(s.start, s.end, s.level) for s in timetable.body} == {
            ("22:00", "23:00", 5),
            ("08:00", "09:30", 4),
        }

    async def test_update_without_times_keeps_them(self, writable):
        cal, coord, _ = writable
        await cal.async_update_event("t1@23:00-03:00", {"summary": "Body 1, Feet 1"})
        _, timetable = saved(coord)
        assert timetable.body == [TimetableSetting("23:00", "03:00", 1)]
        assert timetable.weekdays == [1, 2, 3, 4, 5]

    async def test_update_moving_one_period_splits_the_schedule(self, writable):
        cal, coord, _ = writable
        await cal.async_update_event(
            "t2@08:00-09:00",
            {
                "dtstart": dt(2026, 1, 5, 8),
                "dtend": dt(2026, 1, 5, 9),
                "summary": "Body 2, Feet 1",
                "rrule": "FREQ=WEEKLY;BYDAY=MO",
            },
        )
        assert coord.async_call.await_count == 2
        _, remaining = saved(coord, 0)
        _, moved = saved(coord, 1)
        assert remaining.id == "t2" and remaining.weekdays == [6, 7]
        assert remaining.body == [TimetableSetting("22:00", "23:00", 5)]
        assert moved.id is None and moved.weekdays == [1]
        assert moved.body == [TimetableSetting("08:00", "09:00", 2)]

    async def test_update_single_period_schedule_can_change_days(self, writable):
        cal, coord, _ = writable
        await cal.async_update_event(
            "t1@23:00-03:00",
            {"summary": "Body 6, Feet 4", "rrule": "FREQ=WEEKLY;BYDAY=SA"},
        )
        assert coord.async_call.await_count == 1
        _, timetable = saved(coord)
        assert timetable.id == "t1" and timetable.weekdays == [6]

    async def test_delete_last_period_deletes_schedule(self, writable):
        cal, coord, hub = writable
        await cal.async_delete_event("t1@23:00-03:00")
        assert coord.async_call.await_args.args == (hub.delete_timetable, "t1")

    async def test_delete_one_of_several_periods(self, writable):
        cal, coord, hub = writable
        await cal.async_delete_event("t2@22:00-23:00")
        func, timetable = saved(coord)
        assert func == hub.save_timetable
        assert timetable.body == [TimetableSetting("08:00", "09:00", 2)]
        assert timetable.feet == [TimetableSetting("08:00", "09:00", 1)]

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(recurrence_id="20260105T230000"),
            dict(recurrence_range="THISANDFUTURE"),
        ],
    )
    async def test_single_occurrences_cannot_be_changed(self, writable, kwargs):
        cal, coord, _ = writable
        with pytest.raises(HomeAssistantError, match="single occurrence"):
            await cal.async_delete_event("t1@23:00-03:00", **kwargs)
        with pytest.raises(HomeAssistantError, match="single occurrence"):
            await cal.async_update_event("t1@23:00-03:00", {"summary": "5"}, **kwargs)
        coord.async_call.assert_not_awaited()

    @pytest.mark.parametrize("uid", ["garbage", "gone@23:00-03:00", "t1@01:00-02:00"])
    async def test_unknown_events(self, writable, uid):
        cal, coord, _ = writable
        with pytest.raises(HomeAssistantError):
            await cal.async_delete_event(uid) if uid != "t1@01:00-02:00" else (
                await cal.async_update_event(uid, {"summary": "5"})
            )
        coord.async_call.assert_not_awaited()

    async def test_other_devices_schedules_are_untouchable(self, writable):
        cal, coord, _ = writable
        coord.data.timetables.append(make_timetable("t9", device_id="other"))
        with pytest.raises(HomeAssistantError, match="no longer exists"):
            await cal.async_delete_event("t9@23:00-03:00")
