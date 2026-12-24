"""Recurring tasks: RFC 5545 RRULEs evaluated in the tenant's local time zone.

Canonical timestamps are UTC, but recurrence is computed on local wall-clock time and
then converted back, so "every Saturday at 09:00" stays at 09:00 across daylight-saving
changes (BUILD_SPEC §68.6).
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrule, rrulestr

from app.api.errors import AppError

ALLOWED_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}


class InvalidRecurrenceError(AppError):
    code = "INVALID_RECURRENCE"
    message = "That repeat rule isn't supported."


def _parse(rule: str, dtstart: datetime) -> rrule:
    parsed = rrulestr(f"RRULE:{rule}", dtstart=dtstart, forceset=False)
    if not isinstance(parsed, rrule):
        raise InvalidRecurrenceError
    return parsed


def validate_rule(rule: str) -> str:
    """Return a normalised rule, or raise. Only day-or-longer frequencies are allowed."""
    normalised = rule.strip().upper().removeprefix("RRULE:")
    parts = dict(part.split("=", 1) for part in normalised.split(";") if "=" in part)
    if parts.get("FREQ") not in ALLOWED_FREQUENCIES or "DTSTART" in normalised:
        raise InvalidRecurrenceError
    try:
        _parse(normalised, datetime(2026, 1, 1))  # noqa: DTZ001 - naive local wall time
    except (ValueError, TypeError) as exc:
        raise InvalidRecurrenceError from exc
    return normalised


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def next_occurrence(rule: str, previous_due: datetime, timezone_name: str) -> datetime | None:
    """The next due time (UTC) after `previous_due`, keeping the local wall-clock time."""
    tz = zone(timezone_name)
    local_previous = previous_due.astimezone(tz).replace(tzinfo=None)
    following = _parse(rule, local_previous).after(local_previous)
    if following is None:
        return None
    return following.replace(tzinfo=tz).astimezone(UTC)
