"""Whose event it is on the week: names in the title, possessives included."""

from datetime import UTC, datetime

from app.integrations import ical
from app.planning.service import EVERYONE, _owners  # pyright: ignore[reportPrivateUsage]

PEOPLE = ["Mia", "Rosa", "Clara"]
KNOWN = {"mia", "rosa", "clara"}


def _event(title: str) -> ical.CalendarEvent:
    start = datetime(2027, 1, 9, 9, 0, tzinfo=UTC)
    return ical.CalendarEvent(
        title=title, start=start, end=start, all_day=False, location="", calendar="Family"
    )


def test_a_possessive_name_is_that_person() -> None:
    assert _owners(_event("Mia's football match: Girls-U12A v KGS"), PEOPLE, KNOWN) == ["Mia"]
    assert _owners(_event("Rosa\u2019s rowing"), PEOPLE, KNOWN) == ["Rosa"]  # curly, from a phone
    assert _owners(_event("Mia football"), PEOPLE, KNOWN) == ["Mia"]
    assert _owners(_event("Mia: football match"), PEOPLE, KNOWN) == ["Mia"]


def test_no_name_is_everyone() -> None:
    assert _owners(_event("Bin day"), PEOPLE, KNOWN) == [EVERYONE]
