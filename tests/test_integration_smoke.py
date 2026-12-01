"""End-to-end smoke test against a real Home Assistant instance."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.beurer_cosynight.beurer_cosynight import (
    BeurerCosyNight,
    DayMetric,
    Device,
    DeviceMetrics,
    Status,
    Timetable,
    TimetableSetting,
)
from custom_components.beurer_cosynight.const import DOMAIN

from .conftest import MOCK_DEVICE_ID, MOCK_DEVICE_NAME, MOCK_PASSWORD, MOCK_USERNAME

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def make_hub() -> AsyncMock:
    import datetime

    hub = AsyncMock(spec=BeurerCosyNight)
    hub.list_devices.return_value = [
        Device(
            active=True,
            id=MOCK_DEVICE_ID,
            name=MOCK_DEVICE_NAME,
            requiresUpdate=True,
            deviceFirmware="1.0.0.0",
            availableFirmware="1.1.0.0",
        )
    ]
    hub.get_status.return_value = Status(
        active=True,
        bodySetting=3,
        feetSetting=5,
        heartbeat=1,
        id=MOCK_DEVICE_ID,
        name=MOCK_DEVICE_NAME,
        timer=600,
    )
    hub.list_timetables.return_value = [
        Timetable(
            id="t1",
            device_id=MOCK_DEVICE_ID,
            active=True,
            weekdays=[1, 2, 3, 4, 5],
            body=[TimetableSetting("23:00", "03:00", 6)],
            feet=[TimetableSetting("23:00", "03:00", 4)],
        )
    ]
    hub.get_metrics.return_value = DeviceMetrics(
        days=[
            DayMetric(
                datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc), 2.0, 0.5
            )
        ],
        price_per_kwh=0.25,
    )
    return hub


@pytest.fixture
async def setup(hass):
    hub = make_hub()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"username": MOCK_USERNAME, "password": MOCK_PASSWORD},
        unique_id=MOCK_USERNAME,
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.beurer_cosynight.BeurerCosyNight", return_value=hub),
        patch("custom_components.beurer_cosynight._async_setup_card", AsyncMock()),
        # frontend/http/lovelace are declared dependencies for the bundled
        # card; they are irrelevant here (and `hass_frontend` isn't installed).
        patch(
            "homeassistant.loader.Integration.dependencies",
            new=[],
            create=True,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield hass, hub, entry


async def test_entities_are_created(setup):
    hass, _, _ = setup
    states = {s.entity_id: s for s in hass.states.async_all()}
    expected = {
        "select.my_mattress_pad_body_zone": "3",
        "select.my_mattress_pad_feet_zone": "5",
        "sensor.my_mattress_pad_remaining_time": "600",
        "sensor.my_mattress_pad_firmware": "1.0.0.0",
        "sensor.my_mattress_pad_energy_latest_day": "2.0",
        "sensor.my_mattress_pad_cost_latest_day": "0.5",
        "sensor.my_mattress_pad_energy_this_month": "2.0",
        "sensor.my_mattress_pad_cost_this_month": "0.5",
        "number.my_mattress_pad_electricity_tariff": "0.25",
        "binary_sensor.my_mattress_pad_firmware_update": "on",
        "binary_sensor.my_mattress_pad_active_device": "on",
        "switch.my_mattress_pad_schedule_mon_fri_23_00_03_00": "on",
    }
    for entity_id, value in expected.items():
        assert entity_id in states, f"{entity_id} missing; have {sorted(states)}"
        assert states[entity_id].state == value, entity_id
    assert "button.my_mattress_pad_set_as_active_device" in states
    assert "button.my_mattress_pad_stop" in states


async def test_device_has_firmware(setup):
    hass, _, _ = setup
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, MOCK_DEVICE_ID)})
    assert device is not None
    assert device.sw_version == "1.0.0.0"


async def test_schedule_switch_calls_api(setup):
    hass, hub, _ = setup
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.my_mattress_pad_schedule_mon_fri_23_00_03_00"},
        blocking=True,
    )
    hub.set_timetable_active.assert_awaited_once_with("t1", False)


async def test_tariff_number_calls_api(setup):
    hass, hub, _ = setup
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.my_mattress_pad_electricity_tariff", "value": 0.3},
        blocking=True,
    )
    hub.set_price_per_kwh.assert_awaited_once_with(MOCK_DEVICE_ID, 0.3)


async def test_set_active_button_calls_api(setup):
    hass, hub, _ = setup
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.my_mattress_pad_set_as_active_device"},
        blocking=True,
    )
    hub.set_active_device.assert_awaited_once_with(MOCK_DEVICE_ID)


async def test_set_timetable_service_end_to_end(setup):
    hass, hub, _ = setup
    ha_device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, MOCK_DEVICE_ID)}
    )
    await hass.services.async_call(
        DOMAIN,
        "set_timetable",
        {
            "device_id": ha_device.id,
            "weekdays": ["sat", "sun"],
            "slots": [{"start": "22:00", "end": "07:00", "body": 4, "feet": 2}],
        },
        blocking=True,
    )
    saved = hub.save_timetable.await_args.args[0]
    assert saved.weekdays == [6, 7]
    assert saved.body == [TimetableSetting("22:00", "07:00", 4)]


async def test_delete_timetable_service_end_to_end(setup):
    hass, hub, _ = setup
    entity = er.async_get(hass).async_get(
        "switch.my_mattress_pad_schedule_mon_fri_23_00_03_00"
    )
    assert entity.unique_id == "beurer_cosynight_timetable_t1"
    await hass.services.async_call(
        DOMAIN, "delete_timetable", {"entity_id": entity.entity_id}, blocking=True
    )
    hub.delete_timetable.assert_awaited_once_with("t1")


async def test_deleted_schedule_removes_switch(setup):
    hass, hub, entry = setup
    hub.list_timetables.return_value = []
    coordinator = hass.data[DOMAIN][entry.entry_id]["account_coordinator"]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert (
        registry.async_get("switch.my_mattress_pad_schedule_mon_fri_23_00_03_00")
        is None
    )


async def test_unload_removes_services(setup):
    hass, _, entry = setup
    assert hass.services.has_service(DOMAIN, "set_timetable")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    for service in ("quickstart", "set_timetable", "remove_device"):
        assert not hass.services.has_service(DOMAIN, service)


async def test_poll_interval_option_end_to_end(setup):
    """Default is 60 s; changing the option reloads with the new interval."""
    from datetime import timedelta

    hass, hub, entry = setup
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinators"][MOCK_DEVICE_ID]
    assert coordinator.base_interval == timedelta(seconds=60)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 300}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinators"][MOCK_DEVICE_ID]
    assert coordinator.base_interval == timedelta(seconds=300)
