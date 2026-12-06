"""Tests for the entities and coordinators added for the 1.8 app features."""

from __future__ import annotations

import dataclasses
import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.beurer_cosynight.beurer_cosynight import (
    ApiError,
    AuthError,
    BeurerCosyNight,
    DayMetric,
    Device,
    DeviceMetrics,
    Timetable,
    TimetableSetting,
)
from custom_components.beurer_cosynight.binary_sensor import (
    ActiveDeviceSensor,
    FirmwareUpdateSensor,
)
from custom_components.beurer_cosynight.button import SetActiveButton
from custom_components.beurer_cosynight.const import DOMAIN
from custom_components.beurer_cosynight.coordinator import (
    AccountData,
    BeurerCosyNightAccountCoordinator,
    BeurerCosyNightMetricsCoordinator,
)
from custom_components.beurer_cosynight.helpers import device_info_for
from custom_components.beurer_cosynight.number import PriceNumber
from custom_components.beurer_cosynight.sensor import (
    FirmwareVersionSensor,
    LatestDayCostSensor,
    LatestDayEnergySensor,
    MonthCostSensor,
    MonthEnergySensor,
)
from custom_components.beurer_cosynight.switch import (
    TimetableSwitch,
    async_setup_entry as switch_setup,
    describe_timetable,
)

from .conftest import MOCK_DEVICE_ID, MOCK_DEVICE_NAME


def utc(y, m, d):
    return datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc)


@pytest.fixture
def device():
    return Device(
        active=True,
        id=MOCK_DEVICE_ID,
        name=MOCK_DEVICE_NAME,
        requiresUpdate=True,
        deviceFirmware="1.0.0.0",
        availableFirmware="1.1.0.0",
    )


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


@pytest.fixture
def account(device):
    coord = MagicMock()
    coord.data = AccountData(devices={device.id: device}, timetables=[make_timetable()])
    coord.async_call = AsyncMock()
    return coord


@pytest.fixture
def metrics():
    coord = MagicMock()
    coord.data = DeviceMetrics(
        days=[
            DayMetric(utc(2026, 1, 30), 1.0, 0.25),
            DayMetric(utc(2026, 2, 1), 2.0, 0.5),
            DayMetric(utc(2026, 2, 2), 3.0, 0.75),
        ],
        price_per_kwh=0.25,
    )
    coord.async_set_price = AsyncMock()
    return coord


class TestDeviceInfo:
    def test_includes_firmware(self, device):
        assert device_info_for(device)["sw_version"] == "1.0.0.0"


class TestFirmwareSensors:
    def test_version_sensor(self, account, device):
        sensor = FirmwareVersionSensor(account, device)
        assert sensor.native_value == "1.0.0.0"
        assert sensor.extra_state_attributes == {"available_firmware": "1.1.0.0"}
        assert sensor.unique_id == f"beurer_cosynight_{device.id}_firmware"

    def test_version_sensor_without_data(self, account, device):
        account.data = None
        sensor = FirmwareVersionSensor(account, device)
        assert sensor.native_value is None
        assert sensor.extra_state_attributes is None

    def test_version_sensor_server_has_no_firmware_data(self, account, device):
        """The server doesn't send a firmware version for every device.

        No attribute should be reported rather than a null one.
        """
        account.data.devices[device.id] = dataclasses.replace(
            device, deviceFirmware=None, availableFirmware=None
        )
        sensor = FirmwareVersionSensor(account, device)
        assert sensor.native_value is None
        assert sensor.extra_state_attributes is None

    def test_update_binary_sensor(self, account, device):
        sensor = FirmwareUpdateSensor(account, device)
        assert sensor.is_on is True
        assert sensor.device_class == BinarySensorDeviceClass.UPDATE
        assert sensor.extra_state_attributes == {
            "installed_firmware": "1.0.0.0",
            "available_firmware": "1.1.0.0",
        }

    def test_update_binary_sensor_server_has_no_firmware_data(self, account, device):
        account.data.devices[device.id] = dataclasses.replace(
            device, deviceFirmware=None, availableFirmware=None
        )
        sensor = FirmwareUpdateSensor(account, device)
        assert sensor.extra_state_attributes is None

    def test_update_binary_sensor_off_and_unknown(self, account, device):
        sensor = FirmwareUpdateSensor(account, device)
        account.data.devices[device.id].requiresUpdate = False
        assert sensor.is_on is False
        account.data = None
        assert sensor.is_on is None

    def test_active_device_sensor(self, account, device):
        sensor = ActiveDeviceSensor(account, device)
        assert sensor.is_on is True
        account.data.devices[device.id].active = False
        assert sensor.is_on is False

    def test_active_device_sensor_unknown_device(self, account, device):
        account.data.devices.clear()
        assert ActiveDeviceSensor(account, device).is_on is None


class TestStatisticSensors:
    def test_latest_day_energy(self, metrics, device):
        sensor = LatestDayEnergySensor(metrics, device)
        assert sensor.native_value == 3.0
        assert sensor.extra_state_attributes == {"date": "2026-02-02"}
        assert sensor.native_unit_of_measurement == "kWh"

    def test_latest_day_cost(self, metrics, device, mock_hass):
        sensor = LatestDayCostSensor(metrics, device, mock_hass)
        assert sensor.native_value == 0.75
        assert sensor.native_unit_of_measurement == "GBP"

    def test_month_totals_only_cover_the_latest_month(self, metrics, device, mock_hass):
        assert MonthEnergySensor(metrics, device).native_value == 5.0
        assert MonthCostSensor(metrics, device, mock_hass).native_value == 1.25

    def test_no_data(self, metrics, device, mock_hass):
        metrics.data = DeviceMetrics(days=[], price_per_kwh=None)
        for sensor in (
            LatestDayEnergySensor(metrics, device),
            LatestDayCostSensor(metrics, device, mock_hass),
            MonthEnergySensor(metrics, device),
            MonthCostSensor(metrics, device, mock_hass),
        ):
            assert sensor.native_value is None
        assert LatestDayEnergySensor(metrics, device).extra_state_attributes is None
        metrics.data = None
        assert MonthEnergySensor(metrics, device).native_value is None


class TestPriceNumber:
    def test_value_and_unit(self, metrics, device):
        number = PriceNumber(metrics, device, "GBP")
        assert number.native_value == 0.25
        assert number.native_unit_of_measurement == "GBP/kWh"

    def test_value_none_without_data(self, metrics, device):
        metrics.data = None
        assert PriceNumber(metrics, device, "GBP").native_value is None

    async def test_set_value_updates_cloud(self, metrics, device):
        await PriceNumber(metrics, device, "GBP").async_set_native_value(0.31)
        metrics.async_set_price.assert_awaited_once_with(0.31)


class TestSetActiveButton:
    async def test_press(self, account, device):
        hub = MagicMock()
        hub.set_active_device = AsyncMock()
        button = SetActiveButton(account, hub, device)
        await button.async_press()
        account.async_call.assert_awaited_once_with(hub.set_active_device, device.id)


class TestDescribeTimetable:
    def test_weekday_range(self):
        assert describe_timetable(make_timetable()) == "Mon-Fri 23:00-03:00"

    def test_every_day(self):
        tt = make_timetable(weekdays=[1, 2, 3, 4, 5, 6, 7])
        assert describe_timetable(tt).startswith("Every day")

    def test_scattered_days(self):
        tt = make_timetable(weekdays=[1, 3, 6])
        assert describe_timetable(tt).startswith("Mon, Wed, Sat")

    def test_two_days_are_listed(self):
        tt = make_timetable(weekdays=[6, 7])
        assert describe_timetable(tt).startswith("Sat, Sun")

    def test_no_periods(self):
        tt = make_timetable(body=[], feet=[], weekdays=[])
        assert describe_timetable(tt) == "Schedule"


class TestTimetableSwitch:
    def switch(self, account, device):
        hub = MagicMock()
        hub.set_timetable_active = AsyncMock()
        return TimetableSwitch(account, hub, device, "t1"), hub

    def test_state_and_name(self, account, device):
        switch, _ = self.switch(account, device)
        assert switch.is_on is True
        assert switch.name == "Schedule Mon-Fri 23:00-03:00"
        assert switch.available
        assert switch.unique_id == "beurer_cosynight_timetable_t1"

    def test_attributes(self, account, device):
        switch, _ = self.switch(account, device)
        attrs = switch.extra_state_attributes
        assert attrs["timetable_id"] == "t1"
        assert attrs["weekdays"] == ["mon", "tue", "wed", "thu", "fri"]
        assert attrs["body"] == [{"start": "23:00", "end": "03:00", "level": 6}]
        assert attrs["feet"] == [{"start": "23:00", "end": "03:00", "level": 4}]

    def test_unavailable_when_timetable_disappears(self, account, device):
        switch, _ = self.switch(account, device)
        account.data.timetables.clear()
        assert switch.is_on is None
        assert switch.extra_state_attributes is None
        assert switch.name == "Schedule Schedule"
        assert not switch.available

    async def test_turn_on_off(self, account, device):
        switch, hub = self.switch(account, device)
        await switch.async_turn_on()
        await switch.async_turn_off()
        assert account.async_call.await_args_list[0].args == (
            hub.set_timetable_active,
            "t1",
            True,
        )
        assert account.async_call.await_args_list[1].args == (
            hub.set_timetable_active,
            "t1",
            False,
        )


class TestSwitchPlatform:
    def setup_platform(self, mock_hass, account, device):
        mock_hass.data = {
            DOMAIN: {"e1": {"account_coordinator": account, "hub": MagicMock()}}
        }
        entry = MagicMock()
        entry.entry_id = "e1"
        added: list = []
        add = MagicMock(side_effect=lambda ents: added.extend(ents))
        return entry, add, added

    async def test_creates_switch_per_timetable_and_listens(
        self, mock_hass, account, device
    ):
        entry, add, added = self.setup_platform(mock_hass, account, device)
        await switch_setup(mock_hass, entry, add)
        assert [type(e) for e in added] == [TimetableSwitch]
        account.async_add_listener.assert_called_once()
        entry.async_on_unload.assert_called_once()

    async def test_new_timetables_get_switches_and_deleted_ones_are_removed(
        self, mock_hass, account, device
    ):
        entry, add, added = self.setup_platform(mock_hass, account, device)
        registry = MagicMock()
        registry.async_get_entity_id.return_value = "switch.old"
        with patch(
            "custom_components.beurer_cosynight.switch.er.async_get",
            return_value=registry,
        ):
            await switch_setup(mock_hass, entry, add)
            listener = account.async_add_listener.call_args[0][0]

            # A second timetable appears (e.g. created in the app).
            account.data.timetables.append(make_timetable("t2"))
            listener()
            assert len(added) == 2
            listener()  # unchanged -> nothing new
            assert len(added) == 2

            # t1 is deleted elsewhere.
            account.data.timetables.pop(0)
            listener()
            registry.async_get_entity_id.assert_called_once_with(
                "switch", DOMAIN, "beurer_cosynight_timetable_t1"
            )
            registry.async_remove.assert_called_once_with("switch.old")

    async def test_timetable_for_unknown_device_is_skipped(
        self, mock_hass, account, device
    ):
        account.data.timetables[0].device_id = "someone-else"
        entry, add, added = self.setup_platform(mock_hass, account, device)
        await switch_setup(mock_hass, entry, add)
        assert added == []

    async def test_no_data_yet(self, mock_hass, account, device):
        account.data = None
        entry, add, added = self.setup_platform(mock_hass, account, device)
        await switch_setup(mock_hass, entry, add)
        assert added == []


class TestAccountCoordinator:
    def coordinator(self, mock_hass, hub):
        coord = BeurerCosyNightAccountCoordinator.__new__(
            BeurerCosyNightAccountCoordinator
        )
        coord.hass = mock_hass
        coord.hub = hub
        coord.async_refresh = AsyncMock()
        return coord

    async def test_update(self, mock_hass, device):
        hub = AsyncMock(spec=BeurerCosyNight)
        hub.list_devices.return_value = [device]
        hub.list_timetables.return_value = [make_timetable()]
        data = await self.coordinator(mock_hass, hub)._async_update_data()
        assert data.devices == {device.id: device}
        assert [t.id for t in data.timetables] == ["t1"]

    async def test_auth_error(self, mock_hass):
        hub = AsyncMock(spec=BeurerCosyNight)
        hub.list_devices.side_effect = AuthError("x")
        with pytest.raises(ConfigEntryAuthFailed):
            await self.coordinator(mock_hass, hub)._async_update_data()

    async def test_api_error(self, mock_hass, device):
        hub = AsyncMock(spec=BeurerCosyNight)
        hub.list_devices.return_value = [device]
        hub.list_timetables.side_effect = ApiError("x")
        with pytest.raises(UpdateFailed):
            await self.coordinator(mock_hass, hub)._async_update_data()

    async def test_async_call_refreshes_and_returns(self, mock_hass):
        coord = self.coordinator(mock_hass, AsyncMock())
        call = AsyncMock(return_value="ok")
        assert await coord.async_call(call, 1, key=2) == "ok"
        call.assert_awaited_once_with(1, key=2)
        coord.async_refresh.assert_awaited_once()

    @pytest.mark.parametrize(
        ("error", "message"),
        [(AuthError("x"), "Authentication failed"), (ApiError("boom"), "API error")],
    )
    async def test_async_call_maps_errors(self, mock_hass, error, message):
        coord = self.coordinator(mock_hass, AsyncMock())
        with pytest.raises(HomeAssistantError, match=message):
            await coord.async_call(AsyncMock(side_effect=error))
        coord.async_refresh.assert_not_awaited()


class TestMetricsCoordinator:
    def coordinator(self, mock_hass, hub):
        coord = BeurerCosyNightMetricsCoordinator.__new__(
            BeurerCosyNightMetricsCoordinator
        )
        coord.hass = mock_hass
        coord.hub = hub
        coord.device_id = MOCK_DEVICE_ID
        coord.async_refresh = AsyncMock()
        return coord

    async def test_update(self, mock_hass, metrics):
        hub = AsyncMock(spec=BeurerCosyNight)
        hub.get_metrics.return_value = metrics.data
        result = await self.coordinator(mock_hass, hub)._async_update_data()
        assert result is metrics.data
        hub.get_metrics.assert_awaited_once_with(MOCK_DEVICE_ID)

    async def test_update_errors(self, mock_hass):
        hub = AsyncMock(spec=BeurerCosyNight)
        coord = self.coordinator(mock_hass, hub)
        hub.get_metrics.side_effect = AuthError("x")
        with pytest.raises(ConfigEntryAuthFailed):
            await coord._async_update_data()
        hub.get_metrics.side_effect = ApiError("x")
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()

    async def test_set_price(self, mock_hass):
        hub = AsyncMock(spec=BeurerCosyNight)
        coord = self.coordinator(mock_hass, hub)
        await coord.async_set_price(0.3)
        hub.set_price_per_kwh.assert_awaited_once_with(MOCK_DEVICE_ID, 0.3)
        coord.async_refresh.assert_awaited_once()

    @pytest.mark.parametrize(
        ("error", "message"),
        [(AuthError("x"), "Authentication failed"), (ApiError("boom"), "API error")],
    )
    async def test_set_price_errors(self, mock_hass, error, message):
        hub = AsyncMock(spec=BeurerCosyNight)
        hub.set_price_per_kwh.side_effect = error
        coord = self.coordinator(mock_hass, hub)
        with pytest.raises(HomeAssistantError, match=message):
            await coord.async_set_price(0.3)
