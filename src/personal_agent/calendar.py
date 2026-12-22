"""Owner-bound, bounded Calendar query policy.

Only an explicit, bounded query reaches the injected provider.  Changes go
through ``api_request``'s google-calendar slot (#432), which spends the
``google-calendar-write`` connection registered here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .messages import msg
from .connector_contract import ConnectorContractError, ConnectorRegistry, ConnectorSpec, ConnectorState
from .google_calendar import (
    CALENDAR_LIST_SCOPE,
    CALENDAR_READ_SCOPE,
    CALENDAR_WRITE_SCOPE,
    GoogleCalendar,
    GoogleCalendarError,
    MAX_EVENTS,
)


CALENDAR_CONNECTOR_ID = "google-calendar"
CALENDAR_WRITE_CONNECTOR_ID = "google-calendar-write"
CALENDAR_SPEC = ConnectorSpec(
    CALENDAR_CONNECTOR_ID,
    # #1225: the list scope finds the calendars the owner shows in Google
    # Calendar.  A connection granted before it reads REAUTH_REQUIRED (the
    # registry's definition-change rule) until the owner reconnects once.
    (CALENDAR_READ_SCOPE, CALENDAR_LIST_SCOPE),
)
CALENDAR_WRITE_SPEC = ConnectorSpec(
    CALENDAR_WRITE_CONNECTOR_ID,
    (CALENDAR_WRITE_SCOPE,),
)
_MAX_WINDOW = timedelta(days=366)
_RFC3339_LOCAL = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?\Z"
)


#: #617: an argument the worker can fix is refused with what is wrong and nothing read,
#: under one stable code, instead of the opaque failure text.
ARGUMENT_REASONS = ("invalid-start", "invalid-end", "invalid-window", "invalid-timezone")
INVALID_QUERY_CODE = "invalid_calendar_query"


class CalendarError(ValueError):
    """A redacted policy failure safe to pass through a conversation surface."""

    def __init__(self, reason: str = "rejected", *, effect: str = "none", recovery: str = "review-request"):
        argument = reason in ARGUMENT_REASONS
        super().__init__(msg("calendar." + reason.replace("-", "_")) if argument
                         else "Calendar request could not be completed.")
        self.reason = reason
        self.effect = effect
        self.recovery = recovery
        if argument:
            self.code = INVALID_QUERY_CODE
            self.ran = False


def _owner_key(owner: object) -> str:
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 200:
        raise CalendarError("invalid-owner")
    return hashlib.sha256(owner.encode()).hexdigest()


def _bounded_text(value: object, field: str, maximum: int) -> str:
    if not isinstance(value, str) or len(value) > maximum or not value.strip():
        raise CalendarError(f"invalid-{field}")
    return value


def _timestamp(value: object, field: str, *, require_offset: bool = False) -> datetime:
    text = _bounded_text(value, field, 64)
    if _RFC3339_LOCAL.fullmatch(text) is None:
        raise CalendarError(f"invalid-{field}")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise CalendarError(f"invalid-{field}") from None
    if require_offset and (parsed.tzinfo is None or parsed.utcoffset() is None):
        raise CalendarError(f"invalid-{field}")
    return parsed


def _timezone(value: object) -> str:
    name = _bounded_text(value, "timezone", 128)
    try:
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise CalendarError("invalid-timezone") from None
    return name


def _canonical(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class CalendarConnector:
    """Calendar read authority and recovery boundary."""

    def __init__(self, store, provider: GoogleCalendar, *, registry: ConnectorRegistry):
        if not isinstance(registry, ConnectorRegistry):
            raise ValueError("connector registry is required")
        self.store = store
        self.provider = provider
        self.registry = registry
        self.token_owner = lambda owner: owner
        self.registry.register(CALENDAR_SPEC)
        self.registry.register(CALENDAR_WRITE_SPEC)

    def _authorize(self, owner: str) -> str:
        """The connected read grant's revision; the write grant is never this read's authority (#2139)."""
        _owner_key(owner)
        try:
            return self.registry.require_connected(
                self.token_owner(owner), CALENDAR_CONNECTOR_ID, (CALENDAR_READ_SCOPE,)).connection_revision
        except ConnectorContractError as error:
            reason = "scope-expired" if error.reason in {"reauth_required", "scope_mismatch"} else "scope-denied"
            raise CalendarError(reason, recovery="reconnect") from None

    def _mark_scope_expired(self, owner: str, expected_revision: str) -> None:
        """Mark the read grant this read used as needing reconnection; a later reconnect is left alone."""
        # Keep the same dispatch -> authority lock order used by provider
        # operations and lifecycle transitions. This is reentrant for the
        # query that observed a 401 and cannot deadlock a concurrent read.
        with self.registry._dispatch_guard(self.token_owner(owner), (CALENDAR_CONNECTOR_ID,)):
            with self.registry._authority_guard():
                current = self.registry.status(self.token_owner(owner), CALENDAR_CONNECTOR_ID)
                if current.state is ConnectorState.CONNECTED and current.connection_revision == expected_revision:
                    self.registry.transition(self.token_owner(owner), CALENDAR_CONNECTOR_ID,
                                             ConnectorState.REAUTH_REQUIRED)

    def _prepare_provider(self) -> None:
        """Let a credential-owning transport fetch its local key before a dispatch lock (#8).

        Fetching the key may wait on the operating-system key store, which
        must not happen while connector locks are held.  A key that cannot be
        obtained fails here, before anything is sent.
        """
        prepare = getattr(getattr(self.provider, "transport", None), "prepare_key", None)
        if not callable(prepare):
            return
        try:
            prepare()
        except ValueError as exc:
            reason = str(getattr(exc, "reason", "") or "provider-error").replace("_", "-")
            raise CalendarError(reason, effect="none") from None

    @staticmethod
    def _provider_error(error: GoogleCalendarError) -> CalendarError:
        recovery = "inspect-calendar-before-retry" if error.effect == "unknown" else (
            "reconnect" if error.reason == "scope-expired" else "review-request"
        )
        return CalendarError(error.reason, effect=error.effect, recovery=recovery)

    def query(self, owner: str, start: str, end: str, timezone: str, *, max_results: int = MAX_EVENTS) -> dict:
        # Google events.list requires RFC3339 bounds with an explicit offset.
        start_at = _timestamp(start, "start", require_offset=True)
        end_at = _timestamp(end, "end", require_offset=True)
        try:
            invalid_window = start_at >= end_at or end_at - start_at > _MAX_WINDOW
        except TypeError:
            invalid_window = True
        if invalid_window:
            raise CalendarError("invalid-window")
        timezone = _timezone(timezone)
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= MAX_EVENTS:
            raise CalendarError("invalid-limit")
        self._prepare_provider()
        with self.registry._dispatch_guard(self.token_owner(owner), (CALENDAR_CONNECTOR_ID,)):
            with self.registry._authority_guard():
                expected_revision = self._authorize(owner)
            try:
                events = self.provider.query(start, end, timezone, max_results)
            except GoogleCalendarError as error:
                if error.reason == "scope-expired":
                    self._mark_scope_expired(owner, expected_revision)
                raise self._provider_error(error) from None
            with self.registry._authority_guard():
                current = self.registry.status(self.token_owner(owner), CALENDAR_CONNECTOR_ID)
                if current.state is not ConnectorState.CONNECTED or current.connection_revision != expected_revision:
                    raise CalendarError("scope-denied", recovery="reconnect")
        skipped = list(getattr(self.provider, "skipped_calendars", ()) or ())
        incomplete = ("캘린더 목록을 읽지 못해 기본 캘린더만 확인했습니다." if getattr(self.provider, "calendar_list_failed", False)
                      else f"다음 캘린더는 읽지 못했습니다: {', '.join(skipped)}." if skipped else "")
        # #617: a window with more events than one read returns is cut, and says so; never complete.
        truncated = bool(getattr(self.provider, "truncated", False)) or len(events) > max_results
        events = list(events)[:max_results]
        if truncated:
            incomplete = " ".join(part for part in (incomplete, msg("calendar.truncated", count=max_results)) if part)
        return {
            "events": events,
            "window": {"start": start, "end": end, "timezone": timezone},
            # Review on #1228: a partial read says so, so a free slot is never claimed from it.
            **({"incomplete": incomplete} if incomplete else {}),
            "evidence": {
                "operation": "calendar-query",
                "calendar": "shown",
                "calendars": list(getattr(self.provider, "read_calendars", ()) or ()),
                "skipped_calendars": skipped,
                "complete": not incomplete,
                "truncated": truncated,
                "window_hash": _canonical({"start": start, "end": end, "timezone": timezone}),
                "result_count": len(events),
                "effect": "none",
            },
        }
