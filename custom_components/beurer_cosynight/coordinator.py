"""DataUpdateCoordinator for Beurer CosyNight integration."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import random
import time
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    COMMAND_FAST_INTERVAL,
    COMMAND_FAST_WINDOW,
    COMMAND_MEDIUM_INTERVAL,
    COMMAND_MEDIUM_WINDOW,
    DEFAULT_IDLE_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
)
from .beurer_cosynight import (
    ApiError,
    AuthError,
    BeurerCosyNight,
    Device,
    DeviceMetrics,
    Quickstart,
    Status,
    Timetable,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=DEFAULT_SCAN_INTERVAL)
IDLE_UPDATE_INTERVAL = timedelta(seconds=DEFAULT_IDLE_SCAN_INTERVAL)
# Each poll is scheduled this fraction earlier/later at random so that many
# installs (and the coordinators of one install) don't hit the API in lockstep.
JITTER = 0.1
ACCOUNT_UPDATE_INTERVAL = timedelta(minutes=5)
METRICS_UPDATE_INTERVAL = timedelta(minutes=30)


def apply_jitter(coordinator: DataUpdateCoordinator, base: timedelta | None) -> None:
    """Randomise the delay before the next scheduled refresh by +/-JITTER."""
    if base is None:
        return
    coordinator.update_interval = base * (1 + random.uniform(-JITTER, JITTER))


class BeurerCosyNightCoordinator(DataUpdateCoordinator[Status]):
    """Coordinator to fetch device status from Beurer CosyNight API."""

    # Defaults, overridden per instance in __init__.
    active_interval: timedelta = UPDATE_INTERVAL
    idle_interval: timedelta = IDLE_UPDATE_INTERVAL
    base_interval: timedelta = IDLE_UPDATE_INTERVAL
    last_command_at: float | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        hub: BeurerCosyNight,
        device_id: str,
        device_name: str,
        update_interval: timedelta = UPDATE_INTERVAL,
        idle_interval: timedelta = IDLE_UPDATE_INTERVAL,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"Beurer CosyNight {device_name}",
            update_interval=update_interval,
        )
        self.hub = hub
        self.device_id = device_id
        self.active_interval = update_interval
        # Idle polling is never faster than active polling.
        self.idle_interval = max(idle_interval, update_interval)
        self.base_interval = self.idle_interval
        self.last_command_at = None
        self.quickstart_lock = asyncio.Lock()

    async def execute_quickstart(self, quickstart: Quickstart) -> None:
        """Execute a quickstart command with lock, error handling, and state update.

        Acquires the quickstart lock, sends the command to the API,
        maps API errors to HomeAssistantError, and updates the
        coordinator data from the response.

        Callers that need to read coordinator data atomically with the
        API call (e.g. zone entities reading the other zone's current
        value) should use ``execute_quickstart_unlocked`` inside their
        own ``async with self.quickstart_lock`` block instead.

        Args:
            quickstart: The quickstart command to send.

        Raises:
            HomeAssistantError: On authentication or API failure.
        """
        async with self.quickstart_lock:
            await self.execute_quickstart_unlocked(quickstart)

    async def execute_quickstart_unlocked(self, quickstart: Quickstart) -> None:
        """Execute a quickstart command without acquiring the lock.

        The caller must hold ``quickstart_lock`` before calling this
        method. Use ``execute_quickstart`` for the common case where
        the lock is not already held.

        Args:
            quickstart: The quickstart command to send.

        Raises:
            HomeAssistantError: On authentication or API failure.
        """
        try:
            status = await self.hub.quickstart(quickstart)
        except AuthError as err:
            raise HomeAssistantError("Authentication failed") from err
        except ApiError as err:
            raise HomeAssistantError(f"API error: {err}") from err
        self.last_command_at = time.monotonic()
        self.adapt_interval(status)
        self.async_set_updated_data(status)

    @staticmethod
    def is_heating(status: Status) -> bool:
        """Whether the device is heating (a zone is on or a timer is running)."""
        return bool(status.bodySetting or status.feetSetting or status.timer)

    def _next_base_interval(self, status: Status) -> timedelta:
        """Choose how long to wait before the next poll.

        Idle devices are polled rarely. While heating, or just after a command
        from Home Assistant, polling is quicker: 15 s for the first minute
        after a command, then 30 s until five minutes have passed, then the
        normal active interval. The quick steps never exceed the active
        interval the user configured.
        """
        if self.last_command_at is not None:
            since = time.monotonic() - self.last_command_at
            if since < COMMAND_FAST_WINDOW:
                return min(
                    self.active_interval, timedelta(seconds=COMMAND_FAST_INTERVAL)
                )
            if since < COMMAND_MEDIUM_WINDOW:
                return min(
                    self.active_interval, timedelta(seconds=COMMAND_MEDIUM_INTERVAL)
                )
        if self.is_heating(status):
            return self.active_interval
        return self.idle_interval

    def adapt_interval(self, status: Status) -> None:
        """Pick (and jitter) the delay before the next scheduled poll."""
        self.base_interval = self._next_base_interval(status)
        apply_jitter(self, self.base_interval)

    async def _async_update_data(self) -> Status:
        """Fetch device status from API."""
        apply_jitter(self, getattr(self, "base_interval", None))
        try:
            status = await self.hub.get_status(self.device_id)
        except AuthError as err:
            raise ConfigEntryAuthFailed("Authentication failed during polling") from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        self.adapt_interval(status)
        return status


@dataclasses.dataclass
class AccountData:
    """Account-wide data that changes slowly: devices and their timetables."""

    devices: dict[str, Device]
    timetables: list[Timetable]


class BeurerCosyNightAccountCoordinator(DataUpdateCoordinator[AccountData]):
    """Coordinator for the device list (firmware info) and timetables."""

    def __init__(self, hass: HomeAssistant, hub: BeurerCosyNight) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="Beurer CosyNight account",
            update_interval=ACCOUNT_UPDATE_INTERVAL,
        )
        self.hub = hub
        self.base_interval = ACCOUNT_UPDATE_INTERVAL

    async def _async_update_data(self) -> AccountData:
        apply_jitter(self, getattr(self, "base_interval", None))
        try:
            devices = await self.hub.list_devices()
            timetables = await self.hub.list_timetables()
        except AuthError as err:
            raise ConfigEntryAuthFailed("Authentication failed during polling") from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        return AccountData(
            devices={device.id: device for device in devices},
            timetables=timetables,
        )

    async def async_call(self, func, *args, **kwargs):
        """Run a write call against the API, then refresh the account data.

        Raises:
            HomeAssistantError: On authentication or API failure.
        """
        try:
            result = await func(*args, **kwargs)
        except AuthError as err:
            raise HomeAssistantError("Authentication failed") from err
        except ApiError as err:
            raise HomeAssistantError(f"API error: {err}") from err
        await self.async_refresh()
        return result


class BeurerCosyNightMetricsCoordinator(DataUpdateCoordinator[DeviceMetrics]):
    """Coordinator for a device's energy statistics and tariff."""

    def __init__(
        self,
        hass: HomeAssistant,
        hub: BeurerCosyNight,
        device_id: str,
        device_name: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"Beurer CosyNight {device_name} statistics",
            update_interval=METRICS_UPDATE_INTERVAL,
        )
        self.hub = hub
        self.device_id = device_id
        self.base_interval = METRICS_UPDATE_INTERVAL

    async def _async_update_data(self) -> DeviceMetrics:
        apply_jitter(self, getattr(self, "base_interval", None))
        try:
            return await self.hub.get_metrics(self.device_id)
        except AuthError as err:
            raise ConfigEntryAuthFailed("Authentication failed during polling") from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

    async def async_set_price(self, price: float) -> None:
        """Set the electricity tariff and refresh the statistics.

        Raises:
            HomeAssistantError: On authentication or API failure.
        """
        try:
            await self.hub.set_price_per_kwh(self.device_id, price)
        except AuthError as err:
            raise HomeAssistantError("Authentication failed") from err
        except ApiError as err:
            raise HomeAssistantError(f"API error: {err}") from err
        await self.async_refresh()
