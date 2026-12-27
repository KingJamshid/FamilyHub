"""Recently gathered calendar events, per member, for the calendar pre-search.

Keyed by tenant *and* membership: what a member may see depends on their own accounts
and private feeds, so one member's entry is never served to another (§47). Entries are
refreshed in the background while a slightly older copy is served, so a question never
waits on a calendar download once the cache is warm. Adding or removing a calendar
clears the tenant's entries.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

from app.integrations.ical import CalendarEvent

FRESH_SECONDS = 300
STALE_SECONDS = 6 * 3600


@dataclass(frozen=True, slots=True)
class Entry:
    fetched_at: float
    first_day: date
    events: list[CalendarEvent]
    problems: list[str]
    connected: bool = True  # False: the member has no calendars at all


Key = tuple[uuid.UUID, uuid.UUID]
_entries: dict[Key, Entry] = {}
_loading: dict[Key, asyncio.Task[Entry]] = {}


def peek(key: Key) -> Entry | None:
    """Whatever is cached, however old (never loads)."""
    return _entries.get(key)


def forget_tenant(tenant_id: uuid.UUID) -> None:
    for key in [k for k in _entries if k[0] == tenant_id]:
        _entries.pop(key, None)


def clear() -> None:
    _entries.clear()


async def get(
    key: Key, today: date, load: Callable[[], Awaitable[Entry]], *, budget: float
) -> Entry | None:
    """The member's events from today onwards, or None if they can't be ready within
    `budget` seconds (the load carries on, so the next question finds them)."""
    entry = _entries.get(key)
    age = time.monotonic() - entry.fetched_at if entry else None
    usable = entry is not None and entry.first_day == today
    if usable and age is not None and age < FRESH_SECONDS:
        return entry
    task = _loading.get(key)
    if task is None or task.done():
        task = asyncio.create_task(_store(key, load))
        task.add_done_callback(_quiet)
        _loading[key] = task
    if usable and age is not None and age < STALE_SECONDS:
        return entry  # serve the older copy; the refresh runs in the background
    try:
        return await asyncio.wait_for(asyncio.shield(task), budget)
    except TimeoutError:
        return None


def _quiet(task: asyncio.Task[Entry]) -> None:
    # A failed background refresh is retried on the next question; don't warn about it.
    if not task.cancelled():
        task.exception()


async def _store(key: Key, load: Callable[[], Awaitable[Entry]]) -> Entry:
    entry = await load()
    _entries[key] = entry
    return entry
