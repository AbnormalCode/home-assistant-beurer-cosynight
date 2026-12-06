"""Beurer CosyNight API client.

Talks to the Beurer "connect" cloud used by the CosyNight app (1.8.0+):

* ``https://sso.connect.beurer.com`` - OpenID Connect token endpoint.
* ``https://cosynight.connect.beurer.com`` - device API (``/api/v2/...``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import enum
import json
import logging
import math
import os
import random
import re
import tempfile
import time
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlencode

_API_URL = "https://cosynight.connect.beurer.com"
_SSO_URL = "https://sso.connect.beurer.com"

# Public OAuth client baked into the official app (shared by every install).
_CLIENT_ID = "beurersso"
_CLIENT_SECRET = "xm(n%TJe:~6s#5Sw"
_SCOPE = "sso offline_access cosynight"
_TOKEN_VERSION = "2"
_APP_ID = "7"  # App id the official CosyNight app registers itself with

_ACCEPT_LANGUAGE = "en"
_REQUEST_TIMEOUT = 10
_REFRESH_THRESHOLD = 0.8  # Refresh when 80% of token lifetime has elapsed
_PASSWORD_AUTH_RETRIES = 2
_PASSWORD_AUTH_BACKOFF = 2.0  # Seconds, doubles each retry
# Back-off after HTTP 429 / 5xx replies: without a Retry-After header, wait
# 30 s, then double on each consecutive failure up to 15 minutes.
_BACKOFF_BASE = 30.0
_BACKOFF_MAX = 900.0
_RETRY_AFTER_MAX = 3600.0  # Never honour a Retry-After longer than an hour
_BACKOFF_JITTER = 0.1  # +/-10% so several installs don't retry in lockstep
# The API reports monetary values (tariff, costs) in hundredths of a currency unit.
_MONEY_SCALE = 100
# Daily power consumption is reported in watt-hours (the app divides it by 1000
# for display), e.g. 23 with a cost of 0.598 at a tariff of 0.26/kWh.
_WH_PER_KWH = 1000
_LOGGER = logging.getLogger(__name__)

# Weekday numbering used by the timetable API: 1 = Monday ... 7 = Sunday.
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


class BeurerCosyNightError(Exception):
    """Base exception for Beurer CosyNight."""


class LoginRejection(enum.StrEnum):
    """Why Beurer's login server rejected the email and password."""

    INVALID_CREDENTIALS = "invalid_credentials"  # secrets-scan: allow (enum name)
    ACCOUNT_NOT_CONFIRMED = "account_not_confirmed"
    ACCOUNT_LOCKED = "account_locked"
    PENDING_DELETION = "pending_deletion"


class AuthError(BeurerCosyNightError):
    """Authentication failed (401/403, or the login server said invalid_grant).

    ``reason`` says what the login server named as the cause when it rejected
    the email and password.
    """

    def __init__(
        self,
        message: str = "",
        reason: LoginRejection = LoginRejection.INVALID_CREDENTIALS,
    ) -> None:
        super().__init__(message)
        self.reason = reason


class ApiError(BeurerCosyNightError):
    """API communication error."""

    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        retry_after: float | None = None,
        error: str | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after  # Seconds the server asked us to wait
        self.error = error  # OIDC ``error`` code, if the body had one
        self.description = description  # OIDC ``error_description``, if any


# ---------------------------------------------------------------------------
# HTTP client protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class HttpClient(Protocol):
    """Abstract HTTP client for loose coupling and testability."""

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]: ...

    async def post(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]: ...

    async def patch(
        self,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]: ...

    async def close(self) -> None: ...


def _parse_retry_after(headers: Any) -> float | None:
    """Read a ``Retry-After`` header (delay in seconds or an HTTP date)."""
    try:
        value = headers.get("Retry-After") if headers else None
    except AttributeError:
        return None
    if not value:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(str(value))
            seconds = (when - datetime.datetime.now(when.tzinfo)).total_seconds()
        except (TypeError, ValueError):
            return None
    return max(0.0, min(seconds, _RETRY_AFTER_MAX))


# ---------------------------------------------------------------------------
# AiohttpClient - production implementation
# ---------------------------------------------------------------------------


class AiohttpClient:
    """HttpClient implementation backed by aiohttp.ClientSession."""

    def __init__(self, session) -> None:
        self._session = session

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,  # Never forward credentials elsewhere
                **kwargs,
            ) as resp:
                if resp.status in (401, 403):
                    raise AuthError(f"HTTP {resp.status}")
                if 300 <= resp.status < 400:
                    raise ApiError(f"Unexpected redirect (HTTP {resp.status})")
                if resp.status >= 400:
                    detail, error, description = await self._error_fields(resp)
                    raise ApiError(
                        f"HTTP {resp.status}{detail}",
                        status=resp.status,
                        retry_after=_parse_retry_after(
                            getattr(resp, "headers", None)
                        ),
                        error=error,
                        description=description,
                    )
                text = await resp.text()
                if not text.strip():
                    return {}
                body = json.loads(text)
                return body if isinstance(body, dict) else {"data": body}
        except (AuthError, ApiError):
            raise
        except Exception as err:
            raise ApiError(str(err)) from err

    @staticmethod
    async def _error_fields(resp) -> tuple[str, str | None, str | None]:
        """Best-effort extraction of an OIDC/API error.

        Returns the message suffix for the exception text plus the OIDC
        ``error`` and ``error_description`` values (None when absent).
        """
        try:
            body = json.loads(await resp.text())
        except Exception:  # noqa: BLE001 - detail is purely informational
            return "", None, None
        if not isinstance(body, dict):
            return "", None, None
        error = body.get("error")
        description = body.get("error_description")
        error = error if isinstance(error, str) else None
        description = description if isinstance(description, str) else None
        detail = description or body.get("description")
        detail = detail or error or body.get("message")
        return (f": {detail}" if detail else ""), error, description

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self._request("GET", url, headers=headers, timeout=timeout)

    async def post(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST", url, headers=headers, timeout=timeout, data=data, json=json
        )

    async def patch(
        self,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "PATCH", url, headers=headers, timeout=timeout, json=json
        )

    async def delete(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return await self._request("DELETE", url, headers=headers, timeout=timeout)

    async def close(self) -> None:
        """No-op - HA's shared session is managed by async_get_clientsession."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$"
)
_CLOCK_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2})(?::\d{2})?$")


def parse_api_time(value: str | None) -> str:
    """Convert an API time (ISO-8601 duration since midnight) to ``HH:MM``.

    The API encodes times of day as durations such as ``PT23H30M`` or ``PT0S``.
    """
    match = _ISO_DURATION_RE.match((value or "").strip())
    if not match:
        raise ValueError(f"Unrecognised time value: {value!r}")
    hours = int(match["h"] or 0) + 24 * int(match["d"] or 0)
    minutes = int(match["m"] or 0)
    return f"{hours % 24:02d}:{minutes:02d}"


def format_api_time(value: str) -> str:
    """Convert ``HH:MM`` to the ISO-8601 duration form the API expects."""
    match = _CLOCK_RE.match(value.strip())
    if not match:
        raise ValueError(f"Time must look like HH:MM, got {value!r}")
    hours, minutes = int(match["h"]), int(match["m"])
    if hours > 23 or minutes > 59:
        raise ValueError(f"Time out of range: {value!r}")
    out = "PT"
    if hours:
        out += f"{hours}H"
    if minutes:
        out += f"{minutes}M"
    return "PT0S" if out == "PT" else out


def _format_version(raw: Any) -> str | None:
    """Format a ``Version`` object (System.Version style) as ``a.b.c.d``."""
    if not isinstance(raw, dict):
        return None
    parts = [raw.get(k) for k in ("major", "minor", "build", "revision")]
    if all(part is None for part in parts):
        return None
    return ".".join(str(part if part is not None else 0) for part in parts)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Device:
    active: bool
    id: str
    name: str
    requiresUpdate: bool = False
    deviceFirmware: str | None = None
    availableFirmware: str | None = None


@dataclasses.dataclass
class Quickstart:
    bodySetting: int
    feetSetting: int
    id: str
    timespan: int  # Seconds


@dataclasses.dataclass
class Status:
    active: bool
    bodySetting: int
    feetSetting: int
    heartbeat: int
    id: str
    name: str
    timer: int
    requiresUpdate: bool = False


@dataclasses.dataclass
class TimetableSetting:
    """One heating period of a timetable zone."""

    start: str  # HH:MM
    end: str  # HH:MM
    level: int  # 0-9


@dataclasses.dataclass
class Timetable:
    """A weekly heating schedule for one device."""

    id: str | None
    device_id: str
    active: bool
    weekdays: list[int]  # 1 = Monday ... 7 = Sunday
    body: list[TimetableSetting]
    feet: list[TimetableSetting]
    device_name: str | None = None


@dataclasses.dataclass
class DayMetric:
    """Energy use for one day."""

    date: datetime.datetime
    kwh: float
    cost: float


@dataclasses.dataclass
class DeviceMetrics:
    """Usage statistics for a device."""

    days: list[DayMetric]
    price_per_kwh: float | None  # Latest electricity tariff, if one has been set


def _classify_rejection(description: str | None) -> LoginRejection:
    """Map an ``invalid_grant`` description to its cause.

    The CosyNight app shows dedicated messages for ``account not confirmed``,
    ``account locked``, ``account is waiting for deletion`` and ``app is
    waiting for deletion``; any other description means wrong credentials.
    """
    text = (description or "").casefold()
    if "not confirmed" in text:
        return LoginRejection.ACCOUNT_NOT_CONFIRMED
    if "locked" in text:
        return LoginRejection.ACCOUNT_LOCKED
    if "deletion" in text:
        return LoginRejection.PENDING_DELETION
    return LoginRejection.INVALID_CREDENTIALS


def forget_login_state(token_path: str) -> None:
    """Delete a stored token and any remembered login rejection.

    Synchronous; run it in an executor. Called after the user re-authenticates
    (so the next setup logs in with the new email and password) and when the
    config entry is removed.
    """
    if token_path == os.devnull:
        return
    try:
        os.remove(token_path)
    except FileNotFoundError:
        return
    except OSError as err:
        _LOGGER.warning(
            "Could not delete the stored Beurer login state (%s)", type(err).__name__
        )


@dataclasses.dataclass
class _Token:
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int  # Seconds
    issued_at: float  # Unix timestamp the token was received


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


class BeurerCosyNight:
    def __init__(
        self,
        client: HttpClient,
        *,
        token_path: str | None = None,
        username: str | None = None,
        password: str | None = None,
        time_zone: datetime.tzinfo | None = None,
    ) -> None:
        self._client = client
        self._token: _Token | None = None
        self._token_path = token_path or "token"
        self._username = username
        self._password = password
        self._time_zone = time_zone
        self._refresh_lock = asyncio.Lock()
        self._blocked_until = 0.0  # time.monotonic() before which we stay quiet
        self._failures = 0  # Consecutive 429 / 5xx replies
        # Set when the login server answered a password grant with
        # ``invalid_grant``. Persisted: no further password grant is sent
        # until it is cleared by re-authentication (forget_login_state), so a
        # wrong password cannot lock the Beurer account.
        self._rejection: LoginRejection | None = None

    # -- token persistence ---------------------------------------------------

    def _load_token(self) -> None:
        """Load token and login rejection from disk (sync - via to_thread).

        The file holds the token fields plus an optional ``login_rejected``
        key. Token files written by older versions (which used the previous
        backend) lack the token fields and are ignored, forcing a fresh login.
        """
        if self._token_path == os.devnull:
            return
        try:
            with open(self._token_path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return
        except (ValueError, OSError) as err:
            _LOGGER.warning(
                "Ignoring the unreadable Beurer login state (%s)", type(err).__name__
            )
            self._token = None
            return
        if not isinstance(raw, dict):
            _LOGGER.info("Ignoring token file from a previous version")
            self._token = None
            return
        rejected = raw.get("login_rejected")
        if rejected is not None:
            try:
                self._rejection = LoginRejection(rejected)
            except ValueError:
                self._rejection = LoginRejection.INVALID_CREDENTIALS
        fields = {f.name for f in dataclasses.fields(_Token)}
        if not fields <= raw.keys():
            if rejected is None:
                _LOGGER.info("Ignoring token file from a previous version")
            self._token = None
            return
        try:
            token = _Token(**{k: raw[k] for k in fields})
            if not all(
                math.isfinite(float(v)) for v in (token.expires_in, token.issued_at)
            ):
                raise ValueError("non-finite expiry")
        except (TypeError, ValueError, OverflowError):
            _LOGGER.warning("Ignoring a malformed stored Beurer token")
            self._token = None
            return
        self._token = token
        _LOGGER.debug("Loaded token from %s", self._token_path)

    def _save_token(self) -> None:
        """Persist token and login rejection (sync - called via to_thread).

        The state goes to a temporary file in the same directory (created
        0600), is synced, and then replaces ``token_path``. A failed or
        interrupted write leaves the previous file whole, and a symlink at
        ``token_path`` is replaced, not followed.
        """
        if self._token_path == os.devnull:
            return
        state: dict[str, Any] = (
            dataclasses.asdict(self._token) if self._token is not None else {}
        )
        if self._rejection is not None:
            state["login_rejected"] = str(self._rejection)
        directory = os.path.dirname(self._token_path) or "."
        temporary: str | None = None
        try:
            os.makedirs(directory, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=directory,
                prefix=f".{os.path.basename(self._token_path)}.",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporary = f.name
                json.dump(state, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, self._token_path)
            _LOGGER.debug("Token persisted to %s", self._token_path)
        except OSError as err:
            _LOGGER.warning("Failed to persist token to %s: %s", self._token_path, err)
            if temporary is not None:
                with contextlib.suppress(OSError):
                    os.remove(temporary)

    async def _update_token(self, body: dict) -> None:
        """Parse token response and persist to disk."""
        try:
            self._token = _Token(
                access_token=body["access_token"],
                refresh_token=body["refresh_token"],
                token_type=body.get("token_type") or "Bearer",
                expires_in=int(body["expires_in"]),
                issued_at=time.time(),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise ApiError(f"Unexpected token response: {err}") from err
        await asyncio.to_thread(self._save_token)

    def _is_expired(self) -> bool:
        """Check if the current token is expired."""
        if self._token is None:
            return True
        return time.time() >= self._token.issued_at + self._token.expires_in

    def _needs_refresh(self) -> bool:
        """Check if the token should be proactively refreshed.

        Returns True if the token is expired OR if more than 80% of the
        token's lifetime has elapsed. Refreshing before expiry avoids
        hitting the API with an already-expired token.
        """
        if self._token is None:
            return True
        elapsed = time.time() - self._token.issued_at
        return elapsed >= self._token.expires_in * _REFRESH_THRESHOLD

    # -- rate limiting / back-off ---------------------------------------------

    def _backoff_remaining(self) -> float:
        """Seconds left before requests may be sent again (0 if clear)."""
        return max(0.0, self._blocked_until - time.monotonic())

    def _check_backoff(self) -> None:
        """Fail fast, without touching the network, while backing off."""
        remaining = self._backoff_remaining()
        if remaining > 0:
            raise ApiError(
                f"Backing off for {remaining:.0f}s after the server asked us to slow down",
                status=429,
                retry_after=remaining,
            )

    def _note_failure(self, err: ApiError) -> None:
        """Start (or extend) a back-off after a 429 or 5xx reply."""
        if err.status != 429 and not (err.status and err.status >= 500):
            return
        self._failures += 1
        delay = err.retry_after
        if delay is None:
            delay = min(_BACKOFF_BASE * 2 ** (self._failures - 1), _BACKOFF_MAX)
        delay *= 1 + random.uniform(0, _BACKOFF_JITTER)
        self._blocked_until = max(self._blocked_until, time.monotonic() + delay)
        _LOGGER.warning(
            "Beurer API replied HTTP %s; pausing requests for %.0fs", err.status, delay
        )

    def _note_success(self) -> None:
        self._failures = 0
        self._blocked_until = 0.0

    # -- authentication ------------------------------------------------------

    async def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        """POST a grant to the SSO token endpoint."""
        payload = {
            **form,
            "client_id": _CLIENT_ID,
            "client_secret": _CLIENT_SECRET,
            "scope": _SCOPE,
            "version": _TOKEN_VERSION,
        }
        self._check_backoff()
        try:
            body = await self._client.post(
                _SSO_URL + "/connect/token",
                data=payload,
                headers={"Accept-Language": _ACCEPT_LANGUAGE},
                timeout=_REQUEST_TIMEOUT,
            )
        except ApiError as err:
            self._note_failure(err)
            # OIDC reports bad credentials / dead refresh tokens as HTTP 400
            # ``invalid_grant``. Other 400s (invalid_client, unsupported
            # grant, ...) are not about the user's credentials.
            if err.status == 400 and err.error == "invalid_grant":
                raise AuthError(
                    str(err), _classify_rejection(err.description)
                ) from err
            raise
        self._note_success()
        return body

    async def _refresh_token(self) -> None:
        """Refresh the access token with asyncio.Lock to prevent concurrent refresh."""
        async with self._refresh_lock:
            # Re-check inside lock - another coroutine may have refreshed already
            if self._token is not None and not self._needs_refresh():
                return

            if self._token is None:
                if self._username and self._password:
                    _LOGGER.debug("No token, performing full authentication")
                    await self._authenticate_with_password_with_retry(
                        self._username, self._password
                    )
                    return
                raise AuthError("Not authenticated and no credentials stored")

            _LOGGER.debug(
                "Token needs refresh (proactive at %d%% lifetime)",
                int(_REFRESH_THRESHOLD * 100),
            )
            try:
                body = await self._token_request(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": self._token.refresh_token,
                    }
                )
                await self._update_token(body)
            except (AuthError, ApiError) as err:
                _LOGGER.warning("Token refresh failed: %s", err)
                self._token = None
                if self._username and self._password:
                    _LOGGER.info("Attempting re-authentication with stored credentials")
                    await self._authenticate_with_password_with_retry(
                        self._username, self._password
                    )
                else:
                    raise AuthError(
                        "Token refresh failed and no credentials stored"
                    ) from err

    async def _authenticate_with_password(self, username: str, password: str) -> None:
        """Authenticate with username/password credentials."""
        if self._rejection is not None:
            raise AuthError(
                "Beurer rejected the email and password "
                f"({self._rejection}); waiting for re-authentication",
                self._rejection,
            )
        _LOGGER.debug("Requesting new token for %s", username)
        try:
            body = await self._token_request(
                {"grant_type": "password", "username": username, "password": password}
            )
        except AuthError as err:
            # Remember the rejection so that no further password grant is
            # sent (also across restarts) until the user re-authenticates.
            self._rejection = err.reason
            self._token = None
            await asyncio.to_thread(self._save_token)
            raise
        await self._update_token(body)

    async def _authenticate_with_password_with_retry(
        self, username: str, password: str
    ) -> None:
        """Authenticate with username/password, retrying with exponential backoff."""
        last_error: Exception | None = None
        backoff = _PASSWORD_AUTH_BACKOFF
        for attempt in range(_PASSWORD_AUTH_RETRIES + 1):
            try:
                await self._authenticate_with_password(username, password)
                return
            except AuthError:
                raise  # Rejected credentials: retrying would only hammer Beurer
            except ApiError as err:
                last_error = err
                if self._backoff_remaining() > 0:
                    break  # The server asked us to slow down: don't retry now
                if attempt < _PASSWORD_AUTH_RETRIES:
                    _LOGGER.info(
                        "Password auth attempt %d failed (%s), retrying in %.1fs",
                        attempt + 1,
                        err,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff *= 2
        raise last_error  # type: ignore[misc]

    async def authenticate(self, username: str, password: str) -> None:
        """Authenticate and store credentials for future re-authentication.

        After a fresh password login, the registrations the official app makes
        (account and app id) are repeated on a best-effort basis.
        """
        self._username = username
        self._password = password
        await asyncio.to_thread(self._load_token)
        if self._token is None:
            await self._authenticate_with_password(username, password)
            await self._register_session()
        else:
            await self._refresh_token()

    async def _register_session(self) -> None:
        """Register the account and app id like the official app does at login.

        Failures are ignored: accounts that are already registered may be
        answered with an error, and the data endpoints work regardless.
        """
        for url, payload in (
            (_API_URL + "/api/v2/Account/Register", None),
            (
                _SSO_URL + "/api/v2/accounts/registerapp",
                {"app": _APP_ID, "newsletter": False},
            ),
        ):
            try:
                await self._client.post(
                    url,
                    json=payload,
                    headers=self._auth_headers(),
                    timeout=_REQUEST_TIMEOUT,
                )
            except Exception as err:  # noqa: BLE001 - best effort only
                _LOGGER.debug("Post-login registration %s failed: %s", url, err)

    def _auth_headers(self) -> dict[str, str]:
        """Build request headers (Authorization + language) from current token."""
        if self._token is None:
            raise AuthError("Not authenticated")
        return {
            "Authorization": f"{self._token.token_type} {self._token.access_token}",
            "Accept-Language": _ACCEPT_LANGUAGE,
        }

    # -- request plumbing ----------------------------------------------------

    async def _call_with_auth_retry(
        self, method: str, url: str, *, read: bool = False, **kwargs: Any
    ) -> dict[str, Any]:
        """Call an API endpoint, retrying once on 401 (TOCTOU race protection).

        If the token expired between _refresh_token() and the actual API call,
        force a full refresh and retry the request once.

        ``read`` marks polling-style requests: they are skipped locally while
        we are backing off after a 429/5xx. Commands (``read=False``) are
        always attempted, so a stop request is never held back by polling.
        """
        if read:
            self._check_backoff()
        await self._refresh_token()
        call = getattr(self._client, method)
        try:
            try:
                body = await call(url, headers=self._auth_headers(), **kwargs)
            except AuthError:
                _LOGGER.debug(
                    "API returned 401 after refresh - forcing re-auth and retrying"
                )
                self._token = None
                await self._refresh_token()
                body = await call(url, headers=self._auth_headers(), **kwargs)
        except ApiError as err:
            self._note_failure(err)
            raise
        self._note_success()
        return body

    # -- devices -------------------------------------------------------------

    @staticmethod
    def _fix_update_key(body: dict[str, Any]) -> dict[str, Any]:
        """Fix the API typo: rename 'requieresUpdate' to 'requiresUpdate'."""
        body = dict(body)
        if "requieresUpdate" in body:
            body["requiresUpdate"] = body.pop("requieresUpdate")
        return body

    @classmethod
    def _to_dataclass(cls, kind: type, body: dict[str, Any]):
        """Build ``kind`` from an API object, ignoring fields we don't know."""
        body = cls._fix_update_key(body)
        names = {f.name for f in dataclasses.fields(kind)}
        try:
            return kind(**{k: v for k, v in body.items() if k in names})
        except TypeError as err:
            raise ApiError(f"Unexpected {kind.__name__} response: {err}") from err

    @classmethod
    def _to_device(cls, body: dict[str, Any]) -> Device:
        body = cls._fix_update_key(body)
        body["deviceFirmware"] = _format_version(body.get("deviceFirmware"))
        body["availableFirmware"] = _format_version(body.get("availableFirmware"))
        return cls._to_dataclass(Device, body)

    async def get_status(self, device_id: str) -> Status:
        body = await self._call_with_auth_retry(
            "post",
            _API_URL + "/api/v2/Device/GetStatus",
            json={"id": device_id},
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )
        return self._to_dataclass(Status, body)

    async def list_devices(self) -> list[Device]:
        body = await self._call_with_auth_retry(
            "get",
            _API_URL + "/api/v2/Device/List",
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )
        return [self._to_device(d) for d in body.get("devices") or []]

    async def quickstart(self, quickstart: Quickstart) -> Status:
        body = await self._call_with_auth_retry(
            "post",
            _API_URL + "/api/v2/Device/Quickstart",
            json=dataclasses.asdict(quickstart),
            timeout=_REQUEST_TIMEOUT,
        )
        return self._to_dataclass(Status, body)

    async def set_active_device(self, device_id: str) -> None:
        """Mark a device as the account's active device (as in the app)."""
        await self._call_with_auth_retry(
            "post",
            _API_URL + "/api/v2/Device/SetActiveDevice",
            json={"id": device_id},
            timeout=_REQUEST_TIMEOUT,
        )

    async def rename_device(self, device_id: str, name: str) -> None:
        await self._call_with_auth_retry(
            "patch",
            _API_URL + "/api/v2/Device/Edit",
            json={"id": device_id, "name": name},
            timeout=_REQUEST_TIMEOUT,
        )

    async def remove_device(self, device_id: str) -> None:
        """Remove a device from the account."""
        await self._call_with_auth_retry(
            "patch",
            _API_URL + "/api/v2/Device/Remove",
            json={"id": device_id},
            timeout=_REQUEST_TIMEOUT,
        )

    async def get_profile(self) -> dict[str, Any]:
        """Return the account profile (email, name, registered apps)."""
        return await self._call_with_auth_retry(
            "get",
            _SSO_URL + "/api/v2/accounts/getProfile",
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )

    # -- timetables ----------------------------------------------------------

    @staticmethod
    def _parse_settings(raw: Any, value_key: str) -> list[TimetableSetting]:
        return [
            TimetableSetting(
                start=parse_api_time(item.get("beginTime")),
                end=parse_api_time(item.get("endTime")),
                level=int(item.get(value_key) or 0),
            )
            for item in raw or []
        ]

    @classmethod
    def _parse_timetable(cls, raw: dict[str, Any]) -> Timetable:
        device = raw.get("device") or {}
        try:
            return Timetable(
                id=raw.get("id"),
                device_id=device.get("id") or raw.get("deviceId") or "",
                device_name=device.get("name"),
                active=bool(raw.get("isActive")),
                weekdays=sorted(int(d) for d in raw.get("activeWeekdays") or []),
                body=cls._parse_settings(raw.get("bodySettings"), "bodySettingValue"),
                feet=cls._parse_settings(raw.get("feetSettings"), "feetSettingValue"),
            )
        except (ValueError, TypeError) as err:
            raise ApiError(f"Unexpected timetable response: {err}") from err

    @classmethod
    def _parse_timetables(cls, body: dict[str, Any]) -> list[Timetable]:
        return [cls._parse_timetable(t) for t in body.get("timeTables") or []]

    def _tz_fields(self) -> dict[str, Any]:
        """Time zone offset (milliseconds) and DST flag, as sent by the app."""
        tz = self._time_zone or datetime.datetime.now().astimezone().tzinfo
        now = datetime.datetime.now(tz)
        offset = now.utcoffset() or datetime.timedelta()
        jan = datetime.datetime(now.year, 1, 1, tzinfo=tz).utcoffset()
        jul = datetime.datetime(now.year, 7, 1, tzinfo=tz).utcoffset()
        return {
            "timeZoneOffset": int(offset.total_seconds() * 1000),
            "timeZoneDst": jan != jul,
        }

    async def list_timetables(self) -> list[Timetable]:
        """Return every timetable on the account."""
        body = await self._call_with_auth_retry(
            "get",
            _API_URL + "/api/v2/Device/Timetable",
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    async def list_device_timetables(self, device_id: str) -> list[Timetable]:
        """Return the timetables of a single device."""
        query = urlencode({"model.id": device_id})
        body = await self._call_with_auth_retry(
            "get",
            f"{_API_URL}/api/v2/Device/SpecificTimeTable?{query}",
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    async def save_timetable(self, timetable: Timetable) -> list[Timetable]:
        """Create (``id`` is None) or update a timetable.

        Returns all timetables on the account afterwards.
        """
        payload = {
            "id": timetable.id,
            "deviceId": timetable.device_id,
            "activeWeekdays": sorted(timetable.weekdays),
            "bodySettings": [
                {
                    "beginTime": format_api_time(s.start),
                    "endTime": format_api_time(s.end),
                    "bodySettingValue": s.level,
                }
                for s in timetable.body
            ],
            "feetSettings": [
                {
                    "beginTime": format_api_time(s.start),
                    "endTime": format_api_time(s.end),
                    "feetSettingValue": s.level,
                }
                for s in timetable.feet
            ],
            **self._tz_fields(),
        }
        body = await self._call_with_auth_retry(
            "post",
            _API_URL + "/api/v2/Device/Timetable",
            json=payload,
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    async def delete_timetable(self, timetable_id: str) -> list[Timetable]:
        query = urlencode({"id": timetable_id})
        body = await self._call_with_auth_retry(
            "delete",
            f"{_API_URL}/api/v2/Device/Timetable?{query}",
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    async def set_timetable_active(
        self, timetable_id: str, active: bool
    ) -> list[Timetable]:
        query = urlencode({"id": timetable_id, "isActive": str(active).lower()})
        body = await self._call_with_auth_retry(
            "patch",
            f"{_API_URL}/api/v2/Device/Timetable?{query}",
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    async def set_all_timetables_active(self, active: bool) -> list[Timetable]:
        query = urlencode({"isActive": str(active).lower()})
        body = await self._call_with_auth_retry(
            "patch",
            f"{_API_URL}/api/v2/Device/Timetable/all?{query}",
            timeout=_REQUEST_TIMEOUT,
        )
        return self._parse_timetables(body)

    # -- statistics ----------------------------------------------------------

    async def get_metrics(
        self, device_id: str, *, count: int = 31, skip: int = 0
    ) -> DeviceMetrics:
        """Return daily energy use and the electricity tariff for a device."""
        query = urlencode({"count": count, "skip": skip})
        body = await self._call_with_auth_retry(
            "post",
            f"{_API_URL}/api/v2/Device/GetMetrics?{query}",
            json={"id": device_id},
            read=True,
            timeout=_REQUEST_TIMEOUT,
        )
        try:
            days = [
                DayMetric(
                    date=datetime.datetime.fromtimestamp(
                        int(day["timestamp"]) / 1000, datetime.timezone.utc
                    ),
                    kwh=float(day.get("powerConsumption") or 0) / _WH_PER_KWH,
                    cost=float(day.get("cost") or 0) / _MONEY_SCALE,
                )
                for day in body.get("dayEntries") or []
            ]
            bases = sorted(
                body.get("baseValues") or [], key=lambda b: b.get("timestamp") or 0
            )
            price = float(bases[-1]["baseValue"]) / _MONEY_SCALE if bases else None
        except (KeyError, TypeError, ValueError) as err:
            raise ApiError(f"Unexpected metrics response: {err}") from err
        days.sort(key=lambda d: d.date)
        return DeviceMetrics(days=days, price_per_kwh=price)

    async def set_price_per_kwh(self, device_id: str, price: float) -> None:
        """Set the electricity tariff used for cost statistics."""
        await self._call_with_auth_retry(
            "post",
            _API_URL + "/api/v2/Device/SetMetricsBaseValue",
            json={"id": device_id, "baseValue": round(price * _MONEY_SCALE, 4)},
            timeout=_REQUEST_TIMEOUT,
        )

    async def close(self) -> None:
        """No-op - HA's shared session is managed by async_get_clientsession."""
