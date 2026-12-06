"""Beurer CosyNight integration."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import timedelta
from pathlib import Path

import voluptuous as vol

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STARTED,
    Platform,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .beurer_cosynight import (
    WEEKDAYS,
    AiohttpClient,
    ApiError,
    AuthError,
    forget_login_state,
    BeurerCosyNight,
    Quickstart,
    Timetable,
    TimetableSetting,
)
from .const import (
    CONF_IDLE_SCAN_INTERVAL,
    CONF_SCAN_INTERVAL,
    DEFAULT_IDLE_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SECONDS_PER_MINUTE,
    SERVICE_DELETE_TIMETABLE,
    SERVICE_QUICKSTART,
    SERVICE_REMOVE_DEVICE,
    SERVICE_RENAME_DEVICE,
    SERVICE_SET_ACTIVE_DEVICE,
    SERVICE_SET_ALL_TIMETABLES_ACTIVE,
    SERVICE_SET_TIMETABLE,
    TIMER_DEFAULT_MINUTES,
    TIMER_MAX_MINUTES,
    TIMER_MIN_MINUTES,
    TIMETABLE_UNIQUE_ID_PREFIX,
)
from .coordinator import (
    BeurerCosyNightAccountCoordinator,
    BeurerCosyNightCoordinator,
    BeurerCosyNightMetricsCoordinator,
)
from .helpers import token_path_for
from .number import TimerNumber

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.CALENDAR,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]

SERVICES = (
    SERVICE_QUICKSTART,
    SERVICE_SET_TIMETABLE,
    SERVICE_DELETE_TIMETABLE,
    SERVICE_SET_ALL_TIMETABLES_ACTIVE,
    SERVICE_RENAME_DEVICE,
    SERVICE_SET_ACTIVE_DEVICE,
    SERVICE_REMOVE_DEVICE,
)

CARD_NAME = "beurer-cosynight-card"
CARD_URL = f"/{CARD_NAME}.js"
CARD_URL_ALIAS = f"/{DOMAIN}/{CARD_NAME}.js"
# Card bookkeeping lives outside hass.data[DOMAIN] so that entry teardown can
# keep treating that dict as "one key per config entry".
CARD_DATA_KEY = f"{DOMAIN}_card"
STATIC_REGISTERED_KEY = "static_registered"
STARTUP_LISTENER_KEY = "startup_listener"
LOVELACE_RETRY_MAX = 5
LOVELACE_RETRY_DELAY = 2

def _hhmm(value: object) -> str:
    """Validate a time of day and return it as ``HH:MM``."""
    return cv.time(value).strftime("%H:%M")


_LEVEL = vol.All(vol.Coerce(int), vol.Range(min=0, max=9))

TIMETABLE_SLOT_SCHEMA = vol.Schema(
    {
        vol.Required("start"): _hhmm,
        vol.Required("end"): _hhmm,
        vol.Required("body"): _LEVEL,
        vol.Required("feet"): _LEVEL,
    }
)

SET_TIMETABLE_SCHEMA = vol.Schema(
    {
        vol.Optional("device_id"): str,
        vol.Optional("entity_id"): cv.entity_id,
        vol.Required("weekdays"): vol.All(
            cv.ensure_list, [vol.In(WEEKDAYS)], vol.Length(min=1)
        ),
        vol.Required("slots"): vol.All(
            cv.ensure_list, [TIMETABLE_SLOT_SCHEMA], vol.Length(min=1)
        ),
        vol.Optional("active"): cv.boolean,
    }
)

DELETE_TIMETABLE_SCHEMA = vol.Schema({vol.Required("entity_id"): cv.entity_id})

SET_ALL_TIMETABLES_SCHEMA = vol.Schema(
    {vol.Optional("device_id"): str, vol.Required("active"): cv.boolean}
)

RENAME_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): str,
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=100)),
    }
)

DEVICE_ONLY_SCHEMA = vol.Schema({vol.Required("device_id"): str})

QUICKSTART_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): str,
        vol.Required("body"): vol.All(vol.Coerce(int), vol.Range(min=0, max=9)),
        vol.Required("feet"): vol.All(vol.Coerce(int), vol.Range(min=0, max=9)),
        vol.Optional("timer"): vol.All(
            vol.Coerce(int),
            vol.Range(min=TIMER_MIN_MINUTES, max=TIMER_MAX_MINUTES),
        ),
    }
)


def _card_file_info(frontend_file: Path) -> tuple[bool, int]:
    """Return whether the card file exists and its mtime (blocking)."""
    try:
        return True, int(os.path.getmtime(frontend_file))
    except OSError:
        return False, 0


async def _async_register_lovelace_resource(
    hass: HomeAssistant, resource_url: str, retry_count: int = 0
) -> None:
    """Register the card URL as a Lovelace resource (storage mode)."""
    lovelace_data = hass.data.get("lovelace")
    if lovelace_data is None:
        if retry_count < LOVELACE_RETRY_MAX:
            await asyncio.sleep(LOVELACE_RETRY_DELAY)
            return await _async_register_lovelace_resource(
                hass, resource_url, retry_count + 1
            )
        _LOGGER.warning("Could not auto-register card: Lovelace not initialized")
        return

    resources = getattr(lovelace_data, "resources", None)
    if resources is None and hasattr(lovelace_data, "get"):
        resources = lovelace_data.get("resources")

    if resources is None:
        # YAML mode dashboards require the resource in configuration.yaml.
        _LOGGER.warning(
            "Could not auto-register card resource: Lovelace resources unavailable"
        )
        return

    if not hasattr(resources, "async_create_item") or not hasattr(
        resources, "async_items"
    ):
        _LOGGER.warning(
            "Could not auto-register card resource: Lovelace resources API unavailable"
        )
        return

    # Ensure the storage collection is loaded before inspecting existing items.
    if hasattr(resources, "async_get_info"):
        await resources.async_get_info()

    existing_resource = None
    for item in resources.async_items():
        url = item.get("url", "")
        if isinstance(url, str) and url.startswith(CARD_URL):
            existing_resource = item
            break

    if existing_resource:
        if existing_resource.get("url") != resource_url:
            await resources.async_update_item(
                existing_resource["id"],
                {"url": resource_url, "res_type": "module"},
            )
            _LOGGER.info("Updated Beurer card Lovelace resource: %s", resource_url)
        return

    await resources.async_create_item({"url": resource_url, "res_type": "module"})
    _LOGGER.info("Added Beurer card Lovelace resource: %s", resource_url)


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the bundled card and register it as a Lovelace resource."""
    card_data = hass.data.setdefault(CARD_DATA_KEY, {})
    frontend_file = Path(__file__).parent / "frontend" / f"{CARD_NAME}.js"

    exists, cache_bust = await hass.async_add_executor_job(
        _card_file_info, frontend_file
    )
    if not exists:
        _LOGGER.error("Card frontend file missing: %s", frontend_file)
        return

    if not card_data.get(STATIC_REGISTERED_KEY):
        try:
            await hass.http.async_register_static_paths(
                [
                    StaticPathConfig(
                        CARD_URL, str(frontend_file), cache_headers=False
                    ),
                    StaticPathConfig(
                        CARD_URL_ALIAS, str(frontend_file), cache_headers=False
                    ),
                ]
            )
        except RuntimeError:
            # Already registered on reload.
            pass
        card_data[STATIC_REGISTERED_KEY] = True

    await _async_register_lovelace_resource(hass, f"{CARD_URL}?v={cache_bust}")


async def _async_setup_card(hass: HomeAssistant) -> None:
    """Register the card now, or once Home Assistant has started."""
    try:
        if hass.is_running:
            await _async_register_card(hass)
            return

        card_data = hass.data.setdefault(CARD_DATA_KEY, {})
        if card_data.get(STARTUP_LISTENER_KEY) is None:

            async def _register_when_started(_event=None) -> None:
                await _async_register_card(hass)

            card_data[STARTUP_LISTENER_KEY] = hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, _register_when_started
            )
    except Exception:  # noqa: BLE001 - the card must never block integration setup
        _LOGGER.exception("Could not register the Beurer CosyNight card")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the integration (card registration only)."""
    await _async_setup_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Beurer CosyNight from a config entry."""
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    token_path = token_path_for(hass, entry.entry_id)

    session = async_get_clientsession(hass)
    client = AiohttpClient(session)
    hub = BeurerCosyNight(
        client,
        token_path=token_path,
        username=username,
        password=password,
        time_zone=dt_util.get_time_zone(hass.config.time_zone),
    )

    try:
        await hub.authenticate(username, password)
        devices = await hub.list_devices()
    except AuthError as err:
        raise ConfigEntryAuthFailed("Invalid credentials") from err
    except ApiError as err:
        raise ConfigEntryNotReady(f"Error communicating with API: {err}") from err

    if not devices:
        _LOGGER.warning("No Beurer CosyNight devices found")

    poll_interval = timedelta(
        seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )
    idle_interval = timedelta(
        seconds=entry.options.get(CONF_IDLE_SCAN_INTERVAL, DEFAULT_IDLE_SCAN_INTERVAL)
    )
    coordinators: dict[str, BeurerCosyNightCoordinator] = {}
    for device in devices:
        coordinator = BeurerCosyNightCoordinator(
            hass,
            hub,
            device.id,
            device.name,
            update_interval=poll_interval,
            idle_interval=idle_interval,
        )
        await coordinator.async_config_entry_first_refresh()
        coordinators[device.id] = coordinator

    timers: dict[str, TimerNumber] = {}
    for device in devices:
        timers[device.id] = TimerNumber(device)

    # Slower-moving data (timetables, firmware, statistics). Failures here must
    # not stop heating control from working, so use a non-raising first refresh.
    account_coordinator = BeurerCosyNightAccountCoordinator(hass, hub)
    await account_coordinator.async_refresh()
    metrics_coordinators: dict[str, BeurerCosyNightMetricsCoordinator] = {}
    for device in devices:
        metrics = BeurerCosyNightMetricsCoordinator(hass, hub, device.id, device.name)
        await metrics.async_refresh()
        metrics_coordinators[device.id] = metrics

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "hub": hub,
        "devices": devices,
        "coordinators": coordinators,
        "timers": timers,
        "account_coordinator": account_coordinator,
        "metrics_coordinators": metrics_coordinators,
    }

    await _async_setup_card(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _async_register_services(hass)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry so a changed poll interval takes effect."""
    await hass.config_entries.async_reload(entry.entry_id)


def _beurer_device_id(hass: HomeAssistant, registry_id: str) -> str:
    """Map a Home Assistant device registry id to the Beurer device id."""
    device_entry = dr.async_get(hass).async_get(registry_id)
    if device_entry is None:
        raise HomeAssistantError(f"Device {registry_id} not found")
    for identifier in device_entry.identifiers:
        if identifier[0] == DOMAIN:
            return identifier[1]
    raise HomeAssistantError(f"Device {registry_id} is not a Beurer CosyNight device")


def _entry_for_device(hass: HomeAssistant, beurer_device_id: str) -> tuple[str, dict]:
    """Return ``(entry_id, entry_data)`` for the entry that owns a device."""
    for entry_id, entry_data in hass.data.get(DOMAIN, {}).items():
        if beurer_device_id in entry_data["coordinators"]:
            return entry_id, entry_data
    raise HomeAssistantError(f"No coordinator for device {beurer_device_id}")


def _timetable_id_for_entity(hass: HomeAssistant, entity_id: str) -> str:
    """Return the timetable id behind a timetable switch entity."""
    entity = er.async_get(hass).async_get(entity_id)
    if (
        entity is None
        or entity.platform != DOMAIN
        or not (entity.unique_id or "").startswith(TIMETABLE_UNIQUE_ID_PREFIX)
    ):
        raise HomeAssistantError(f"{entity_id} is not a Beurer CosyNight schedule")
    return entity.unique_id[len(TIMETABLE_UNIQUE_ID_PREFIX) :]


def _entry_for_timetable(hass: HomeAssistant, timetable_id: str) -> tuple[str, dict]:
    for entry_id, entry_data in hass.data.get(DOMAIN, {}).items():
        data = entry_data["account_coordinator"].data
        if data and any(t.id == timetable_id for t in data.timetables):
            return entry_id, entry_data
    raise HomeAssistantError(f"Schedule {timetable_id} no longer exists")


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the integration's services (once, shared by all entries)."""

    async def handle_quickstart(call: ServiceCall) -> None:
        """Handle the quickstart service call."""
        beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
        _, entry_data = _entry_for_device(hass, beurer_device_id)
        coordinator = entry_data["coordinators"][beurer_device_id]
        timer_entity: TimerNumber | None = entry_data["timers"].get(beurer_device_id)

        if "timer" in call.data:
            timespan = call.data["timer"] * SECONDS_PER_MINUTE
        elif timer_entity is not None:
            timespan = timer_entity.timespan_seconds
        else:
            timespan = TIMER_DEFAULT_MINUTES * SECONDS_PER_MINUTE

        qs = Quickstart(
            bodySetting=call.data["body"],
            feetSetting=call.data["feet"],
            id=beurer_device_id,
            timespan=timespan,
        )
        await coordinator.execute_quickstart(qs)

    async def handle_set_timetable(call: ServiceCall) -> None:
        """Create a timetable, or replace the one behind a schedule switch."""
        timetable_id: str | None = None
        if "entity_id" in call.data:
            timetable_id = _timetable_id_for_entity(hass, call.data["entity_id"])
            _, entry_data = _entry_for_timetable(hass, timetable_id)
            existing = next(
                t
                for t in entry_data["account_coordinator"].data.timetables
                if t.id == timetable_id
            )
            beurer_device_id = existing.device_id
        elif "device_id" in call.data:
            beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
            _, entry_data = _entry_for_device(hass, beurer_device_id)
        else:
            raise HomeAssistantError("Provide either device_id or entity_id")

        account: BeurerCosyNightAccountCoordinator = entry_data["account_coordinator"]
        hub: BeurerCosyNight = entry_data["hub"]
        known_ids = {t.id for t in (account.data.timetables if account.data else [])}

        timetable = Timetable(
            id=timetable_id,
            device_id=beurer_device_id,
            active=call.data.get("active", True),
            weekdays=[WEEKDAYS.index(day) + 1 for day in call.data["weekdays"]],
            body=[
                TimetableSetting(s["start"], s["end"], s["body"])
                for s in call.data["slots"]
            ],
            feet=[
                TimetableSetting(s["start"], s["end"], s["feet"])
                for s in call.data["slots"]
            ],
        )
        try:
            await account.async_call(hub.save_timetable, timetable)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

        if "active" not in call.data:
            return
        if timetable_id is None:
            created = [
                t.id
                for t in (account.data.timetables if account.data else [])
                if t.id not in known_ids
            ]
            timetable_id = created[0] if created else None
        if timetable_id is not None:
            await account.async_call(
                hub.set_timetable_active, timetable_id, call.data["active"]
            )

    async def handle_delete_timetable(call: ServiceCall) -> None:
        timetable_id = _timetable_id_for_entity(hass, call.data["entity_id"])
        _, entry_data = _entry_for_timetable(hass, timetable_id)
        await entry_data["account_coordinator"].async_call(
            entry_data["hub"].delete_timetable, timetable_id
        )

    async def handle_set_all_timetables_active(call: ServiceCall) -> None:
        if "device_id" in call.data:
            beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
            targets = [_entry_for_device(hass, beurer_device_id)[1]]
        else:
            targets = list(hass.data.get(DOMAIN, {}).values())
        for entry_data in targets:
            await entry_data["account_coordinator"].async_call(
                entry_data["hub"].set_all_timetables_active, call.data["active"]
            )

    async def handle_rename_device(call: ServiceCall) -> None:
        beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
        entry_id, entry_data = _entry_for_device(hass, beurer_device_id)
        await entry_data["account_coordinator"].async_call(
            entry_data["hub"].rename_device, beurer_device_id, call.data["name"]
        )
        # Device names are captured when entities are created.
        hass.config_entries.async_schedule_reload(entry_id)

    async def handle_set_active_device(call: ServiceCall) -> None:
        beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
        _, entry_data = _entry_for_device(hass, beurer_device_id)
        await entry_data["account_coordinator"].async_call(
            entry_data["hub"].set_active_device, beurer_device_id
        )

    async def handle_remove_device(call: ServiceCall) -> None:
        beurer_device_id = _beurer_device_id(hass, call.data["device_id"])
        entry_id, entry_data = _entry_for_device(hass, beurer_device_id)
        await entry_data["account_coordinator"].async_call(
            entry_data["hub"].remove_device, beurer_device_id
        )
        dr.async_get(hass).async_remove_device(call.data["device_id"])
        hass.config_entries.async_schedule_reload(entry_id)

    handlers = {
        SERVICE_QUICKSTART: (handle_quickstart, QUICKSTART_SCHEMA),
        SERVICE_SET_TIMETABLE: (handle_set_timetable, SET_TIMETABLE_SCHEMA),
        SERVICE_DELETE_TIMETABLE: (handle_delete_timetable, DELETE_TIMETABLE_SCHEMA),
        SERVICE_SET_ALL_TIMETABLES_ACTIVE: (
            handle_set_all_timetables_active,
            SET_ALL_TIMETABLES_SCHEMA,
        ),
        SERVICE_RENAME_DEVICE: (handle_rename_device, RENAME_DEVICE_SCHEMA),
        SERVICE_SET_ACTIVE_DEVICE: (handle_set_active_device, DEVICE_ONLY_SCHEMA),
        SERVICE_REMOVE_DEVICE: (handle_remove_device, DEVICE_ONLY_SCHEMA),
    }
    for name, (handler, schema) in handlers.items():
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler, schema=schema)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the entry's stored login state when the entry is removed."""
    await hass.async_add_executor_job(
        forget_login_state, token_path_for(hass, entry.entry_id)
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            for service in SERVICES:
                hass.services.async_remove(DOMAIN, service)

            card_data = hass.data.get(CARD_DATA_KEY, {})
            unsub = card_data.pop(STARTUP_LISTENER_KEY, None)
            if callable(unsub):
                unsub()
        return True
    return False
