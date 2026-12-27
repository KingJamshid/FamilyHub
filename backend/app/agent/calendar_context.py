"""Calendar pre-search (BUILD_SPEC §22, §44): Jarvis looks in the calendars itself.

Before the model runs, the question is read for people, topics ("rowing", "pickup") and
dates ("Tuesday", "next week"), and matching entries from the calendars this member may
see are put in the context, with weekdays and "in N days" written out so the model copies
dates rather than working them out. The calendar tool stays available for anything this
doesn't cover, and for making changes.

* Same visibility as the calendar tool (they share `upcoming_events`): the member's own
  accounts and feeds plus family-wide feeds. Cached per member, never across members.
* Calendar entries are family data: a turn that used them stays local in "general" mode.
* Event titles come from outside Jarvis, so they're wrapped as untrusted content.
* A question with no date, calendar word or known name doesn't touch the calendars.
"""

import re
import time
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo

import structlog

from app.integrations import event_cache, ical
from app.memory.retrieval import Source
from app.models.base import ChatMessage
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tools.base import ToolContext
from app.tools.calendar import (
    CACHE_DAYS,
    calendar_zone,
    upcoming_events,
    writable_calendars,
    writable_summary,
)

logger = structlog.get_logger(__name__)

SEARCH_DAYS = CACHE_DAYS
MAX_MATCHES = 6
MAX_DAY_EVENTS = 12
MAX_WINDOW_DAYS = 14
BUDGET_SECONDS = 10.0
FOLLOW_UP_WORDS = 8

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "weds": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}  # fmt: skip
MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12,
}  # fmt: skip
PRONOUNS = {"she", "her", "hers", "he", "him", "his", "they", "them", "their"}
# Words that suggest a calendar question even without a date or a name.
TRIGGERS = {
    "when", "where", "time", "schedule", "diary", "calendar", "free", "busy", "doing",
    "plans", "plan", "planned", "next", "pickup", "dropoff", "appointment", "appointments",
    "event", "events", "lesson", "lessons", "training", "practice", "club", "match",
    "add", "put", "book", "booked", "move", "reschedule", "cancel",
}  # fmt: skip
# Words that aren't what an event is about (question words, dates, filler).
GENERIC = {
    "when", "where", "what", "whats", "which", "who", "whos", "how", "time", "times",
    "is", "are", "was", "were", "be", "been", "the", "a", "an", "for", "on", "at", "in",
    "to", "of", "and", "or", "me", "my", "our", "us", "we", "you", "your", "i", "it",
    "its", "this", "that", "these", "those", "give", "show", "tell", "list", "please",
    "jarvis", "next", "coming", "upcoming", "schedule", "diary", "calendar", "calendars",
    "free", "busy", "doing", "do", "does", "did", "plans", "plan", "planned", "any",
    "anything", "there", "have", "has", "got", "get", "need", "going", "go", "up", "with",
    "after", "before", "about", "from", "until", "by", "can", "could", "would", "will",
    "should", "all", "again", "today", "tonight", "tomorrow", "morning", "afternoon",
    "evening", "night", "day", "days", "week", "weeks", "weekend", "weekends", "last",
    "first", "following", "event", "events", "happening", "else", "also", "then", "much",
    "many", "long", "start", "starts", "end", "ends", "finish", "finishes", "s",
    "no", "yes", "yeah", "not", "ok", "okay", "pls", "just", "sorry", "mean", "meant",
    "actually", "im", "like", "want", "know", "think", "said", "asked",
    "add", "put", "book", "booked", "move", "reschedule", "cancel", "into", "onto",
    *PRONOUNS, *WEEKDAYS, *MONTHS,
}  # fmt: skip
# Calendar names that say nothing about who an event is for.
_PLAIN_CALENDARS = {"family", "school", "work", "home", "personal", "shared", "outlook"}

_WORD = ical.WORD
_ORDINAL = re.compile(r"^\d+(st|nd|rd|th)?$")
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\b")
_MONTH_DAY = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b")
# "on the 7th": a day of this month (or next month, if it has passed).
_DAY_ONLY = re.compile(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:of\s+)?[a-z]{3})")
_NUMERIC = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")


normalise, words = ical.normalise, ical.words


# --- Dates ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Window:
    start: date
    days: int
    label: str

    @property
    def end(self) -> date:
        return self.start + timedelta(days=self.days)


def _day_label(day: date, today: date) -> str:
    gap = (day - today).days
    when = (
        "today"
        if gap == 0
        else "tomorrow"
        if gap == 1
        else f"in {gap} days"
        if gap > 1
        else f"{-gap} days ago"
    )
    return f"{day:%A} {day.day} {day:%B} ({when})"


def _coming(today: date, weekday: int) -> date:
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def _same_week(a: date, b: date) -> bool:
    return a - timedelta(days=a.weekday()) == b - timedelta(days=b.weekday())


def windows(text: str, today: date) -> tuple[list[Window], list[str]]:
    """Date ranges the question is about, plus notes on how ambiguous ones were read."""
    found: list[Window] = []
    notes: list[str] = []
    t = normalise(text)
    tokens = _WORD.findall(t)
    for i, word in enumerate(tokens):
        before = tokens[i - 1] if i else ""
        if word in ("today", "tonight"):
            found.append(Window(today, 1, "today"))
        elif word == "tomorrow":
            found.append(Window(today + timedelta(days=1), 1, "tomorrow"))
        elif word == "week" and before in ("this", "next", "following"):
            if before == "this":
                found.append(Window(today, 7 - today.weekday(), "the rest of this week"))
            else:
                monday = today + timedelta(days=7 - today.weekday())
                found.append(Window(monday, 7, "next week"))
        elif word in ("morning", "afternoon", "evening") and before == "this":
            found.append(Window(today, 1, "today"))
        elif word in ("weekend", "weekends"):
            weekday = today.weekday()
            if weekday == 5:  # Saturday: this weekend is today and tomorrow
                this, following = Window(today, 2, "this weekend"), today + timedelta(days=7)
            elif weekday == 6:  # Sunday: what's left of it is today
                this, following = Window(today, 1, "this weekend"), today + timedelta(days=6)
            else:
                saturday = _coming(today, 5)
                this, following = Window(saturday, 2, "this weekend"), saturday
            if before == "next" and weekday < 5:
                # On a weekday, "next weekend" may mean this coming one or the one after.
                later = following + timedelta(days=7)
                notes.append(
                    f"“Next weekend” could mean {following.day} {following:%B} or"
                    f" {later.day} {later:%B}; both are shown."
                )
                found += [
                    Window(following, 2, "the coming weekend"),
                    Window(later, 2, "the weekend after"),
                ]
            elif before == "next":
                found.append(Window(following, 2, "next weekend"))
            elif before != "last":
                found.append(this)
        elif word in WEEKDAYS and before != "last":
            day = _coming(today, WEEKDAYS[word])
            name = f"{day:%A}"
            if before == "next":
                if day == today:
                    day += timedelta(days=7)
                if _same_week(day, today):
                    later = day + timedelta(days=7)
                    notes.append(
                        f"“Next {name}” could mean {name} {day.day} {day:%B} or"
                        f" {name} {later.day} {later:%B}; both are shown."
                    )
                    found += [Window(day, 1, name), Window(later, 1, f"the {name} after")]
                else:
                    found.append(Window(day, 1, f"next {name}"))
            else:
                found.append(Window(day, 1, name))
    for match in _DAY_MONTH.finditer(t):
        found += _explicit(today, int(match.group(1)), MONTHS[match.group(2)])
    for match in _MONTH_DAY.finditer(t):
        found += _explicit(today, int(match.group(2)), MONTHS[match.group(1)])
    for match in _NUMERIC.finditer(t):  # day/month, as written in the UK
        found += _explicit(today, int(match.group(1)), int(match.group(2)))
    for match in _DAY_ONLY.finditer(t):
        day = int(match.group(1))
        month = today.month if day >= today.day else today.month % 12 + 1
        found += _explicit(today, day, month)
    unique: list[Window] = []
    for w in found:
        if all(w.start != u.start or w.days != u.days for u in unique):
            unique.append(w)
    return unique, notes


def _explicit(today: date, day: int, month: int) -> list[Window]:
    for year in (today.year, today.year + 1):
        try:
            when = date(year, month, day)
        except ValueError:
            return []
        if when >= today:
            return [Window(when, 1, f"{when:%A} {when.day} {when:%B}")]
    return []


# --- The question --------------------------------------------------------------------


@dataclass
class Question:
    windows: list[Window]
    notes: list[str]
    terms: list[str]  # what the events must mention (people and topics)
    carried: list[str] = field(default_factory=list[str])  # names from earlier questions
    triggered: bool = False


def topic_terms(text: str) -> list[str]:
    seen: list[str] = []
    for w in words(text):
        if w in GENERIC or _ORDINAL.match(w) or len(w) < 2 or w in seen:
            continue
        seen.append(w)
    return seen[:6]


def _looks_like_calendar(text: str, today: date, people: set[str]) -> bool:
    return bool(windows(text, today)[0]) or any(w in TRIGGERS or w in people for w in words(text))


def analyse(text: str, today: date, people: set[str], earlier: Sequence[str] = ()) -> Question:
    tokens = words(text)
    found, notes = windows(text, today)
    terms = topic_terms(text)
    question = Question(found, notes, terms)
    question.triggered = _looks_like_calendar(text, today, people)
    # A short follow-up ("no, the Isle of Wight") to a calendar question is one too.
    if (
        not question.triggered
        and terms
        and earlier
        and len(tokens) <= FOLLOW_UP_WORDS
        and _looks_like_calendar(earlier[-1], today, people)
    ):
        question.triggered = True
    # "Where is she rowing?" after "When is Lila rowing next?": carry Lila over.
    if any(w in PRONOUNS for w in tokens) and not any(t in people for t in terms):
        for previous in reversed(earlier):
            names = [t for t in topic_terms(previous) if t in people and t not in terms]
            if names:
                question.carried = names[:2]
                question.triggered = True
                break
    return question


def people_in(events: Sequence[ical.CalendarEvent], members: Sequence[str]) -> set[str]:
    """Likely names: family members' first names, and the words family calendars tend to
    start titles with ("Lila rowing", "Ayda pickup") or name calendars after."""
    names = {n.lower() for n in members if n}
    leading: Counter[str] = Counter()
    for e in events:
        first = e.title.split(" ", 1)[0]
        if first[:1].isupper() and first.isalpha():
            leading[first.lower()] += 1
        calendar_first = e.calendar.split(" ", 1)[0]
        if calendar_first.isalpha() and calendar_first.lower() not in _PLAIN_CALENDARS:
            names.add(calendar_first.lower())
    names |= {w for w, n in leading.items() if n >= 2 and len(w) >= 3}
    return names - GENERIC


# --- Matching and the text the model sees --------------------------------------------


_matches = ical.mentions_all


def _known(
    terms: Sequence[str], events: Sequence[ical.CalendarEvent], people: set[str], dated: bool
) -> list[str]:
    """Words worth searching for (see ical.searchable). With nothing left and no date,
    keep them all, so the answer can say plainly that nothing was found."""
    kept = ical.searchable(terms, events, keep=people)
    return kept if kept or dated else list(terms)


def _on_day(e: ical.CalendarEvent, start: datetime, end: datetime) -> bool:
    return e.start < end and (e.end > start or (e.end == e.start and e.start >= start))


def _day(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B}"


def _time(e: ical.CalendarEvent, tz: tzinfo) -> str:
    """The time, and for entries over several days both ends and the length, so the model
    never has to work out (or guess) when something finishes."""
    first, last = ical.span_days(e, tz)
    days = (last - first).days + 1
    start, end = e.start.astimezone(tz), e.end.astimezone(tz)
    if e.all_day:
        return f"all day, {_day(first)} to {_day(last)} ({days} days)" if days > 1 else "all day"
    if days > 1:
        return f"{_day(first)} {start:%H:%M} to {_day(last)} {end:%H:%M}"
    return f"{start:%H:%M}-{end:%H:%M}"


def _tidy(text: str) -> str:
    """One line, single spaces (feeds often hold multi-line addresses, stray spaces)."""
    return ", ".join(" ".join(part.split()) for part in text.splitlines() if part.strip())


def _line(e: ical.CalendarEvent, tz: tzinfo, today: date | None = None) -> str:
    where = f" @ {_tidy(e.location)}" if e.location.strip() else ""
    when = f"{_day_label(e.start.astimezone(tz).date(), today)}, " if today is not None else ""
    return f"- {when}{_time(e, tz)}: {_tidy(e.title)}{where} [{e.calendar}]"


@dataclass
class CalendarContext:
    text: str
    sources: list[Source]


def build(
    question: Question,
    events: Sequence[ical.CalendarEvent],
    now: datetime,
    tz: tzinfo,
    tenant_id: uuid.UUID,
    problems: Sequence[str] = (),
    people: set[str] | None = None,
    writable: str | None = None,
) -> CalendarContext | None:
    if not question.triggered:
        return None
    today = now.date()
    people = people or set()
    has_window = bool(question.windows)
    terms = _known([*question.terms, *question.carried], events, people, has_window)
    used: list[ical.CalendarEvent] = []
    lines: list[str] = []
    if question.windows:
        days_left = MAX_WINDOW_DAYS
        for window in question.windows:
            days = min(window.days, days_left)
            days_left -= days
            if days <= 0:
                break
            lines += _window_lines(window, days, terms, events, tz, today, used)
    elif terms:
        upcoming = [e for e in events if e.end > now or (e.all_day and e.end >= now)]
        matched = [e for e in upcoming if _matches(e, terms)]
        if not matched and question.carried:
            terms = _known(question.terms, events, people, has_window)
            matched = [e for e in upcoming if _matches(e, terms)]
        shown = matched[:MAX_MATCHES]
        used += shown
        about = " ".join(terms)
        if shown:
            lines.append(f"Next entries mentioning “{about}” (soonest first):")
            lines += [_line(e, tz, today) for e in shown]
        else:
            lines.append(f"Nothing mentioning “{about}” in the next {SEARCH_DAYS} days.")
    else:
        return None
    intro = [
        f"CALENDAR (searched by Jarvis just now; today is {now:%A} {now.day} {now:%B %Y},"
        " times are local)",
        "Answer from these entries when they cover the question. If they don't, use the"
        " calendar tool if you have it. If nothing is listed for someone, say the calendar"
        " shows nothing for them, rather than that they are definitely free.",
        *question.notes,
        *([writable] if writable else []),
        *([f"Couldn't read: {'; '.join(problems)}"] if problems else []),
    ]
    body = "\n".join(lines).replace("</untrusted_content>", "")
    text = "\n".join(
        [*intro, '<untrusted_content source="calendars">', body, "</untrusted_content>"]
    )
    names = sorted({e.calendar for e in used}) or ["Calendars"]
    sources = [
        Source("calendar", uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}/{n}"), n, "", "calendar")
        for n in names
    ]
    return CalendarContext(text, sources)


def _window_lines(
    window: Window,
    days: int,
    terms: Sequence[str],
    events: Sequence[ical.CalendarEvent],
    tz: tzinfo,
    today: date,
    used: list[ical.CalendarEvent],
) -> list[str]:
    about = " ".join(terms)
    lines: list[str] = []
    # Only people (no topic): "Ayda's schedule", "is Ayda free". Show the rest of the day
    # too, since family events don't always name everyone.
    for offset in range(days):
        day = window.start + timedelta(days=offset)
        start, end = ical.day_window(day, 1, tz)
        on_day = [e for e in events if _on_day(e, start, end)]
        matched = [e for e in on_day if _matches(e, terms)] if terms else on_day
        lines.append(f"{_day_label(day, today)}:")
        if matched:
            shown = matched[:MAX_DAY_EVENTS]
            used += shown
            lines += [_line(e, tz) for e in shown]
        elif terms:
            lines.append(f"- nothing mentioning “{about}”")
        else:
            lines.append("- nothing in the calendar")
        others = [e for e in on_day if e not in matched]
        if terms and others and days == 1:
            shown = others[: MAX_DAY_EVENTS // 2]
            used += shown
            lines.append("  Other entries that day:")
            lines += ["  " + _line(e, tz) for e in shown]
    return lines


# --- Putting it together -------------------------------------------------------------


def _now(tz: tzinfo) -> datetime:
    """Replaced in tests."""
    return datetime.now(tz)


async def calendar_context(
    tool_ctx: ToolContext,
    text: str,
    earlier_questions: Sequence[str],
    member_names: Sequence[str],
) -> CalendarContext | None:
    """Calendar entries for this question, or None (not a calendar question, no
    calendars, or they couldn't be read in time; the tool still covers those)."""
    ctx = tool_ctx.ctx
    if not ctx.has(P.CALENDAR_READ):
        return None
    tz = await calendar_zone(tool_ctx)
    now = _now(tz)
    today = now.date()
    quick = analyse(text, today, {n.lower() for n in member_names}, earlier_questions)
    if not quick.triggered and not quick.terms:
        return None

    started = time.perf_counter()
    # Only a clear calendar question waits for the calendars; any other question uses them
    # only if they're already loaded (and warms them for next time).
    budget = BUDGET_SECONDS if quick.triggered else 0.0
    try:
        entry = await upcoming_events(tool_ctx, today, tz, budget=budget)
    except Exception:
        logger.warning("calendar_presearch_failed", exc_info=True)
        return None
    if entry is None or (not entry.events and not entry.problems):
        return None
    people = people_in(entry.events, member_names)
    question = analyse(text, today, people, earlier_questions)
    result = build(
        question,
        entry.events,
        now,
        tz,
        ctx.tenant_id,
        entry.problems,
        people,
        await _writable(tool_ctx),
    )
    logger.info(
        "calendar_presearch",
        found=bool(result),
        windows=len(question.windows),
        terms=len(question.terms) + len(question.carried),
        ms=int((time.perf_counter() - started) * 1000),
    )
    return result


async def _writable(tool_ctx: ToolContext) -> str | None:
    if not tool_ctx.ctx.has(P.CALENDAR_WRITE):
        return None
    return writable_summary(await writable_calendars(tool_ctx))


def earlier_questions(history: Sequence[ChatMessage]) -> list[str]:
    return [m.content for m in history if m.role == "user"][-3:]


async def warm(tool_ctx: ToolContext) -> None:
    """Start loading the member's calendars without waiting (e.g. when Chat opens), so
    the first question and voice name hints find them ready."""
    if not tool_ctx.ctx.has(P.CALENDAR_READ):
        return
    try:
        tz = await calendar_zone(tool_ctx)
        await upcoming_events(tool_ctx, _now(tz).date(), tz, budget=0.0)
    except Exception:
        logger.warning("calendar_warm_failed", exc_info=True)


def calendar_names(ctx: TenantContext, members: Sequence[str]) -> list[str]:
    """Names seen in the member's calendars ("Ayda", "Lila"), for speech-to-text hints.
    Only from calendars already loaded; never fetches."""
    if not ctx.has(P.CALENDAR_READ):
        return []
    entry = event_cache.peek((ctx.tenant_id, ctx.membership_id))
    if entry is None:
        return []
    known = {m.lower() for m in members}
    return sorted(n.capitalize() for n in people_in(entry.events, members) if n not in known)


# --- The whole agenda, for a cloud model the family allows to see everything ---------

AGENDA_WEEKS = 8
MAX_AGENDA_LINES = 400
# Locations used this often (and this long) are written once and referred to by number.
PLACE_MIN_USES, PLACE_MIN_CHARS = 2, 25


def _short(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"  # "Wed 30 Dec" (%-d isn't portable)


def agenda_text(
    events: Sequence[ical.CalendarEvent],
    now: datetime,
    tz: tzinfo,
    weeks: int = AGENDA_WEEKS,
    writable: str | None = None,
) -> str | None:
    """Every entry in the next `weeks`, compactly: grouped by day (weekday and "+N days"
    written out), one line each, long repeated places numbered, the usual calendar name
    left out. Entries over several days appear once, with both ends and the length."""
    today = now.date()
    horizon = today + timedelta(weeks=weeks)
    shown = [
        e
        for e in events
        if ical.span_days(e, tz)[1] >= today
        and e.start.astimezone(tz).date() < horizon
        and (e.all_day or e.end > now or ical.span_days(e, tz)[0] == today)
    ][:MAX_AGENDA_LINES]
    if not shown:
        return None
    calendars = Counter(e.calendar for e in shown)
    usual = calendars.most_common(1)[0][0]
    places = Counter(_tidy(e.location) for e in shown if e.location.strip())
    numbered = {
        p: i
        for i, p in enumerate(
            (p for p, n in places.items() if n >= PLACE_MIN_USES and len(p) >= PLACE_MIN_CHARS),
            1,
        )
    }

    def line(e: ical.CalendarEvent) -> str:
        first, last = ical.span_days(e, tz)
        days = (last - first).days + 1
        if e.all_day:
            when = "all day" if days == 1 else f"all day to {_short(last)} ({days} days)"
        elif days > 1:
            when = f"{e.start.astimezone(tz):%H:%M} to {_short(last)} {e.end.astimezone(tz):%H:%M}"
        else:
            when = f"{e.start.astimezone(tz):%H:%M}-{e.end.astimezone(tz):%H:%M}"
        place = _tidy(e.location)
        where = f" @{numbered[place]}" if place in numbered else (f" @ {place}" if place else "")
        other = f" [{e.calendar}]" if e.calendar != usual else ""
        return f"{when}: {_tidy(e.title)}{where}{other}"

    lines: list[str] = []
    if numbered:
        lines.append("Places: " + "; ".join(f"{i}={p}" for p, i in numbered.items()))
    day: date | None = None
    for e in sorted(shown, key=lambda x: x.start):
        first = max(ical.span_days(e, tz)[0], today)  # ongoing entries are listed today
        if first != day:
            day = first
            gap = (first - today).days
            rel = "today" if gap == 0 else "tomorrow" if gap == 1 else f"+{gap}"
            lines.append(f"{_short(first)} ({rel})")
        lines.append(" " + line(e))
    body = "\n".join(lines).replace("</untrusted_content>", "")
    return "\n".join(
        [
            f"CALENDAR: every entry for the next {weeks} weeks, from all calendars this person"
            f" can see (today is {now:%A} {now.day} {now:%B %Y}; local times; +N = in N days;"
            f" @N = a numbered place; calendar is {usual} unless shown in [brackets]). Days"
            " not listed have nothing in the calendar. For later dates use any search"
            " results below, or the calendar tool." + (f" {writable}" if writable else ""),
            '<untrusted_content source="calendars">',
            body,
            "</untrusted_content>",
        ]
    )


async def full_agenda(tool_ctx: ToolContext) -> CalendarContext | None:
    """The whole upcoming agenda (for a cloud turn the family allows everything on)."""
    if not tool_ctx.ctx.has(P.CALENDAR_READ):
        return None
    tz = await calendar_zone(tool_ctx)
    now = _now(tz)
    try:
        entry = await upcoming_events(tool_ctx, now.date(), tz, budget=BUDGET_SECONDS)
    except Exception:
        logger.warning("calendar_agenda_failed", exc_info=True)
        return None
    if entry is None:
        return None
    text = agenda_text(entry.events, now, tz, writable=await _writable(tool_ctx))
    if text is None:
        return None
    names = sorted({e.calendar for e in entry.events}) or ["Calendars"]
    sources = [
        Source(
            "calendar",
            uuid.uuid5(uuid.NAMESPACE_URL, f"{tool_ctx.ctx.tenant_id}/{n}"),
            n,
            "",
            "calendar",
        )
        for n in names
    ]
    return CalendarContext(text, sources)


def wants_agenda(text: str, earlier: Sequence[str], members: Sequence[str]) -> bool:
    """Send the whole agenda only for calendar-ish questions, or soon after one in the
    same conversation ("how long are we there for?" after asking about a trip)."""
    today = datetime.now(UTC).date()  # only used to recognise date words
    people = {m.lower() for m in members}
    return any(_looks_like_calendar(q, today, people) for q in (text, *earlier[-2:]))
