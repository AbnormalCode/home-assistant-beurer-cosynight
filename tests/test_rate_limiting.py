"""Tests for back-off, Retry-After handling, jitter and the poll-interval option."""

from __future__ import annotations

import datetime
from email.utils import format_datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.beurer_cosynight import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    _async_options_updated,
    async_setup_entry,
)
from custom_components.beurer_cosynight.beurer_cosynight import (
    AiohttpClient,
    ApiError,
    AuthError,
    BeurerCosyNight,
    Quickstart,
    _parse_retry_after,
    _Token,
)
from custom_components.beurer_cosynight.config_flow import BeurerCosyNightOptionsFlow
from custom_components.beurer_cosynight.const import (
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from custom_components.beurer_cosynight.coordinator import (
    JITTER,
    UPDATE_INTERVAL,
    BeurerCosyNightAccountCoordinator,
    BeurerCosyNightCoordinator,
    BeurerCosyNightMetricsCoordinator,
    apply_jitter,
)
from tests.conftest import FakeHttpClient
from tests.test_api_client_async import TOKEN_RESPONSE, VALID_TOKEN
from tests.test_api_client_v2 import _Resp
from tests.test_init import _patch_extra_coordinators  # noqa: F401 (autouse)
from tests.test_init import _patch_session  # noqa: F401 (autouse)

NOW = 1_000.0


def make_hub(responses=None) -> tuple[BeurerCosyNight, FakeHttpClient]:
    client = FakeHttpClient(responses)
    hub = BeurerCosyNight(client, token_path="/dev/null", username="u", password="p")
    hub._token = _Token(**VALID_TOKEN)
    return hub, client


@pytest.fixture
def clock():
    """Controllable time.monotonic for the client."""
    state = {"now": NOW}
    with patch(
        "custom_components.beurer_cosynight.beurer_cosynight.time.monotonic",
        side_effect=lambda: state["now"],
    ):
        yield state


@pytest.fixture
def no_jitter():
    with patch(
        "custom_components.beurer_cosynight.beurer_cosynight.random.uniform",
        return_value=0.0,
    ):
        yield


class TestRetryAfterParsing:
    def test_seconds(self):
        assert _parse_retry_after({"Retry-After": "120"}) == 120

    def test_http_date(self):
        when = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
            seconds=90
        )
        value = _parse_retry_after({"Retry-After": format_datetime(when, usegmt=True)})
        assert 80 <= value <= 90

    def test_capped_at_one_hour(self):
        assert _parse_retry_after({"Retry-After": "999999"}) == 3600

    def test_past_date_is_zero(self):
        assert _parse_retry_after({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}) == 0

    @pytest.mark.parametrize("headers", [None, {}, {"Retry-After": "soon"}])
    def test_missing_or_garbage(self, headers):
        assert _parse_retry_after(headers) is None


class TestAiohttpRetryAfter:
    async def test_429_carries_retry_after(self):
        resp = _Resp(429)
        resp.headers = {"Retry-After": "45"}
        session = MagicMock()
        session.request.return_value = resp
        with pytest.raises(ApiError) as err:
            await AiohttpClient(session).get("http://x")
        assert err.value.status == 429
        assert err.value.retry_after == 45

    async def test_response_without_headers_attribute(self):
        session = MagicMock()
        session.request.return_value = _Resp(503)
        with pytest.raises(ApiError) as err:
            await AiohttpClient(session).get("http://x")
        assert err.value.retry_after is None


@pytest.mark.usefixtures("no_jitter")
class TestBackoff:
    async def test_429_with_retry_after_blocks_polling(self, clock):
        hub, client = make_hub()
        client.add_error(ApiError("HTTP 429", status=429, retry_after=120))
        with pytest.raises(ApiError):
            await hub.get_status("d1")

        clock["now"] += 60
        with pytest.raises(ApiError) as err:
            await hub.get_status("d1")
        assert err.value.status == 429
        assert 55 <= err.value.retry_after <= 60
        assert len(client.requests) == 1  # second call never hit the network

        clock["now"] += 61  # past the 120 s window
        client.add_response(
            {
                "id": "d1",
                "name": "n",
                "active": True,
                "bodySetting": 0,
                "feetSetting": 0,
                "heartbeat": 0,
                "timer": 0,
            }
        )
        assert (await hub.get_status("d1")).id == "d1"
        assert hub._failures == 0

    async def test_5xx_backs_off_exponentially(self, clock):
        hub, client = make_hub()
        waits = []
        for _ in range(7):
            client.add_error(ApiError("HTTP 502", status=502))
            with pytest.raises(ApiError):
                await hub.list_devices()
            waits.append(hub._backoff_remaining())
            clock["now"] += waits[-1] + 0.1
        assert waits == [30, 60, 120, 240, 480, 900, 900]  # capped at 15 minutes

    async def test_other_errors_do_not_back_off(self, clock):
        hub, client = make_hub()
        for status in (400, 404, None):
            client.add_error(ApiError("x", status=status))
            with pytest.raises(ApiError):
                await hub.list_devices()
        assert hub._backoff_remaining() == 0

    async def test_commands_are_never_held_back(self, clock):
        """A stop request must go out even while polling is paused."""
        hub, client = make_hub()
        client.add_error(ApiError("HTTP 429", status=429, retry_after=300))
        with pytest.raises(ApiError):
            await hub.list_devices()

        client.add_response(
            {
                "id": "d1",
                "name": "n",
                "active": False,
                "bodySetting": 0,
                "feetSetting": 0,
                "heartbeat": 0,
                "timer": 0,
            }
        )
        status = await hub.quickstart(Quickstart(0, 0, "d1", 0))
        assert status.bodySetting == 0
        assert len(client.requests) == 2
        # ...and the successful command clears the pause.
        assert hub._backoff_remaining() == 0

    async def test_jitter_extends_the_wait(self, clock):
        hub, client = make_hub()
        client.add_error(ApiError("HTTP 429", status=429, retry_after=100))
        with patch(
            "custom_components.beurer_cosynight.beurer_cosynight.random.uniform",
            return_value=0.1,
        ):
            with pytest.raises(ApiError):
                await hub.list_devices()
        assert hub._backoff_remaining() == pytest.approx(110)

    async def test_token_endpoint_429_pauses_everything_readonly(self, clock):
        client = FakeHttpClient()
        client.add_error(ApiError("HTTP 429", status=429, retry_after=60))
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with pytest.raises(ApiError):
            await hub.authenticate("u", "p")
        assert len(client.requests) == 1  # no retry loop against a 429
        assert hub._backoff_remaining() > 0
        with pytest.raises(ApiError):
            await hub.authenticate("u", "p")
        assert len(client.requests) == 1

    async def test_password_retries_stop_when_backing_off(self, clock):
        client = FakeHttpClient()
        client.add_error(ApiError("HTTP 503", status=503))
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with patch(
            "custom_components.beurer_cosynight.beurer_cosynight.asyncio.sleep"
        ) as sleep:
            with pytest.raises(ApiError):
                await hub._authenticate_with_password_with_retry("u", "p")
        sleep.assert_not_called()
        assert len(client.requests) == 1

    async def test_auth_failures_are_not_retried(self, clock):
        """A rejected password is not retried: it could lock the account."""
        client = FakeHttpClient()
        for _ in range(3):
            client.add_error(AuthError("bad"))
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with patch("custom_components.beurer_cosynight.beurer_cosynight.asyncio.sleep"):
            with pytest.raises(AuthError):
                await hub._authenticate_with_password_with_retry("u", "p")
        assert len(client.requests) == 1

    async def test_successful_token_request_resets_backoff(self, clock):
        client = FakeHttpClient([TOKEN_RESPONSE])
        hub = BeurerCosyNight(client, token_path="/dev/null")
        hub._failures = 3
        await hub._authenticate_with_password("u", "p")
        assert hub._failures == 0


class TestJitter:
    def test_apply_jitter_stays_within_bounds(self):
        coord = MagicMock()
        base = datetime.timedelta(seconds=60)
        seen = set()
        for _ in range(200):
            apply_jitter(coord, base)
            seen.add(coord.update_interval)
            assert base * (1 - JITTER) <= coord.update_interval <= base * (1 + JITTER)
        assert len(seen) > 20  # actually random

    def test_apply_jitter_without_base_is_a_noop(self):
        coord = MagicMock(update_interval="untouched")
        apply_jitter(coord, None)
        assert coord.update_interval == "untouched"

    @pytest.mark.parametrize(
        ("cls", "extra"),
        [
            (BeurerCosyNightCoordinator, {}),
            (BeurerCosyNightAccountCoordinator, {}),
            (BeurerCosyNightMetricsCoordinator, {"device_id": "d"}),
        ],
    )
    async def test_every_poll_reschedules_with_jitter(self, mock_hass, cls, extra):
        coord = cls.__new__(cls)
        coord.hass = mock_hass
        coord.base_interval = datetime.timedelta(minutes=10)
        coord.update_interval = coord.base_interval
        coord.hub = AsyncMock()
        for key, value in extra.items():
            setattr(coord, key, value)
        coord.device_id = "d"
        try:
            await coord._async_update_data()
        except Exception:  # noqa: BLE001 - only the interval matters here
            pass
        assert coord.update_interval != coord.base_interval
        assert (
            coord.base_interval * (1 - JITTER)
            <= coord.update_interval
            <= coord.base_interval * (1 + JITTER)
        )


class TestPollIntervalOption:
    def test_default_is_60_seconds(self):
        assert DEFAULT_SCAN_INTERVAL == 60
        assert UPDATE_INTERVAL.total_seconds() == 60

    @pytest.mark.parametrize(
        ("options", "expected"),
        [({}, 60), ({CONF_SCAN_INTERVAL: 120}, 120)],
    )
    async def test_setup_uses_option(
        self, mock_hass, mock_hub_async, options, expected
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
        interval = coordinator_cls.call_args.kwargs["update_interval"]
        assert interval.total_seconds() == expected
        entry.add_update_listener.assert_called_once_with(_async_options_updated)

    async def test_changing_options_reloads_entry(self, mock_hass):
        mock_hass.config_entries.async_reload = AsyncMock()
        entry = MagicMock(entry_id="e")
        await _async_options_updated(mock_hass, entry)
        mock_hass.config_entries.async_reload.assert_awaited_once_with("e")


class TestOptionsFlow:
    def flow(self, options):
        flow = BeurerCosyNightOptionsFlow()
        flow.handler = "e"
        flow.hass = MagicMock()
        entry = MagicMock(options=options)
        with patch.object(
            BeurerCosyNightOptionsFlow,
            "config_entry",
            new=entry,
            create=True,
        ):
            yield flow

    async def test_shows_form_with_default(self):
        for flow in self.flow({}):
            result = await flow.async_step_init()
            assert result["type"] == FlowResultType.FORM
            schema = result["data_schema"]
            assert schema({})[CONF_SCAN_INTERVAL] == 60

    async def test_shows_current_value(self):
        for flow in self.flow({CONF_SCAN_INTERVAL: 300}):
            result = await flow.async_step_init()
            assert result["data_schema"]({})[CONF_SCAN_INTERVAL] == 300

    async def test_saves_value(self):
        for flow in self.flow({}):
            result = await flow.async_step_init({CONF_SCAN_INTERVAL: 90})
            assert result["type"] == FlowResultType.CREATE_ENTRY
            assert result["data"] == {CONF_SCAN_INTERVAL: 90}

    async def test_range_is_enforced(self):
        import voluptuous as vol

        for flow in self.flow({}):
            schema = (await flow.async_step_init())["data_schema"]
            for bad in (MIN_SCAN_INTERVAL - 1, MAX_SCAN_INTERVAL + 1):
                with pytest.raises(vol.Invalid):
                    schema({CONF_SCAN_INTERVAL: bad})
            assert schema({CONF_SCAN_INTERVAL: MIN_SCAN_INTERVAL})
