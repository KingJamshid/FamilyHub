from datetime import UTC, datetime

import pytest

from app.tasks.recurrence import InvalidRecurrenceError, next_occurrence, validate_rule

LONDON = "Europe/London"


@pytest.mark.parametrize(
    "rule",
    ["FREQ=DAILY", "FREQ=WEEKLY;BYDAY=SA", "freq=monthly;bymonthday=1", "RRULE:FREQ=YEARLY"],
)
def test_supported_rules_are_normalised(rule: str) -> None:
    assert validate_rule(rule).startswith("FREQ=")


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=HOURLY",
        "FREQ=MINUTELY",
        "FREQ=SECONDLY",
        "",
        "BYDAY=MO",
        "FREQ=WEEKLY;BYDAY=XX",
        "FREQ=DAILY;DTSTART=20260101T000000",
    ],
)
def test_unsupported_rules_are_rejected(rule: str) -> None:
    with pytest.raises(InvalidRecurrenceError):
        validate_rule(rule)


def test_weekly_keeps_local_time_across_spring_forward() -> None:
    # Saturday 28 March 2026, 09:00 GMT (= 09:00 UTC). Clocks go forward on 29 March.
    due = datetime(2026, 3, 28, 9, 0, tzinfo=UTC)
    following = next_occurrence("FREQ=WEEKLY;BYDAY=SA", due, LONDON)
    # Saturday 4 April, 09:00 BST = 08:00 UTC.
    assert following == datetime(2026, 4, 4, 8, 0, tzinfo=UTC)


def test_daily_keeps_local_time_across_fall_back() -> None:
    # Saturday 24 October 2026, 07:30 BST (= 06:30 UTC). Clocks go back on 25 October.
    due = datetime(2026, 10, 24, 6, 30, tzinfo=UTC)
    following = next_occurrence("FREQ=DAILY", due, LONDON)
    # Sunday 25 October, 07:30 GMT = 07:30 UTC.
    assert following == datetime(2026, 10, 25, 7, 30, tzinfo=UTC)


def test_monthly_on_the_first() -> None:
    due = datetime(2026, 1, 1, 18, 0, tzinfo=UTC)
    assert next_occurrence("FREQ=MONTHLY;BYMONTHDAY=1", due, LONDON) == datetime(
        2026, 2, 1, 18, 0, tzinfo=UTC
    )


def test_finite_rule_ends() -> None:
    due = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
    assert next_occurrence("FREQ=DAILY;COUNT=1", due, LONDON) is None


def test_unknown_time_zone_falls_back_to_utc() -> None:
    due = datetime(2026, 3, 28, 9, 0, tzinfo=UTC)
    assert next_occurrence("FREQ=DAILY", due, "Not/AZone") == datetime(
        2026, 3, 29, 9, 0, tzinfo=UTC
    )
