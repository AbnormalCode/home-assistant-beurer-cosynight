"""Tests for the CosyNight 1.8 backend (SSO + /api/v2) client features."""

from __future__ import annotations

import datetime
import json
from unittest.mock import MagicMock

import pytest

from custom_components.beurer_cosynight.beurer_cosynight import (
    AiohttpClient,
    ApiError,
    AuthError,
    BeurerCosyNight,
    Timetable,
    TimetableSetting,
    _Token,
    format_api_time,
    parse_api_time,
)
from tests.conftest import FakeHttpClient
from tests.test_api_client_async import TOKEN_RESPONSE, VALID_TOKEN

API = "https://cosynight.connect.beurer.com"
SSO = "https://sso.connect.beurer.com"


def make_hub(responses=None, **kwargs) -> tuple[BeurerCosyNight, FakeHttpClient]:
    client = FakeHttpClient(responses)
    hub = BeurerCosyNight(client, token_path="/dev/null", **kwargs)
    hub._token = _Token(**VALID_TOKEN)
    return hub, client


class TestTimeHelpers:
    @pytest.mark.parametrize(
        ("api", "clock"),
        [
            ("PT23H30M", "23:30"),
            ("PT7H", "07:00"),
            ("PT45M", "00:45"),
            ("PT0S", "00:00"),
            ("P1DT1H", "01:00"),
        ],
    )
    def test_parse(self, api, clock):
        assert parse_api_time(api) == clock

    @pytest.mark.parametrize(
        ("clock", "api"),
        [
            ("23:30", "PT23H30M"),
            ("07:00", "PT7H"),
            ("00:45", "PT45M"),
            ("00:00", "PT0S"),
            ("6:05", "PT6H5M"),
            ("22:00:00", "PT22H"),
        ],
    )
    def test_format(self, clock, api):
        assert format_api_time(clock) == api

    @pytest.mark.parametrize("bad", ["24:00", "12:60", "noon", ""])
    def test_format_rejects_bad_input(self, bad):
        with pytest.raises(ValueError):
            format_api_time(bad)

    def test_parse_rejects_garbage(self):
        with pytest.raises(ValueError):
            parse_api_time("tomorrow")


class TestAuth:
    async def test_token_request_matches_app(self, tmp_path):
        client = FakeHttpClient([TOKEN_RESPONSE])
        hub = BeurerCosyNight(client, token_path=str(tmp_path / "t"))
        await hub.authenticate("me@example.com", "pw")
        _, url, kwargs = client.requests[0]
        assert url == f"{SSO}/connect/token"
        assert kwargs["data"] == {
            "grant_type": "password",
            "username": "me@example.com",
            "password": "pw",
            "client_id": "beurersso",
            "client_secret": "xm(n%TJe:~6s#5Sw",
            "scope": "sso offline_access cosynight",
            "version": "2",
        }

    async def test_refresh_request_does_not_send_password(self):
        client = FakeHttpClient([TOKEN_RESPONSE])
        hub = BeurerCosyNight(client, token_path="/dev/null")
        hub._token = _Token(**{**VALID_TOKEN, "issued_at": 0.0, "expires_in": 10})
        await hub._refresh_token()
        data = client.requests[0][2]["data"]
        assert data["grant_type"] == "refresh_token"
        assert "password" not in data
        assert data["refresh_token"] == VALID_TOKEN["refresh_token"]

    async def test_bad_credentials_http_400_is_auth_error(self):
        client = FakeHttpClient()
        client.add_error(
            ApiError("HTTP 400: invalid_grant", status=400, error="invalid_grant")
        )
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with pytest.raises(AuthError):
            await hub.authenticate("u", "wrong")

    async def test_other_http_400_is_not_auth_error(self):
        """invalid_client and friends say nothing about the user's password."""
        client = FakeHttpClient()
        client.add_error(
            ApiError("HTTP 400: invalid_client", status=400, error="invalid_client")
        )
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with pytest.raises(ApiError) as excinfo:
            await hub.authenticate("u", "pw")
        assert not isinstance(excinfo.value, AuthError)
        assert hub._rejection is None

    async def test_server_error_is_not_auth_error(self):
        client = FakeHttpClient()
        client.add_error(ApiError("HTTP 500", status=500))
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with pytest.raises(ApiError) as err:
            await hub.authenticate("u", "p")
        assert not isinstance(err.value, AuthError)

    async def test_malformed_token_response_is_api_error(self):
        client = FakeHttpClient([{"access_token": "only-this"}])
        hub = BeurerCosyNight(client, token_path="/dev/null")
        with pytest.raises(ApiError, match="token response"):
            await hub.authenticate("u", "p")

    async def test_login_registers_account_and_app(self, tmp_path):
        client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        hub = BeurerCosyNight(client, token_path=str(tmp_path / "t"))
        await hub.authenticate("u", "p")
        assert [(m, u) for m, u, _ in client.requests[1:]] == [
            ("POST", f"{API}/api/v2/Account/Register"),
            ("POST", f"{SSO}/api/v2/accounts/registerapp"),
        ]
        assert client.requests[2][2]["json"] == {"app": "7", "newsletter": False}
        for _, _, kwargs in client.requests[1:]:
            assert kwargs["headers"]["Authorization"] == "Bearer test-access-token"

    async def test_registration_failure_does_not_fail_login(self, tmp_path):
        client = FakeHttpClient([TOKEN_RESPONSE])
        client.add_error(ApiError("HTTP 409", status=409))
        client.add_error(AuthError("HTTP 403"))
        hub = BeurerCosyNight(client, token_path=str(tmp_path / "t"))
        await hub.authenticate("u", "p")
        assert hub._token is not None

    async def test_token_from_previous_backend_is_ignored(self, tmp_path):
        """Files written before the migration have no issued_at: log in again."""
        path = tmp_path / "t"
        path.write_text(
            json.dumps(
                {
                    "access_token": "old",
                    "expires": "Mon, 01 Jan 2099 00:00:00 GMT",
                    "expires_in": 86400,
                    "issued": "Mon, 01 Jan 2024 00:00:00 GMT",
                    "refresh_token": "old-refresh",
                    "token_type": "bearer",
                    "user_email": "x@example.com",
                    "user_id": "1",
                }
            )
        )
        client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        hub = BeurerCosyNight(client, token_path=str(path))
        await hub.authenticate("u", "p")
        assert client.requests[0][2]["data"]["grant_type"] == "password"
        assert hub._token.access_token == "test-access-token"

    async def test_token_persisted_round_trip(self, tmp_path):
        path = str(tmp_path / "t")
        hub1 = BeurerCosyNight(
            FakeHttpClient([TOKEN_RESPONSE, {}, {}]), token_path=path
        )
        await hub1.authenticate("u", "p")
        client2 = FakeHttpClient()
        hub2 = BeurerCosyNight(client2, token_path=path)
        await hub2.authenticate("u", "p")
        assert hub2._token.refresh_token == "test-refresh-token"
        assert client2.requests == []


class TestRequests:
    async def test_requests_carry_auth_and_language_headers(self):
        hub, client = make_hub([{"devices": []}])
        await hub.list_devices()
        headers = client.requests[0][2]["headers"]
        assert headers["Authorization"] == "Bearer valid-access-token"
        assert headers["Accept-Language"] == "en"

    async def test_status_without_update_flag(self):
        """The v2 status payload has no requieresUpdate field."""
        hub, _ = make_hub(
            [
                {
                    "active": True,
                    "bodySetting": 1,
                    "feetSetting": 2,
                    "heartbeat": 3,
                    "id": "d1",
                    "name": "Pad",
                    "timer": 60,
                }
            ]
        )
        status = await hub.get_status("d1")
        assert status.requiresUpdate is False
        assert status.timer == 60

    async def test_unknown_response_fields_are_ignored(self):
        hub, _ = make_hub(
            [{"devices": [{"active": False, "id": "d", "name": "n", "extra": 1}]}]
        )
        devices = await hub.list_devices()
        assert devices[0].id == "d"

    async def test_list_devices_parses_firmware(self):
        hub, _ = make_hub(
            [
                {
                    "devices": [
                        {
                            "active": True,
                            "id": "d1",
                            "name": "Left",
                            "requieresUpdate": True,
                            "deviceFirmware": {
                                "major": 1,
                                "minor": 2,
                                "build": 3,
                                "revision": 4,
                                "majorRevision": 0,
                                "minorRevision": 0,
                            },
                            "availableFirmware": {"major": 1, "minor": 3},
                        }
                    ]
                }
            ]
        )
        (device,) = await hub.list_devices()
        assert device.requiresUpdate is True
        assert device.deviceFirmware == "1.2.3.4"
        assert device.availableFirmware == "1.3.0.0"

    async def test_retry_after_401_reauthenticates(self):
        client = FakeHttpClient()
        client.add_error(AuthError("HTTP 401"))
        client.add_response(TOKEN_RESPONSE)
        client.add_response({"devices": []})
        hub = BeurerCosyNight(
            client, token_path="/dev/null", username="u", password="p"
        )
        hub._token = _Token(**VALID_TOKEN)
        assert await hub.list_devices() == []
        assert client.requests[1][2]["data"]["grant_type"] == "password"

    async def test_set_active_device(self):
        hub, client = make_hub([{}])
        await hub.set_active_device("d1")
        method, url, kwargs = client.requests[0]
        assert (method, url) == ("POST", f"{API}/api/v2/Device/SetActiveDevice")
        assert kwargs["json"] == {"id": "d1"}

    async def test_rename_device(self):
        hub, client = make_hub([{}])
        await hub.rename_device("d1", "Left side")
        method, url, kwargs = client.requests[0]
        assert (method, url) == ("PATCH", f"{API}/api/v2/Device/Edit")
        assert kwargs["json"] == {"id": "d1", "name": "Left side"}

    async def test_remove_device(self):
        hub, client = make_hub([{}])
        await hub.remove_device("d1")
        method, url, kwargs = client.requests[0]
        assert (method, url) == ("PATCH", f"{API}/api/v2/Device/Remove")
        assert kwargs["json"] == {"id": "d1"}

    async def test_get_profile(self):
        hub, client = make_hub([{"email": "me@example.com"}])
        assert (await hub.get_profile())["email"] == "me@example.com"
        assert client.requests[0][1] == f"{SSO}/api/v2/accounts/getProfile"


TIMETABLES = {
    "timeTables": [
        {
            "id": "t1",
            "isActive": True,
            "activeWeekdays": [5, 1, 2, 3, 4],
            "device": {"id": "d1", "name": "Left", "active": True},
            "bodySettings": [
                {"beginTime": "PT23H", "endTime": "PT3H", "bodySettingValue": 6}
            ],
            "feetSettings": [
                {"beginTime": "PT23H", "endTime": "PT3H", "feetSettingValue": 4}
            ],
        }
    ]
}


class TestTimetables:
    async def test_list_timetables(self):
        hub, client = make_hub([TIMETABLES])
        (tt,) = await hub.list_timetables()
        assert client.requests[0][1] == f"{API}/api/v2/Device/Timetable"
        assert tt.id == "t1"
        assert tt.active is True
        assert tt.weekdays == [1, 2, 3, 4, 5]
        assert tt.device_id == "d1"
        assert tt.device_name == "Left"
        assert tt.body == [TimetableSetting("23:00", "03:00", 6)]
        assert tt.feet == [TimetableSetting("23:00", "03:00", 4)]

    async def test_list_timetables_empty(self):
        hub, _ = make_hub([{}])
        assert await hub.list_timetables() == []

    async def test_malformed_timetable_is_api_error(self):
        hub, _ = make_hub(
            [{"timeTables": [{"id": "x", "bodySettings": [{"beginTime": "bad"}]}]}]
        )
        with pytest.raises(ApiError):
            await hub.list_timetables()

    async def test_list_device_timetables_uses_query(self):
        hub, client = make_hub([TIMETABLES])
        await hub.list_device_timetables("d 1")
        assert (
            client.requests[0][1]
            == f"{API}/api/v2/Device/SpecificTimeTable?model.id=d+1"
        )

    async def test_save_timetable_payload(self):
        tz = datetime.timezone(datetime.timedelta(hours=1))
        hub, client = make_hub([TIMETABLES], time_zone=tz)
        timetable = Timetable(
            id=None,
            device_id="d1",
            active=True,
            weekdays=[5, 1],
            body=[TimetableSetting("23:00", "03:30", 6)],
            feet=[TimetableSetting("23:00", "03:30", 4)],
        )
        result = await hub.save_timetable(timetable)
        method, url, kwargs = client.requests[0]
        assert (method, url) == ("POST", f"{API}/api/v2/Device/Timetable")
        assert kwargs["json"] == {
            "id": None,
            "deviceId": "d1",
            "activeWeekdays": [1, 5],
            "bodySettings": [
                {"beginTime": "PT23H", "endTime": "PT3H30M", "bodySettingValue": 6}
            ],
            "feetSettings": [
                {"beginTime": "PT23H", "endTime": "PT3H30M", "feetSettingValue": 4}
            ],
            "timeZoneOffset": 3_600_000,
            "timeZoneDst": False,
        }
        assert result[0].id == "t1"

    async def test_save_timetable_flags_dst_zones(self):
        from zoneinfo import ZoneInfo

        hub, client = make_hub([{}], time_zone=ZoneInfo("Europe/London"))
        await hub.save_timetable(Timetable(None, "d1", True, [1], [], []))
        assert client.requests[0][2]["json"]["timeZoneDst"] is True

    async def test_save_timetable_rejects_bad_time(self):
        hub, client = make_hub([{}])
        bad = Timetable(
            None, "d1", True, [1], [TimetableSetting("25:00", "03:00", 1)], []
        )
        with pytest.raises(ValueError):
            await hub.save_timetable(bad)
        assert client.requests == []

    async def test_delete_timetable(self):
        hub, client = make_hub([{}])
        await hub.delete_timetable("t1")
        assert client.requests[0][0:2] == (
            "DELETE",
            f"{API}/api/v2/Device/Timetable?id=t1",
        )

    async def test_set_timetable_active(self):
        hub, client = make_hub([TIMETABLES])
        await hub.set_timetable_active("t1", False)
        assert client.requests[0][0:2] == (
            "PATCH",
            f"{API}/api/v2/Device/Timetable?id=t1&isActive=false",
        )

    async def test_set_all_timetables_active(self):
        hub, client = make_hub([TIMETABLES])
        await hub.set_all_timetables_active(True)
        assert client.requests[0][0:2] == (
            "PATCH",
            f"{API}/api/v2/Device/Timetable/all?isActive=true",
        )


METRICS = {
    "dayEntries": [
        # Real values from an account: 23 Wh at 0.26/kWh costs 0.00598.
        {"timestamp": 1_767_312_000_000, "powerConsumption": 30, "cost": 0.78},
        {"timestamp": 1_767_225_600_000, "powerConsumption": 23, "cost": 0.598},
    ],
    "baseValues": [
        {"timestamp": 1, "baseValue": 20.0},
        {"timestamp": 2, "baseValue": 26.0},
    ],
}


class TestMetrics:
    async def test_get_metrics(self):
        hub, client = make_hub([METRICS])
        metrics = await hub.get_metrics("d1", count=10, skip=5)
        method, url, kwargs = client.requests[0]
        assert (method, url) == (
            "POST",
            f"{API}/api/v2/Device/GetMetrics?count=10&skip=5",
        )
        assert kwargs["json"] == {"id": "d1"}
        # Sorted oldest first. Consumption is reported in Wh; cost and tariff
        # in hundredths of the currency unit.
        assert [d.kwh for d in metrics.days] == pytest.approx([0.023, 0.03])
        assert [d.cost for d in metrics.days] == pytest.approx([0.00598, 0.0078])
        assert metrics.days[0].date == datetime.datetime(
            2026, 1, 1, tzinfo=datetime.timezone.utc
        )
        assert metrics.price_per_kwh == 0.26

    async def test_cost_equals_energy_times_tariff(self):
        """Units are consistent: kWh x price per kWh == cost."""
        hub, _ = make_hub([METRICS])
        metrics = await hub.get_metrics("d1")
        for day in metrics.days:
            assert day.kwh * metrics.price_per_kwh == pytest.approx(day.cost)

    async def test_get_metrics_empty(self):
        hub, _ = make_hub([{}])
        metrics = await hub.get_metrics("d1")
        assert metrics.days == []
        assert metrics.price_per_kwh is None

    async def test_get_metrics_malformed(self):
        hub, _ = make_hub([{"dayEntries": [{"powerConsumption": 1}]}])
        with pytest.raises(ApiError):
            await hub.get_metrics("d1")

    async def test_set_price(self):
        hub, client = make_hub([{}])
        await hub.set_price_per_kwh("d1", 0.275)
        method, url, kwargs = client.requests[0]
        assert (method, url) == ("POST", f"{API}/api/v2/Device/SetMetricsBaseValue")
        assert kwargs["json"] == {"id": "d1", "baseValue": 27.5}


class _Resp:
    def __init__(self, status: int, text: str = ""):
        self.status = status
        self._text = text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _client_with(resp_or_exc) -> tuple[AiohttpClient, MagicMock]:
    session = MagicMock()
    if isinstance(resp_or_exc, Exception):
        session.request.side_effect = resp_or_exc
    else:
        session.request.return_value = resp_or_exc
    return AiohttpClient(session), session


class TestAiohttpClient:
    async def test_json_body(self):
        client, session = _client_with(_Resp(200, '{"a": 1}'))
        assert await client.get("http://x", headers={"h": "v"}, timeout=5) == {"a": 1}
        session.request.assert_called_once_with(
            "GET", "http://x", headers={"h": "v"}, timeout=5, allow_redirects=False
        )

    async def test_empty_body_is_empty_dict(self):
        client, _ = _client_with(_Resp(200, ""))
        assert await client.post("http://x", json={"a": 1}) == {}

    async def test_non_object_body_is_wrapped(self):
        client, _ = _client_with(_Resp(200, "[1, 2]"))
        assert await client.get("http://x") == {"data": [1, 2]}

    @pytest.mark.parametrize("status", [401, 403])
    async def test_auth_statuses(self, status):
        client, _ = _client_with(_Resp(status))
        with pytest.raises(AuthError):
            await client.get("http://x")

    async def test_error_status_keeps_code_and_detail(self):
        client, _ = _client_with(
            _Resp(
                400, '{"error": "invalid_grant", "error_description": "bad password"}'
            )
        )
        with pytest.raises(ApiError) as err:
            await client.post("http://x", data={"a": "b"})
        assert err.value.status == 400
        assert "bad password" in str(err.value)

    async def test_error_status_with_non_json_body(self):
        client, _ = _client_with(_Resp(502, "<html>"))
        with pytest.raises(ApiError) as err:
            await client.get("http://x")
        assert err.value.status == 502

    async def test_network_failure_is_api_error(self):
        client, _ = _client_with(OSError("boom"))
        with pytest.raises(ApiError, match="boom"):
            await client.get("http://x")

    async def test_patch_and_delete_methods(self):
        client, session = _client_with(_Resp(200, "{}"))
        await client.patch("http://x", json={"k": 1})
        await client.delete("http://x")
        assert [c.args[0] for c in session.request.call_args_list] == [
            "PATCH",
            "DELETE",
        ]
