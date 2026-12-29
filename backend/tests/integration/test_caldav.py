"""iCloud-style CalDAV calendars Jarvis can change, against a simulated server that
checks the password, redirects to a per-user host like iCloud, and stores real
iCalendar data."""

import base64
from collections.abc import Iterator, Sequence
from typing import Any

import httpx
import pytest
from icalendar import Calendar
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.integrations import caldav
from app.models.base import ChatMessage, ToolCall, ToolSpec
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from app.tools.web import BlockedAddressError
from tests.integration.world import Actor, World, remove_family_calendar

USER, PASSWORD = "alice@icloud.com", "abcd-efgh-ijkl-mnop"
HOME = "https://p55-caldav.icloud.com/123/calendars/home/"
SCHOOL = "https://p55-caldav.icloud.com/123/calendars/school/"
_COMPONENTS = (
    '<c:supported-calendar-component-set><c:comp name="{}"/></c:supported-calendar-component-set>'
)
LESSON = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:lesson-1
DTSTART;TZID=Europe/London:20261229T170000
DTEND;TZID=Europe/London:20261229T180000
SUMMARY:Rosa rowing
LOCATION:Boat club
END:VEVENT
END:VCALENDAR
"""


def _multistatus(*responses: str) -> httpx.Response:
    body = (
        '<?xml version="1.0"?>'
        '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    )
    return httpx.Response(207, content=(body + "".join(responses) + "</d:multistatus>").encode())


class FakeICloud:
    def __init__(self) -> None:
        self.events: dict[str, str] = {f"{HOME}lesson-1.ics": LESSON}
        self.requests: list[tuple[str, str, bool]] = []  # method, url, carried a password

    def handler(self, request: httpx.Request) -> httpx.Response:
        url, method = str(request.url), request.method
        auth = request.headers.get("authorization")
        self.requests.append((method, url, auth is not None))
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if request.url.host.endswith("icloud.com") and auth != expected:
            return httpx.Response(401)
        if method == "PROPFIND" and url == caldav.ICLOUD_URL:
            return _multistatus(
                "<d:response><d:href>/</d:href><d:propstat><d:prop><d:current-user-principal>"
                "<d:href>/123/principal/</d:href></d:current-user-principal></d:prop></d:propstat></d:response>"
            )
        if method == "PROPFIND" and url.endswith("/123/principal/"):
            return _multistatus(
                "<d:response><d:href>/123/principal/</d:href><d:propstat><d:prop><c:calendar-home-set>"
                "<d:href>https://p55-caldav.icloud.com/123/calendars/</d:href>"
                "</c:calendar-home-set></d:prop></d:propstat></d:response>"
            )
        if method == "PROPFIND" and url == "https://p55-caldav.icloud.com/123/calendars/":
            return _multistatus(
                "<d:response><d:href>/123/calendars/</d:href><d:propstat><d:prop>"
                "<d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>",
                "<d:response><d:href>/123/calendars/home/</d:href><d:propstat><d:prop>"
                "<d:displayname>Home</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                f"{_COMPONENTS.format('VEVENT')}"
                "</d:prop></d:propstat></d:response>",
                "<d:response><d:href>/123/calendars/school/</d:href><d:propstat><d:prop>"
                "<d:displayname>School</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                f"{_COMPONENTS.format('VEVENT')}"
                "</d:prop></d:propstat></d:response>",
                "<d:response><d:href>/123/calendars/todo/</d:href><d:propstat><d:prop>"
                "<d:displayname>Reminders</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                f"{_COMPONENTS.format('VTODO')}"
                "</d:prop></d:propstat></d:response>",
            )
        if method == "REPORT" and url in (HOME, SCHOOL):
            return _multistatus(
                *(
                    f"<d:response><d:href>{href.removeprefix('https://p55-caldav.icloud.com')}</d:href>"
                    f'<d:propstat><d:prop><d:getetag>"1"</d:getetag><c:calendar-data>{ics}</c:calendar-data>'
                    "</d:prop></d:propstat></d:response>"
                    for href, ics in self.events.items()
                    if href.startswith(url)
                )
            )
        if method == "PUT" and url.startswith((HOME, SCHOOL)):
            exists = url in self.events
            if request.headers.get("if-none-match") == "*" and exists:
                return httpx.Response(412)
            self.events[url] = request.content.decode()
            return httpx.Response(204 if exists else 201)
        if method == "GET" and url in self.events:
            return httpx.Response(200, text=self.events[url], headers={"ETag": '"1"'})
        if method == "DELETE" and url in self.events:
            del self.events[url]
            return httpx.Response(204)
        return httpx.Response(404)

    def titles(self) -> list[str]:
        titles: list[str] = []
        for ics in self.events.values():
            calendar: Any = Calendar.from_ical(ics)  # icalendar is only partly typed
            titles += [str(e.get("SUMMARY")) for e in calendar.walk("VEVENT")]
        return sorted(titles)


@pytest.fixture
def icloud(
    monkeypatch: pytest.MonkeyPatch, fake_ai: AIServices, fake_llm: FakeLLM
) -> Iterator[FakeICloud]:
    fake = FakeICloud()
    monkeypatch.setattr(caldav, "transport_override", httpx.MockTransport(fake.handler))

    async def public_except_internal(url: str) -> None:
        if "internal" in url or "169.254" in url:
            raise BlockedAddressError("private")

    monkeypatch.setattr(caldav, "check_url", public_except_internal)
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield fake
    fake_ai.tools = saved
    fake_llm.tool_script = None


async def _connect(
    client: httpx.AsyncClient, world: World, actor: Actor, password: str = PASSWORD
) -> httpx.Response:
    await remove_family_calendar(client, world)
    return await client.post(
        "/api/v1/integrations/caldav",
        json={"username": USER, "password": password},
        headers=actor.headers,
    )


def _calls(*rounds: list[ToolCall]) -> Any:
    queue = list(rounds)

    def script(_m: Sequence[ChatMessage], _t: Sequence[ToolSpec]) -> list[ToolCall] | None:
        return queue.pop(0) if queue else None

    return script


async def _chat(client: httpx.AsyncClient, actor: Actor, content: str) -> dict[str, Any]:
    response = await client.post("/api/v1/chat", json={"content": content}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _tool_output(llm: FakeLLM) -> str:
    return "\n".join(m.content for m in llm.prompts[-1] if m.role == "tool")


async def _confirm(
    client: httpx.AsyncClient, actor: Actor, reply: dict[str, Any]
) -> dict[str, Any]:
    [pending] = (
        await client.get(
            "/api/v1/confirmations",
            params={"conversation_id": reply["conversation_id"]},
            headers=actor.headers,
        )
    ).json()
    done = await client.post(
        f"/api/v1/confirmations/{pending['id']}", json={"confirm": True}, headers=actor.headers
    )
    return done.json()


async def test_connecting_checks_the_password_and_stores_it_encrypted(
    world: World, icloud: FakeICloud, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        wrong = await _connect(client, world, world.alice, password="nope")
        child = await _connect(client, world, world.dan)
        ok = await _connect(client, world, world.alice)
    assert wrong.status_code == 502
    assert "didn't accept that username and password" in wrong.json()["error"]["message"]
    assert child.status_code == 403
    assert ok.status_code == 201, ok.text
    assert ok.json()["details"] == {
        "host": "caldav.icloud.com",
        "account": USER,
        "calendars": ["Home", "School"],
    }
    assert PASSWORD not in ok.text
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE integration_connections NO FORCE ROW LEVEL SECURITY"))
        ciphertext = (
            await conn.execute(
                text("SELECT secret_ciphertext FROM integration_connections WHERE kind = 'caldav'")
            )
        ).scalar_one()
        await conn.execute(text("ALTER TABLE integration_connections FORCE ROW LEVEL SECURITY"))
    assert PASSWORD.encode() not in bytes(ciphertext)


async def test_list_create_change_and_delete_events(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201

        fake_llm.tool_script = _calls(
            [ToolCall("calendar_list", {"start_date": "2026-12-28", "days": 7})]
        )
        await _chat(client, world.alice, "What's on this week?")
        listing = _tool_output(fake_llm)

        # Adding an event waits for the person's confirmation; then it goes to iCloud.
        fake_llm.tool_script = _calls(
            [ToolCall("calendar_create", {"title": "Dentist", "start": "2026-12-31T16:00"})]
        )
        asked = await _chat(client, world.alice, "Add the dentist")
        assert "Dentist" not in icloud.titles()  # nothing added before confirming
        created = (await _confirm(client, world.alice, asked))["message"]

        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_update",
                    {"event_id": f"caldav:{HOME}lesson-1.ics", "title": "Rosa regatta"},
                )
            ]
        )
        changed = await _confirm(client, world.alice, await _chat(client, world.alice, "Rename it"))

        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_delete",
                    {"event_id": f"caldav:{HOME}lesson-1.ics", "title": "Rosa regatta"},
                )
            ]
        )
        deleted = await _confirm(client, world.alice, await _chat(client, world.alice, "Delete it"))
    assert (
        "Tue 29 Dec 2026 17:00-18:00: Rosa rowing @ Boat club [Home]"
        f" (id: caldav:{HOME}lesson-1.ics)" in listing
    )
    assert created == "Done: Added “Dentist” on Thu 31 Dec 2026 16:00 to Home"
    assert changed["status"] == deleted["status"] == "success"
    assert icloud.titles() == ["Dentist"]


async def test_event_ids_outside_your_calendars_are_refused(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        before = len(icloud.requests)
        for forged in (
            "caldav:https://evil.example.com/steal.ics",
            "caldav:https://p55-caldav.icloud.com/999/calendars/home/other.ics",
            f"caldav:{HOME}",  # the calendar itself, not an event in it
        ):
            fake_llm.tool_script = _calls(
                [ToolCall("calendar_delete", {"event_id": forged, "title": "x"})]
            )
            result = await _confirm(client, world.alice, await _chat(client, world.alice, "delete"))
            assert result["status"] == "error", forged
            assert "isn't in one of your calendars" in result["message"], forged
    assert all(method != "DELETE" for method, _url, _auth in icloud.requests[before:])
    assert icloud.titles() == ["Rosa rowing"]


async def test_everyone_reads_the_family_calendar_and_children_cant_add(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        seen: dict[str, str] = {}
        for actor in (world.bob, world.dan):
            fake_llm.tool_script = _calls(
                [ToolCall("calendar_list", {"start_date": "2026-12-28", "days": 7})]
            )
            await _chat(client, actor, "What's on?")
            seen[actor.name] = _tool_output(fake_llm)
        offered = fake_llm.tools_offered[-1]
        dans = await client.get("/api/v1/calendar/writable", headers=world.dan.headers)
    assert "Rosa rowing" in seen["bob"]
    assert "Rosa rowing" in seen["dan"]
    assert "calendar_create" not in offered  # Dan's turn: children only read
    assert dans.status_code == 403 or dans.json() == []


async def test_redirects_are_checked_and_the_password_stays_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), "authorization" in request.headers))
        if request.url.host == "caldav.example.com":
            return httpx.Response(302, headers={"Location": "https://elsewhere.example.org/dav/"})
        if request.url.host == "elsewhere.example.org":
            return httpx.Response(302, headers={"Location": "https://internal.example.org/dav/"})
        return httpx.Response(404)

    async def guard(url: str) -> None:
        if "internal" in url:
            raise BlockedAddressError("private")

    monkeypatch.setattr(caldav, "transport_override", httpx.MockTransport(handler))
    monkeypatch.setattr(caldav, "check_url", guard)
    account = caldav.Account("https://caldav.example.com/", "u", "secret")
    with pytest.raises(caldav.CalDavError, match="isn't allowed"):
        await caldav.discover(account)
    # The password went to the account's own domain only, and the private hop was never made.
    assert seen == [
        ("https://caldav.example.com/", True),
        ("https://elsewhere.example.org/dav/", False),
    ]
    with pytest.raises(caldav.CalDavError, match="must use https"):
        await caldav.discover(caldav.Account("http://caldav.example.com/", "u", "p"))


async def test_choosing_where_new_events_go(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        before = (await client.get("/api/v1/calendar/writable", headers=world.alice.headers)).json()
        school = next(c["key"] for c in before if c["name"] == "School")
        dans = await client.put(
            "/api/v1/calendar/default", json={"key": school}, headers=world.dan.headers
        )
        chosen = await client.put(
            "/api/v1/calendar/default", json={"key": school}, headers=world.alice.headers
        )
        # With no calendar named, the event goes to the chosen default, and says so.
        fake_llm.tool_script = _calls(
            [ToolCall("calendar_create", {"title": "Parents evening", "start": "2027-01-07T18:00"})]
        )
        asked = await _chat(client, world.alice, "Add parents evening on the 7th at 6pm")
        context = fake_llm.last_context_text
        done = await _confirm(client, world.alice, asked)
    assert [(c["name"], c["is_default"]) for c in before] == [("Home", True), ("School", False)]
    assert dans.status_code == 403  # children don't change the family calendar
    assert [(c["name"], c["is_default"]) for c in chosen.json()] == [
        ("School", True),
        ("Home", False),
    ]
    assert "Calendars you can add events to: School (default), Home." in context
    assert done["message"] == "Done: Added “Parents evening” on Thu 07 Jan 2027 18:00 to School"
    assert any(url.startswith(SCHOOL) for url in icloud.events)


HALF_TERM = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:half-term
DTSTART;VALUE=DATE:20270531
DTEND;VALUE=DATE:20270605
SUMMARY:School holidays
END:VEVENT
END:VCALENDAR
"""


async def test_cleaning_up_a_calendar_months_ahead(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    """One calendar listed two years ahead, and several events deleted with one confirmation:
    by id, or by title and day when the id has gone from the chat. A made-up id that
    matches no event deletes nothing."""
    icloud.events[f"{SCHOOL}half-term.ics"] = HALF_TERM
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        fake_llm.tool_script = _calls([ToolCall("calendar_list", {"calendar": "school"})])
        await _chat(client, world.alice, "What's in the School calendar?")
        listing = _tool_output(fake_llm)

        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_delete",
                    {
                        "events": [
                            # Its id no longer in the chat: found by title and day.
                            {"title": "School holidays: 31 May to 4 June", "day": "2027-05-31"},
                            {"event_id": f"caldav:{HOME}lesson-1.ics", "title": "Rosa rowing"},
                            {"event_id": "school-holiday-christmas-2026", "title": "Made up"},
                        ]
                    },
                )
            ]
        )
        asked = await _chat(client, world.alice, "Delete them all")
        pending = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        result = await _confirm(client, world.alice, asked)
    # Half-term is five months away, and the year is shown.
    assert (
        f"Mon 31 May 2027 to Fri 04 Jun 2027 (all day, 5 days): School holidays [School]"
        f" (id: caldav:{SCHOOL}half-term.ics)" in listing
    )
    assert "Rosa rowing" not in listing  # only the School calendar
    assert len(pending) == 1 and "Delete 3 events" in pending[0]["summary"]
    assert result["status"] == "success"
    assert icloud.titles() == []


async def test_adding_a_year_of_term_dates_in_one_go(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    """Several events in one call and one confirmation; holidays are all-day spans."""
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_create",
                    {
                        "calendar": "School",
                        "events": [
                            {"title": "Back to School", "day": "2027-01-05"},
                            {
                                "title": "School Holidays: Autumn Half Term",
                                "day": "2027-10-18",
                                "end_day": "2027-10-29",
                            },
                            {"title": "Assembly", "start": "2027-01-06T09:00"},
                        ],
                    },
                )
            ]
        )
        asked = await _chat(client, world.alice, "Add the term dates")
        pending = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        assert sorted(icloud.titles()) == ["Rosa rowing"]  # nothing before confirming
        done = await _confirm(client, world.alice, asked)
        fake_llm.tool_script = _calls([ToolCall("calendar_list", {"calendar": "school"})])
        await _chat(client, world.alice, "What's in the School calendar?")
        listing = _tool_output(fake_llm)
    assert len(pending) == 1 and pending[0]["summary"].startswith("Add 3 events to School")
    assert done["status"] == "success"
    assert sorted(icloud.titles()) == [
        "Assembly",
        "Back to School",
        "Rosa rowing",
        "School Holidays: Autumn Half Term",
    ]
    half_term = next(ics for ics in icloud.events.values() if "Half Term" in ics)
    assert "DTSTART;VALUE=DATE:20271018" in half_term
    assert "DTEND;VALUE=DATE:20271030" in half_term  # the day after the last day
    assert "Mon 18 Oct 2027 to Fri 29 Oct 2027 (all day, 12 days)" in listing
    assert "Tue 05 Jan 2027 (all day): Back to School [School]" in listing


async def test_a_weekly_club_for_a_term_is_one_repeating_event(
    world: World, icloud: FakeICloud, fake_llm: FakeLLM
) -> None:
    """Weekly until the end of term, skipping half-term: one event, not one per week."""
    async with world.client() as client:
        assert (await _connect(client, world, world.alice)).status_code == 201
        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_create",
                    {
                        "calendar": "School",
                        "title": "Rosa Rowing: Boat Club (pick-up)",
                        "start": "2027-01-11T15:35",
                        "duration_minutes": 145,
                        "repeat": "weekly",
                        "repeat_until": "2027-03-22",
                        "skip_days": ["2027-02-15"],
                    },
                )
            ]
        )
        asked = await _chat(client, world.alice, "Add Rosa's Monday rowing for the term")
        pending = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        done = await _confirm(client, world.alice, asked)
        fake_llm.tool_script = _calls(
            [ToolCall("calendar_list", {"start_date": "2027-02-08", "days": 15})]
        )
        await _chat(client, world.alice, "What's on in February?")
        listing = _tool_output(fake_llm)
    assert "every Monday at 15:35" in pending[0]["summary"]
    assert "until Mon 22 Mar 2027" in pending[0]["summary"]
    assert done["status"] == "success"
    [ics] = [ics for ics in icloud.events.values() if "Boat Club" in ics]
    assert "RRULE:FREQ=WEEKLY;UNTIL=20270322T235959Z" in ics
    assert "EXDATE" in ics and "20270215T153500" in ics
    assert (
        "Mon 08 Feb 2027 15:35-18:00: Rosa Rowing: Boat Club (pick-up) [School] (repeats)"
        in listing
    )
    assert "Mon 22 Feb 2027 15:35-18:00" in listing
    assert "Mon 15 Feb 2027" not in listing  # half-term
