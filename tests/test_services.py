"""Tests for the schedule/device management services."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from custom_components.beurer_cosynight import (
    DELETE_TIMETABLE_SCHEMA,
    RENAME_DEVICE_SCHEMA,
    SET_ALL_TIMETABLES_SCHEMA,
    SET_TIMETABLE_SCHEMA,
    _async_register_services,
)
from custom_components.beurer_cosynight.beurer_cosynight import (
    BeurerCosyNight,
    Timetable,
    TimetableSetting,
)
from custom_components.beurer_cosynight.const import DOMAIN
from custom_components.beurer_cosynight.coordinator import AccountData

from .conftest import MOCK_DEVICE_ID

HA_DEVICE_ID = "ha-device-1"
SLOT = {"start": "22:00", "end": "06:30", "body": 5, "feet": 3}


def existing_timetable():
    return Timetable(
        id="t1",
        device_id=MOCK_DEVICE_ID,
        active=True,
        weekdays=[1],
        body=[],
        feet=[],
    )


@pytest.fixture
def env(mock_hass):
    """Registered handlers plus the mocks behind them."""
    hub = AsyncMock(spec=BeurerCosyNight)
    account = MagicMock()
    account.data = AccountData(devices={}, timetables=[existing_timetable()])
    account.async_call = AsyncMock()
    entry_data = {
        "hub": hub,
        "account_coordinator": account,
        "coordinators": {MOCK_DEVICE_ID: MagicMock()},
    }
    mock_hass.data = {DOMAIN: {"entry1": entry_data}}
    mock_hass.services.has_service.return_value = False
    _async_register_services(mock_hass)
    handlers = {
        call[0][1]: call[0][2]
        for call in mock_hass.services.async_register.call_args_list
    }

    device_entry = MagicMock()
    device_entry.identifiers = {(DOMAIN, MOCK_DEVICE_ID)}
    dev_reg = MagicMock()
    dev_reg.async_get.return_value = device_entry

    ent_reg = MagicMock()
    entity = MagicMock()
    entity.platform = DOMAIN
    entity.unique_id = "beurer_cosynight_timetable_t1"
    ent_reg.async_get.return_value = entity

    with (
        patch("custom_components.beurer_cosynight.dr.async_get", return_value=dev_reg),
        patch("custom_components.beurer_cosynight.er.async_get", return_value=ent_reg),
    ):
        yield MagicMock(
            handlers=handlers,
            hub=hub,
            account=account,
            hass=mock_hass,
            dev_reg=dev_reg,
            ent_reg=ent_reg,
            entity=entity,
        )


def call(data):
    return MagicMock(data=data)


class TestSchemas:
    def test_set_timetable_normalises_input(self):
        data = SET_TIMETABLE_SCHEMA(
            {
                "device_id": "d",
                "weekdays": "mon",
                "slots": {"start": "22:00:00", "end": "6:30", "body": "5", "feet": 3},
            }
        )
        assert data["weekdays"] == ["mon"]
        assert data["slots"] == [
            {"start": "22:00", "end": "06:30", "body": 5, "feet": 3}
        ]

    @pytest.mark.parametrize(
        "bad",
        [
            {"weekdays": [], "slots": [SLOT]},
            {"weekdays": ["funday"], "slots": [SLOT]},
            {"weekdays": ["mon"], "slots": []},
            {"weekdays": ["mon"], "slots": [{**SLOT, "body": 10}]},
            {"weekdays": ["mon"], "slots": [{**SLOT, "start": "25:00"}]},
            {"weekdays": ["mon"], "slots": [{"start": "22:00", "end": "23:00"}]},
        ],
    )
    def test_set_timetable_rejects_bad_input(self, bad):
        with pytest.raises(vol.Invalid):
            SET_TIMETABLE_SCHEMA({"device_id": "d", **bad})

    def test_other_schemas(self):
        assert DELETE_TIMETABLE_SCHEMA({"entity_id": "switch.x"})
        assert SET_ALL_TIMETABLES_SCHEMA({"active": "on"})["active"] is True
        with pytest.raises(vol.Invalid):
            RENAME_DEVICE_SCHEMA({"device_id": "d", "name": ""})


class TestSetTimetable:
    async def test_create(self, env):
        env.account.async_call.side_effect = [None]
        await env.handlers["set_timetable"](
            call(
                {
                    "device_id": HA_DEVICE_ID,
                    "weekdays": ["mon", "sun"],
                    "slots": [SLOT],
                }
            )
        )
        func, timetable = env.account.async_call.await_args.args
        assert func == env.hub.save_timetable
        assert timetable.id is None
        assert timetable.device_id == MOCK_DEVICE_ID
        assert timetable.weekdays == [1, 7]
        assert timetable.body == [TimetableSetting("22:00", "06:30", 5)]
        assert timetable.feet == [TimetableSetting("22:00", "06:30", 3)]
        # No explicit "active": nothing else to do.
        assert env.account.async_call.await_count == 1

    async def test_update_existing_keeps_id(self, env):
        await env.handlers["set_timetable"](
            call({"entity_id": "switch.sched", "weekdays": ["tue"], "slots": [SLOT]})
        )
        timetable = env.account.async_call.await_args.args[1]
        assert timetable.id == "t1"
        assert timetable.device_id == MOCK_DEVICE_ID
        assert timetable.weekdays == [2]

    async def test_create_then_set_active_uses_new_id(self, env):
        async def fake_call(func, *args):
            if func == env.hub.save_timetable:
                new = existing_timetable()
                new.id = "t-new"
                env.account.data.timetables.append(new)

        env.account.async_call.side_effect = fake_call
        await env.handlers["set_timetable"](
            call(
                {
                    "device_id": HA_DEVICE_ID,
                    "weekdays": ["mon"],
                    "slots": [SLOT],
                    "active": False,
                }
            )
        )
        assert env.account.async_call.await_args_list[-1].args == (
            env.hub.set_timetable_active,
            "t-new",
            False,
        )

    async def test_update_with_active_flag(self, env):
        await env.handlers["set_timetable"](
            call(
                {
                    "entity_id": "switch.sched",
                    "weekdays": ["mon"],
                    "slots": [SLOT],
                    "active": True,
                }
            )
        )
        assert env.account.async_call.await_args_list[-1].args == (
            env.hub.set_timetable_active,
            "t1",
            True,
        )

    async def test_create_with_active_but_id_not_found_is_ignored(self, env):
        await env.handlers["set_timetable"](
            call(
                {
                    "device_id": HA_DEVICE_ID,
                    "weekdays": ["mon"],
                    "slots": [SLOT],
                    "active": True,
                }
            )
        )
        assert env.account.async_call.await_count == 1

    async def test_requires_device_or_entity(self, env):
        with pytest.raises(HomeAssistantError, match="device_id or entity_id"):
            await env.handlers["set_timetable"](
                call({"weekdays": ["mon"], "slots": [SLOT]})
            )

    async def test_bad_time_becomes_ha_error(self, env):
        env.account.async_call.side_effect = ValueError("Time out of range")
        with pytest.raises(HomeAssistantError, match="out of range"):
            await env.handlers["set_timetable"](
                call({"device_id": HA_DEVICE_ID, "weekdays": ["mon"], "slots": [SLOT]})
            )

    async def test_entity_that_is_not_a_schedule(self, env):
        env.entity.unique_id = "beurer_cosynight_dev_timer"
        with pytest.raises(HomeAssistantError, match="not a Beurer CosyNight schedule"):
            await env.handlers["set_timetable"](
                call({"entity_id": "number.x", "weekdays": ["mon"], "slots": [SLOT]})
            )

    async def test_schedule_gone(self, env):
        env.account.data.timetables.clear()
        with pytest.raises(HomeAssistantError, match="no longer exists"):
            await env.handlers["set_timetable"](
                call(
                    {"entity_id": "switch.sched", "weekdays": ["mon"], "slots": [SLOT]}
                )
            )


class TestOtherServices:
    async def test_delete_timetable(self, env):
        await env.handlers["delete_timetable"](call({"entity_id": "switch.sched"}))
        env.account.async_call.assert_awaited_once_with(env.hub.delete_timetable, "t1")

    async def test_delete_unknown_entity(self, env):
        env.ent_reg.async_get.return_value = None
        with pytest.raises(HomeAssistantError):
            await env.handlers["delete_timetable"](call({"entity_id": "switch.nope"}))

    async def test_set_all_for_device_account(self, env):
        await env.handlers["set_all_timetables_active"](
            call({"device_id": HA_DEVICE_ID, "active": False})
        )
        env.account.async_call.assert_awaited_once_with(
            env.hub.set_all_timetables_active, False
        )

    async def test_set_all_defaults_to_every_account(self, env):
        await env.handlers["set_all_timetables_active"](call({"active": True}))
        env.account.async_call.assert_awaited_once_with(
            env.hub.set_all_timetables_active, True
        )

    async def test_rename_device_reloads_entry(self, env):
        await env.handlers["rename_device"](
            call({"device_id": HA_DEVICE_ID, "name": "Left"})
        )
        env.account.async_call.assert_awaited_once_with(
            env.hub.rename_device, MOCK_DEVICE_ID, "Left"
        )
        env.hass.config_entries.async_schedule_reload.assert_called_once_with("entry1")

    async def test_set_active_device(self, env):
        await env.handlers["set_active_device"](call({"device_id": HA_DEVICE_ID}))
        env.account.async_call.assert_awaited_once_with(
            env.hub.set_active_device, MOCK_DEVICE_ID
        )

    async def test_remove_device_cleans_up(self, env):
        await env.handlers["remove_device"](call({"device_id": HA_DEVICE_ID}))
        env.account.async_call.assert_awaited_once_with(
            env.hub.remove_device, MOCK_DEVICE_ID
        )
        env.dev_reg.async_remove_device.assert_called_once_with(HA_DEVICE_ID)
        env.hass.config_entries.async_schedule_reload.assert_called_once_with("entry1")

    async def test_remove_device_failure_keeps_everything(self, env):
        env.account.async_call.side_effect = HomeAssistantError("API error")
        with pytest.raises(HomeAssistantError):
            await env.handlers["remove_device"](call({"device_id": HA_DEVICE_ID}))
        env.dev_reg.async_remove_device.assert_not_called()
        env.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_unknown_ha_device(self, env):
        env.dev_reg.async_get.return_value = None
        with pytest.raises(HomeAssistantError, match="not found"):
            await env.handlers["set_active_device"](call({"device_id": "nope"}))

    async def test_device_not_owned_by_any_entry(self, env):
        env.hass.data[DOMAIN]["entry1"]["coordinators"] = {}
        with pytest.raises(HomeAssistantError, match="No coordinator"):
            await env.handlers["set_active_device"](call({"device_id": HA_DEVICE_ID}))

    async def test_services_not_registered_twice(self, env):
        env.hass.services.async_register.reset_mock()
        env.hass.services.has_service.return_value = True
        _async_register_services(env.hass)
        env.hass.services.async_register.assert_not_called()
