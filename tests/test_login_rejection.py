"""Tests for remembering a rejected login (invalid_grant)."""

from __future__ import annotations

import json
import os
import stat
from unittest.mock import MagicMock

import pytest

from custom_components.beurer_cosynight.beurer_cosynight import (
    AiohttpClient,
    ApiError,
    AuthError,
    BeurerCosyNight,
    LoginRejection,
    _classify_rejection,
    forget_login_state,
)
from tests.conftest import FakeHttpClient
from tests.test_api_client_async import TOKEN_RESPONSE


def _invalid_grant(description: str | None = None) -> ApiError:
    return ApiError(
        "HTTP 400",
        status=400,
        error="invalid_grant",
        description=description,
    )


@pytest.mark.parametrize(
    ("description", "reason"),
    [
        (None, LoginRejection.INVALID_CREDENTIALS),
        ("invalid_username_or_password", LoginRejection.INVALID_CREDENTIALS),
        ("account not confirmed", LoginRejection.ACCOUNT_NOT_CONFIRMED),
        ("Account locked", LoginRejection.ACCOUNT_LOCKED),
        ("account is waiting for deletion", LoginRejection.PENDING_DELETION),
        ("app is waiting for deletion", LoginRejection.PENDING_DELETION),
    ],
)
def test_classify_rejection(description, reason):
    assert _classify_rejection(description) is reason


class TestRejectionState:
    async def test_invalid_grant_is_remembered_and_stops_password_grants(
        self, tmp_path
    ):
        path = str(tmp_path / "state")
        client = FakeHttpClient()
        client.add_error(_invalid_grant("account locked"))
        hub = BeurerCosyNight(client, token_path=path)

        with pytest.raises(AuthError) as first:
            await hub.authenticate("u", "pw")
        assert first.value.reason is LoginRejection.ACCOUNT_LOCKED
        assert len(client.requests) == 1  # no retries

        # Further attempts never reach the network.
        with pytest.raises(AuthError) as second:
            await hub._refresh_token()
        assert second.value.reason is LoginRejection.ACCOUNT_LOCKED
        assert len(client.requests) == 1

    async def test_rejection_survives_restart(self, tmp_path):
        path = str(tmp_path / "state")
        client = FakeHttpClient()
        client.add_error(_invalid_grant())
        with pytest.raises(AuthError):
            await BeurerCosyNight(client, token_path=path).authenticate("u", "pw")

        restarted_client = FakeHttpClient()
        restarted = BeurerCosyNight(restarted_client, token_path=path)
        with pytest.raises(AuthError) as err:
            await restarted.authenticate("u", "pw")
        assert err.value.reason is LoginRejection.INVALID_CREDENTIALS
        assert restarted_client.requests == []

    async def test_forgetting_state_allows_a_new_login(self, tmp_path):
        path = str(tmp_path / "state")
        client = FakeHttpClient()
        client.add_error(_invalid_grant())
        with pytest.raises(AuthError):
            await BeurerCosyNight(client, token_path=path).authenticate("u", "pw")

        forget_login_state(path)
        assert not os.path.exists(path)

        fresh_client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        await BeurerCosyNight(fresh_client, token_path=path).authenticate("u", "new")
        assert fresh_client.requests[0][2]["data"]["grant_type"] == "password"

    async def test_dead_refresh_token_falls_back_to_password(self, tmp_path):
        """invalid_grant on a refresh is not a rejected password."""
        path = str(tmp_path / "state")
        client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        hub = BeurerCosyNight(client, token_path=path, username="u", password="pw")
        await hub.authenticate("u", "pw")
        hub._token.issued_at -= hub._token.expires_in  # force a refresh

        client.add_error(_invalid_grant())
        client.add_response(TOKEN_RESPONSE)
        await hub._refresh_token()
        grants = [
            r[2]["data"]["grant_type"] for r in client.requests if r[2].get("data")
        ]
        assert grants[-2:] == ["refresh_token", "password"]
        assert hub._rejection is None

    async def test_other_errors_are_not_remembered_and_retry(self, tmp_path):
        path = str(tmp_path / "state")
        client = FakeHttpClient()
        for _ in range(3):
            client.add_error(ApiError("HTTP 500", status=500))
        hub = BeurerCosyNight(client, token_path=path)
        with pytest.raises(ApiError):
            await hub._authenticate_with_password_with_retry("u", "pw")
        assert hub._rejection is None
        assert not os.path.exists(path)

    async def test_legacy_flat_token_file_still_loads(self, tmp_path):
        path = tmp_path / "state"
        path.write_text(
            json.dumps(
                {
                    "access_token": "a",
                    "refresh_token": "r",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "issued_at": 1.0,
                }
            )
        )
        hub = BeurerCosyNight(FakeHttpClient(), token_path=str(path))
        hub._load_token()
        assert hub._token is not None
        assert hub._rejection is None

    @pytest.mark.parametrize("bad", ["nan", "Infinity"])
    async def test_non_finite_expiry_is_malformed(self, tmp_path, bad):
        path = tmp_path / "state"
        path.write_text(
            '{"access_token": "a", "refresh_token": "r", "token_type": "Bearer",'
            f' "expires_in": 3600, "issued_at": {bad}}}'
        )
        hub = BeurerCosyNight(FakeHttpClient(), token_path=str(path))
        hub._load_token()
        assert hub._token is None


class TestStateFile:
    async def test_written_private_via_temp_file(self, tmp_path):
        path = tmp_path / "state"
        client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        await BeurerCosyNight(client, token_path=str(path)).authenticate("u", "pw")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert [p.name for p in tmp_path.iterdir()] == ["state"]  # no temp left

    async def test_symlink_is_replaced_not_followed(self, tmp_path):
        target = tmp_path / "target"
        target.write_text("keep")
        path = tmp_path / "state"
        path.symlink_to(target)
        client = FakeHttpClient([TOKEN_RESPONSE, {}, {}])
        await BeurerCosyNight(client, token_path=str(path)).authenticate("u", "pw")
        assert target.read_text() == "keep"
        assert not path.is_symlink()

    def test_forget_missing_file_is_fine(self, tmp_path):
        forget_login_state(str(tmp_path / "missing"))

    def test_forget_devnull_is_a_noop(self):
        forget_login_state(os.devnull)


class TestAiohttpClientErrors:
    @staticmethod
    def _client(status: int, text: str):
        resp = MagicMock()
        resp.status = status
        resp.headers = {}

        async def _text():
            return text

        resp.text = _text
        ctx = MagicMock()

        async def _enter(*_):
            return resp

        async def _exit(*_):
            return False

        ctx.__aenter__ = _enter
        ctx.__aexit__ = _exit
        session = MagicMock()
        session.request.return_value = ctx
        return AiohttpClient(session), session

    async def test_error_fields_are_exposed(self):
        client, session = self._client(
            400, '{"error": "invalid_grant", "error_description": "account locked"}'
        )
        with pytest.raises(ApiError) as err:
            await client.post("http://x", data={"a": "b"})
        assert err.value.status == 400
        assert err.value.error == "invalid_grant"
        assert err.value.description == "account locked"
        assert session.request.call_args.kwargs["allow_redirects"] is False

    async def test_redirects_are_refused(self):
        client, _ = self._client(302, "")
        with pytest.raises(ApiError, match="redirect"):
            await client.post("http://x", data={"a": "b"})
