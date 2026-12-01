"""Tests for adaptive (idle / heating / after-command) status polling."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol

from custom_components.beurer_cosynight import (
    CONF_IDLE_SCAN_INTERVAL,
    CONF_SCAN_INTERVAL,
    async_setup_entry,
)
from custom_components.beurer_cosynight.beurer_cosynight import (
    BeurerCosyNight,
    Quickstart,
    Status,
)
from custom_components.beurer_cosynight.config_flow import BeurerCosyNightOptionsFlow
from custom_components.beurer_cosynight.const import (
    DEFAULT_IDLE_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from custom_components.beurer_cosynight.coordinator import (
    JITTER,
    BeurerCosyNightCoordinator,
)
from tests.test_init import _patch_extra_coordinators  # noqa: F401 (autouse)
from tests.test_init import _patch_session  # noqa: F401 (autouse)

NOW = 5_000.0


def status(body=0, feet=0, timer=0) -> Status:
    return Status(
        active=True,
        bodySetting=body,
        feetSetting=feet,
        heartbeat=1,
        id="d1",
        name="Pad",
        timer=timer,
    )


def make(hass, active=60, idle=300) -> BeurerCosyNightCoordinator:
    return BeurerCosyNightCoordinator(
        hass,
        AsyncMock(spec=BeurerCosyNight),
        "d1",
        "Pad",
        update_interval=timedelta(seconds=active),
        idle_interval=timedelta(seconds=idle),
    )


@pytest.fixture
def clock():
    state = {"now": NOW}
    with patch(
        "custom_components.beurer_cosynight.coordinator.time.monotonic",
        side_effect=lambda: state["now"],
    ):
        yield state


class TestIntervalChoice:
    def test_idle_device_uses_idle_interval(self, hass):
        coord = make(hass)
        assert coord._next_base_interval(status()) == timedelta(seconds=300)

    @pytest.mark.parametrize(
        "st", [status(body=3), status(feet=1), status(timer=600)], ids=str
    )
    def test_heating_uses_active_interval(self, hass, st):
        assert make(hass)._next_base_interval(st) == timedelta(seconds=60)

    def test_starts_idle_before_first_poll(self, hass):
        assert make(hass).base_interval == timedelta(seconds=300)

    def test_idle_is_never_faster_than_active(self, hass):
        coord = make(hass, active=120, idle=30)
        assert coord.idle_interval == timedelta(seconds=120)

    def test_command_ramp(self, hass, clock):
        coord = make(hass)
        coord.last_command_at = NOW
        heating = status(body=5, timer=100)
        assert coord._next_base_interval(heating) == timedelta(seconds=15)
        clock["now"] = NOW + 59
        assert coord._next_base_interval(heating) == timedelta(seconds=15)
        clock["now"] = NOW + 60
        assert coord._next_base_interval(heating) == timedelta(seconds=30)
        clock["now"] = NOW + 299
        assert coord._next_base_interval(heating) == timedelta(seconds=30)
        clock["now"] = NOW + 300
        assert coord._next_base_interval(heating) == timedelta(seconds=60)

    def test_ramp_also_applies_to_a_stop_command(self, hass, clock):
        """After stopping, confirm quickly, then fall back to idle polling."""
        coord = make(hass)
        coord.last_command_at = NOW
        assert coord._next_base_interval(status()) == timedelta(seconds=15)
        clock["now"] = NOW + 301
        assert coord._next_base_interval(status()) == timedelta(seconds=300)

    def test_ramp_never_slower_than_configured_active_interval(self, hass, clock):
        coord = make(hass, active=30, idle=300)
        coord.last_command_at = NOW
        clock["now"] = NOW + 90
        assert coord._next_base_interval(status(body=1)) == timedelta(seconds=30)
        coord2 = make(hass, active=10 + 5, idle=300)
        coord2.last_command_at = NOW
        assert coord2._next_base_interval(status(body=1)) == timedelta(seconds=15)

    def test_slow_active_interval_caps_the_ramp(self, hass, clock):
        """A user who chose a gentle 10 min poll doesn't get 15 s polling."""
        coord = make(hass, active=600, idle=900)
        coord.last_command_at = NOW
        assert coord._next_base_interval(status(body=1)) == timedelta(seconds=15)
        # ...the ramp is a short, fixed window; afterwards the configured rate rules.
        clock["now"] = NOW + 400
        assert coord._next_base_interval(status(body=1)) == timedelta(seconds=600)


class TestAdaptation:
    async def test_poll_adopts_interval_for_what_it_sees(self, hass):
        coord = make(hass)
        coord.hub.get_status.return_value = status(body=4)
        await coord._async_update_data()
        assert coord.base_interval == timedelta(seconds=60)
        assert timedelta(seconds=54) <= coord.update_interval <= timedelta(seconds=66)

        coord.hub.get_status.return_value = status()
        await coord._async_update_data()
        assert coord.base_interval == timedelta(seconds=300)
        assert coord.update_interval >= timedelta(seconds=300) * (1 - JITTER)

    async def test_failed_poll_keeps_previous_interval(self, hass):
        coord = make(hass)
        coord.hub.get_status.return_value = status(body=4)
        await coord._async_update_data()
        coord.hub.get_status.side_effect = __import__(
            "custom_components.beurer_cosynight.beurer_cosynight", fromlist=["ApiError"]
        ).ApiError("down")
        with pytest.raises(Exception):
            await coord._async_update_data()
        assert coord.base_interval == timedelta(seconds=60)

    async def test_quickstart_starts_the_fast_ramp(self, hass, clock):
        coord = make(hass)
        coord.async_set_updated_data = MagicMock()
        coord.hub.quickstart.return_value = status(body=5, feet=5, timer=3600)
        await coord.execute_quickstart(Quickstart(5, 5, "d1", 3600))
        assert coord.last_command_at == NOW
        assert coord.base_interval == timedelta(seconds=15)
        coord.async_set_updated_data.assert_called_once()

    async def test_stop_returns_to_idle_after_the_ramp(self, hass, clock):
        coord = make(hass)
        coord.async_set_updated_data = MagicMock()
        coord.hub.quickstart.return_value = status()
        await coord.execute_quickstart(Quickstart(0, 0, "d1", 0))
        clock["now"] = NOW + 400
        coord.hub.get_status.return_value = status()
        await coord._async_update_data()
        assert coord.base_interval == timedelta(seconds=300)

    async def test_failed_command_does_not_start_the_ramp(self, hass, clock):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.beurer_cosynight.beurer_cosynight import ApiError

        coord = make(hass)
        coord.hub.quickstart.side_effect = ApiError("nope")
        with pytest.raises(HomeAssistantError):
            await coord.execute_quickstart(Quickstart(1, 1, "d1", 60))
        assert coord.last_command_at is None


class TestOptions:
    @pytest.mark.parametrize(
        ("options", "active", "idle"),
        [
            ({}, 60, 300),
            ({CONF_SCAN_INTERVAL: 45, CONF_IDLE_SCAN_INTERVAL: 900}, 45, 900),
        ],
    )
    async def test_setup_passes_both_intervals(
        self, mock_hass, mock_hub_async, options, active, idle
    ):
        entry = MagicMock()
        entry.data = {"username": "u", "password": "p"}
        entry.options = options
        entry.entry_id = "e"
        with (
            patch(
                "custom_components.beurer_cosynight.BeurerCosyNight",
                return_value=mock_hub_async,
            ),
            patch(
                "custom_components.beurer_cosynight.BeurerCosyNightCoordinator"
            ) as coordinator_cls,
        ):
            coordinator_cls.return_value.async_config_entry_first_refresh = AsyncMock()
            await async_setup_entry(mock_hass, entry)
        kwargs = coordinator_cls.call_args.kwargs
        assert kwargs["update_interval"].total_seconds() == active
        assert kwargs["idle_interval"].total_seconds() == idle

    def test_default_idle_is_five_minutes(self):
        assert DEFAULT_IDLE_SCAN_INTERVAL == 300

    async def test_options_flow_has_both_fields(self):
        flow = BeurerCosyNightOptionsFlow()
        flow.handler = "e"
        flow.hass = MagicMock()
        entry = MagicMock(options={CONF_IDLE_SCAN_INTERVAL: 600})
        with patch.object(
            BeurerCosyNightOptionsFlow, "config_entry", new=entry, create=True
        ):
            schema = (await flow.async_step_init())["data_schema"]
            defaults = schema({})
            assert defaults == {CONF_SCAN_INTERVAL: 60, CONF_IDLE_SCAN_INTERVAL: 600}
            for key in (CONF_SCAN_INTERVAL, CONF_IDLE_SCAN_INTERVAL):
                for bad in (MIN_SCAN_INTERVAL - 1, MAX_SCAN_INTERVAL + 1):
                    with pytest.raises(vol.Invalid):
                        schema({**defaults, key: bad})
            result = await flow.async_step_init(
                {CONF_SCAN_INTERVAL: 90, CONF_IDLE_SCAN_INTERVAL: 600}
            )
            assert result["data"] == {
                CONF_SCAN_INTERVAL: 90,
                CONF_IDLE_SCAN_INTERVAL: 600,
            }
