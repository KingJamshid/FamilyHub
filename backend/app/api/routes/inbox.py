"""The family inbox (ADR 0010): which mailbox is scanned, and reviewing suggestions.

Parents only (tasks.assign, never children). A suggestion becomes a task or a calendar
entry only when a parent accepts it here.
"""

import uuid
from dataclasses import asdict
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.database.entities import InboxItem
from app.inbox import profile
from app.inbox import service as inbox
from app.integrations import microsoft
from app.models.services import AIServices
from app.tools.base import ToolContext

router = APIRouter(tags=["inbox"])


class SourceOut(BaseModel):
    connection_id: uuid.UUID
    name: str
    enabled: bool
    scanned_at: datetime | None
    connected_by: str
    mine: bool  # whether the caller can switch scanning on or off (any parent)
    last_error: str | None


class SetSource(RequestModel):
    enabled: bool


class ItemOut(BaseModel):
    id: uuid.UUID
    source: str
    kind: str
    title: str
    details: str
    due_on: date | None
    starts_at: datetime | None
    ends_at: datetime | None
    all_day: bool
    location: str
    concerns: str
    sender: str
    subject: str
    received_at: datetime | None
    link: str | None
    status: str
    result: str | None


class Accept(RequestModel):
    as_: Literal["task", "event"] = Field(alias="as")
    assignee_membership_id: uuid.UUID | None = None
    title: str | None = Field(default=None, max_length=200)


class ScanOut(BaseModel):
    read: int
    suggested: int


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


def _out(item: InboxItem) -> ItemOut:
    return ItemOut(
        id=item.id,
        source=item.source,
        kind=item.kind,
        title=item.title,
        details=item.details,
        due_on=item.due_on,
        starts_at=item.starts_at,
        ends_at=item.ends_at,
        all_day=item.all_day,
        location=item.location,
        concerns=item.concerns,
        sender=item.sender,
        subject=item.subject,
        received_at=item.received_at,
        # Links saved before the deep-link fix are rebuilt from the email's id.
        link=microsoft.outlook_link(item.link, item.message_ref)
        if item.link and "/owa/?ItemID=" in item.link
        else item.link,
        status=item.status,
        result=item.result,
    )


class PersonIn(RequestModel):
    name: str = Field(min_length=1, max_length=80)
    about: str = Field(default="", max_length=profile.MAX_ABOUT)


class ProfileIn(RequestModel):
    people: list[PersonIn] = Field(default_factory=list[PersonIn], max_length=profile.MAX_PEOPLE)
    notes: str = Field(default="", max_length=profile.MAX_NOTES)


class PersonOut(BaseModel):
    name: str
    about: str


class ProfileOut(BaseModel):
    people: list[PersonOut]
    notes: str


async def _profile_out(session: DbSession, ctx: CurrentTenant) -> ProfileOut:
    """Everyone in the family (filled in or not), then anyone else described."""
    saved = await profile.get_profile(session, ctx)
    about = {p.name.casefold(): p for p in saved.people}
    members = await inbox.first_names(session, ctx)
    people = [
        PersonOut(name=n, about=about.pop(n.casefold()).about if n.casefold() in about else "")
        for n in members
    ]
    people += [PersonOut(name=p.name, about=p.about) for p in about.values()]
    return ProfileOut(people=people, notes=saved.notes)


@router.get("/inbox/profile")
async def family_profile(session: DbSession, ctx: CurrentTenant) -> ProfileOut:
    """What the family is like, so suggestions are only what applies (parents)."""
    inbox.require_parent(ctx)
    return await _profile_out(session, ctx)


@router.put("/inbox/profile")
async def set_family_profile(body: ProfileIn, session: DbSession, ctx: CurrentTenant) -> ProfileOut:
    inbox.require_parent(ctx)
    await profile.set_profile(
        session,
        ctx,
        profile.FamilyProfile([profile.Person(p.name, p.about) for p in body.people], body.notes),
    )
    return await _profile_out(session, ctx)


@router.get("/inbox/sources")
async def sources(session: DbSession, ctx: CurrentTenant) -> list[SourceOut]:
    return [SourceOut(**asdict(s)) for s in await inbox.list_sources(session, ctx)]


@router.put("/inbox/sources/{connection_id}")
async def set_source(
    connection_id: uuid.UUID, body: SetSource, session: DbSession, ctx: CurrentTenant
) -> list[SourceOut]:
    await inbox.set_source(session, ctx, connection_id, body.enabled)
    return [SourceOut(**asdict(s)) for s in await inbox.list_sources(session, ctx)]


@router.post("/inbox/sources/{connection_id}/scan")
async def scan_now(
    connection_id: uuid.UUID,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ScanOut:
    result = await inbox.scan_for_family(engine, settings, _ai(request), ctx, connection_id)
    return ScanOut(read=result.read, suggested=result.suggested)


@router.get("/inbox/items")
async def items(
    session: DbSession,
    ctx: CurrentTenant,
    status: Literal["suggested", "accepted", "dismissed"] = "suggested",
) -> list[ItemOut]:
    return [_out(i) for i in await inbox.list_items(session, ctx, status)]


@router.post("/inbox/items/{item_id}/accept")
async def accept(
    item_id: uuid.UUID,
    body: Accept,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> ItemOut:
    if body.as_ == "event":
        tool_ctx = ToolContext(engine, ctx, settings, _ai(request).secrets)
        item, _done = await inbox.accept_as_event(session, ctx, tool_ctx, item_id)
    else:
        item = await inbox.accept_as_task(
            session,
            ctx,
            item_id,
            assignee_membership_id=body.assignee_membership_id,
            title=body.title,
        )
    return _out(item)


@router.post("/inbox/items/{item_id}/dismiss")
async def dismiss(item_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> ItemOut:
    return _out(await inbox.dismiss(session, ctx, item_id))


@router.post("/inbox/items/{item_id}/restore")
async def restore(item_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> ItemOut:
    """Put a dismissed suggestion back on the list."""
    return _out(await inbox.restore(session, ctx, item_id))


class EmailOut(BaseModel):
    subject: str
    sender: str
    to: str
    received_at: datetime | None
    body: str  # plain text
    has_attachments: bool
    link: str | None


@router.get("/inbox/items/{item_id}/email")
async def view_email(
    item_id: uuid.UUID,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> EmailOut:
    """The email a suggestion came from, read from Outlook now (parents only, not stored)."""
    email = await inbox.view_email(engine, settings, _ai(request), ctx, item_id)
    return EmailOut(**asdict(email))
