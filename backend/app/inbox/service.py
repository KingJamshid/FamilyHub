"""The family inbox (ADR 0010): scanning the family mailbox, suggestions, and review.

* A parent marks their connected Outlook mailbox "scan for the family checklist". Jarvis
  then reads its inbox every SCAN_MINUTES, as that parent, and turns what needs doing
  into suggestions. Each message is read once (InboxMessage records the id).
* Both parents (members with tasks.assign who aren't children) see the suggestions and
  accept (as a task for someone, or a calendar entry) or dismiss them. Nothing is
  created without that review.
* Only the extracted items, sender, subject, time and a link to the email are stored.
"""

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from urllib.parse import quote

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.calendar_context import calendar_names
from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.conversations.service import cloud_policy
from app.database.entities import (
    InboxItem,
    InboxMessage,
    InboxSource,
    IntegrationConnection,
    Role,
    TaskList,
    Tenant,
    TenantMembership,
    User,
)
from app.database.session import transaction
from app.inbox.attachments import read_attachments
from app.inbox.extract import Extracted, Message, extract
from app.inbox.links import pick_links, read_links
from app.inbox.profile import get_link_domains, get_profile
from app.integrations import family, ical, microsoft
from app.models.cloud import tenant_cloud
from app.models.router import ModelChoice, ModelNotConfiguredError
from app.models.services import AIServices
from app.scheduler.jobs import enqueue
from app.tasks import service as tasks
from app.tasks.recurrence import zone
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.tools.calendar import CreateEventArgs, create_event

logger = structlog.get_logger(__name__)

INBOX_JOB = "inbox.scan"
SCAN_MINUTES = 20
FIRST_SCAN_DAYS = 7  # when a mailbox is first switched on, read the last week
PAGE = 25  # emails read per scan; the rest wait for the next one


class InboxError(AppError):
    code = "INBOX_ERROR"
    message = "That couldn't be done."


def is_parent(ctx: TenantContext) -> bool:
    return ctx.has(P.TASKS_ASSIGN) and not ctx.is_child


def require_parent(ctx: TenantContext) -> None:
    if not is_parent(ctx):
        raise PermissionDeniedError


# --- Sources ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Source:
    connection_id: uuid.UUID
    name: str
    enabled: bool
    scanned_at: datetime | None
    connected_by: str  # the parent whose Outlook connection it is
    mine: bool  # whether the caller can switch scanning on or off (any parent)
    last_error: str | None = None


async def _own_mailbox(
    session: AsyncSession, ctx: TenantContext, connection_id: uuid.UUID
) -> IntegrationConnection:
    connection = (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == connection_id,
                IntegrationConnection.tenant_id == ctx.tenant_id,
                IntegrationConnection.visibility == "family_shared",
                IntegrationConnection.kind == "microsoft",
            )
        )
    ).scalar_one_or_none()
    if connection is None:
        raise NotFoundError
    return connection


async def list_sources(session: AsyncSession, ctx: TenantContext) -> list[Source]:
    """The family's email account (if it's Outlook), scanned or not. Any parent can switch
    scanning on or off: it's the family's mailbox, not one person's."""
    require_parent(ctx)
    shared = list(
        (await session.execute(select(InboxSource).order_by(InboxSource.created_at))).scalars()
    )
    rows = await session.execute(
        select(TenantMembership.id, User.display_name).join(
            User, User.id == TenantMembership.user_id
        )
    )
    names: dict[uuid.UUID, str] = {row[0]: row[1] for row in rows}
    found = [
        Source(
            r.connection_id,
            r.name,
            r.enabled,
            r.scanned_at,
            names.get(r.owner_membership_id, "a parent"),
            True,  # any parent can switch it on or off
            r.last_error,
        )
        for r in shared
    ]
    listed = {r.connection_id for r in shared}
    email = (await family.family_accounts(session, ctx)).email
    if email is not None and email.kind == "microsoft" and email.id not in listed:
        found.append(
            Source(
                email.id,
                email.display_name,
                False,
                None,
                names.get(email.created_by_membership_id, "a parent"),
                True,
            )
        )
    return found


async def _source(session: AsyncSession, connection_id: uuid.UUID) -> InboxSource | None:
    return (
        await session.execute(select(InboxSource).where(InboxSource.connection_id == connection_id))
    ).scalar_one_or_none()


async def set_source(
    session: AsyncSession, ctx: TenantContext, connection_id: uuid.UUID, enabled: bool
) -> None:
    require_parent(ctx)
    connection = await _own_mailbox(session, ctx, connection_id)
    config = dict(connection.config)
    config["inbox"] = enabled
    if enabled:
        if not config.get("inbox_since"):
            since = datetime.now(UTC) - timedelta(days=FIRST_SCAN_DAYS)
            config["inbox_since"] = since.isoformat()
        # A new chain of scans; an older one (switched off and on) stops by itself.
        config["inbox_chain"] = str(uuid.uuid4())
        await enqueue(
            session,
            ctx,
            INBOX_JOB,
            {"connection_id": str(connection.id), "chain": config["inbox_chain"]},
        )
    connection.config = config
    shared = await _source(session, connection.id)
    if shared is None:
        shared = InboxSource(
            tenant_id=ctx.tenant_id,
            connection_id=connection.id,
            owner_membership_id=ctx.membership_id,
            name=connection.display_name,
        )
        session.add(shared)
    shared.enabled, shared.name = enabled, connection.display_name
    await record(
        session,
        ctx,
        "inbox.source_enabled" if enabled else "inbox.source_disabled",
        resource_type="integration_connection",
        resource_id=connection.id,
    )
    await session.flush()


# --- Scanning --------------------------------------------------------------------------


async def first_names(session: AsyncSession, ctx: TenantContext) -> list[str]:
    """The family's members by first name."""
    names = (
        await session.execute(
            select(User.display_name)
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
                TenantMembership.is_screen.is_(False),
            )
        )
    ).scalars()
    return sorted({n.split(" ")[0] for n in names if n})


async def member_names(session: AsyncSession, ctx: TenantContext) -> list[str]:
    """Members, plus other people the family's calendars mention."""
    members = await first_names(session, ctx)
    return members + calendar_names(ctx, members)


async def family_model(
    session: AsyncSession, ctx: TenantContext, settings: Settings, ai: AIServices
) -> ModelChoice:
    """The family's cloud model when it allows cloud AI for everything, else the local one."""
    cloud = await tenant_cloud(session, ctx, settings, ai.secrets, ai.cloud)
    if cloud is not None and await cloud_policy(session, ctx) == "all":
        return ModelChoice(cloud[0], cloud[1], "inbox: the family allows cloud AI for everything")
    return ai.router.choose()


def dedupe_key(item: Extracted) -> str:
    when = item.due_date or (item.start.date() if item.start else None)
    text = " ".join(ical.words(item.title))
    return hashlib.sha256(f"{text}|{when}".encode()).hexdigest()


def _local(moment: datetime | None, tz: tzinfo) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


async def _email_messages(
    settings: Settings,
    ai: AIServices,
    ctx: TenantContext,
    engine: AsyncEngine,
    connection: IntegrationConnection,
) -> list[Message]:
    graph = microsoft.GraphClient(settings, ai.secrets, ctx, engine, connection.id)
    since = str(connection.config.get("inbox_since") or "")
    params: dict[str, Any] = {
        "$select": "id,subject,from,receivedDateTime,body,webLink,hasAttachments",
        "$orderby": "receivedDateTime asc",
        "$top": PAGE,
    }
    if since:
        params["$filter"] = f"receivedDateTime ge {since.replace('+00:00', 'Z')}"
    data = await graph.request(
        "GET",
        "/me/mailFolders/inbox/messages",
        params=params,
        headers={"Prefer": f'outlook.body-content-type="text", {microsoft.IMMUTABLE_IDS}'},
    )
    found: list[Message] = []
    for item in microsoft.objects(microsoft.obj(data).get("value")):
        address = microsoft.obj(microsoft.obj(item.get("from")).get("emailAddress"))
        name, email = str(address.get("name", "")), str(address.get("address", ""))
        received = item.get("receivedDateTime")
        found.append(
            Message(
                source="email",
                ref=str(item.get("id")),
                sender=(f"{name} <{email}>" if name and email else email or name)[:200],
                subject=str(item.get("subject") or "(no subject)")[:300],
                received_at=datetime.fromisoformat(str(received).replace("Z", "+00:00"))
                if received
                else None,
                body=str(microsoft.obj(item.get("body")).get("content", "")),
                link=microsoft.outlook_link(item.get("webLink"), str(item.get("id"))),
                has_attachments=bool(item.get("hasAttachments")),
            )
        )
    return found


@dataclass(frozen=True, slots=True)
class ScanResult:
    read: int
    suggested: int


async def scan(
    engine: AsyncEngine,
    settings: Settings,
    ai: AIServices,
    ctx: TenantContext,
    connection_id: uuid.UUID,
) -> ScanResult:
    """Read new emails in the mailbox and add what needs doing as suggestions."""
    async with tenant_transaction(engine, ctx) as session:
        connection = await _own_mailbox(session, ctx, connection_id)
        if not connection.config.get("inbox"):
            return ScanResult(0, 0)
        choice = await family_model(session, ctx, settings, ai)
        members = await member_names(session, ctx)
        about = (await get_profile(session, ctx)).describe()
        link_domains = await get_link_domains(session, ctx)
        tz = zone(
            (
                await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
            ).scalar_one()
        )
    messages = await _email_messages(settings, ai, ctx, engine, connection)
    read = suggested = 0
    latest: datetime | None = None
    for message in messages:
        async with tenant_transaction(engine, ctx) as session:
            seen = (
                await session.execute(
                    select(InboxMessage.id).where(
                        InboxMessage.source == message.source,
                        InboxMessage.message_ref == message.ref,
                    )
                )
            ).first()
        if seen is None:
            if message.has_attachments:
                graph = microsoft.GraphClient(settings, ai.secrets, ctx, engine, connection_id)
                found = await read_attachments(graph, message.ref)
                message = replace(message, attachments=tuple(found))
            urls = pick_links(message.body, link_domains)
            if urls:
                pages = await read_links(urls, link_domains)
                message = replace(message, pages=tuple(pages))
            # A model error stops the scan; this message is tried again next time.
            items = await extract(choice, message, datetime.now(tz).date(), members, about)
            async with tenant_transaction(engine, ctx) as session:
                added = await _store(session, ctx, message, items, tz, connection_id)
                session.add(
                    InboxMessage(
                        tenant_id=ctx.tenant_id,
                        source=message.source,
                        message_ref=message.ref,
                        received_at=message.received_at,
                        items_found=added,
                    )
                )
            read += 1
            suggested += added
        if message.received_at and (latest is None or message.received_at > latest):
            latest = message.received_at
    async with tenant_transaction(engine, ctx) as session:
        connection = await _own_mailbox(session, ctx, connection_id)
        config = dict(connection.config)
        if latest is not None:
            config["inbox_since"] = latest.isoformat()
        config["inbox_scanned_at"] = datetime.now(UTC).isoformat()
        connection.config = config
        shared = await _source(session, connection_id)
        if shared is not None:
            shared.scanned_at, shared.last_error = datetime.now(UTC), None
    logger.info("inbox_scanned", read=read, suggested=suggested, model=choice.label)
    return ScanResult(read, suggested)


async def _store(
    session: AsyncSession,
    ctx: TenantContext,
    message: Message,
    items: Sequence[Extracted],
    tz: tzinfo,
    connection_id: uuid.UUID | None = None,
) -> int:
    added = 0
    for item in items:
        key = dedupe_key(item)
        exists = (
            await session.execute(select(InboxItem.id).where(InboxItem.dedupe_key == key))
        ).first()
        if exists is not None:
            continue  # the same thing from another message (a reminder, or by WhatsApp too)
        session.add(
            InboxItem(
                tenant_id=ctx.tenant_id,
                source=message.source,
                sender=message.sender,
                subject=message.subject,
                received_at=message.received_at,
                link=message.link,
                message_ref=message.ref,
                mailbox_connection_id=connection_id,
                mailbox_owner_membership_id=ctx.membership_id if connection_id else None,
                kind=item.kind,
                title=item.title,
                details=item.details,
                due_on=item.due_date,
                starts_at=_local(item.start, tz),
                ends_at=_local(item.end, tz),
                all_day=item.all_day,
                location=item.location,
                concerns=item.concerns,
                confidence=item.confidence,
                dedupe_key=key,
            )
        )
        await session.flush()
        added += 1
    return added


async def scan_for_family(
    engine: AsyncEngine,
    settings: Settings,
    ai: AIServices,
    ctx: TenantContext,
    connection_id: uuid.UUID,
) -> ScanResult:
    """ "Scan now" from any parent: the scan runs as the parent who connected the mailbox
    (their connection, their permissions), and is audited as the one who asked."""
    require_parent(ctx)
    async with tenant_transaction(engine, ctx) as session:
        shared = await _source(session, connection_id)
        if shared is None or not shared.enabled:
            raise NotFoundError
        owner_membership = shared.owner_membership_id
        user_id = (
            await session.execute(
                select(TenantMembership.user_id).where(TenantMembership.id == owner_membership)
            )
        ).scalar()
        await record(
            session,
            ctx,
            "inbox.scan_requested",
            resource_type="integration_connection",
            resource_id=connection_id,
        )
    if user_id is None:
        raise InboxError("The parent who connected this mailbox has left the family.")
    if owner_membership == ctx.membership_id:
        owner: TenantContext | None = ctx
    else:
        async with transaction(engine) as session:
            owner = await resolve_tenant_context(session, UserContext(user_id, None), ctx.tenant_id)
    if owner is None or owner.membership_id != owner_membership:
        raise InboxError("The parent who connected this mailbox has left the family.")
    try:
        return await scan(engine, settings, ai, owner, connection_id)
    except microsoft.MicrosoftError as exc:
        async with tenant_transaction(engine, ctx) as session:
            row = await _source(session, connection_id)
            if row is not None:
                row.last_error = exc.message[:300]
        raise InboxError(f"Outlook didn't answer: {exc.message}") from exc


def scan_handler(engine: AsyncEngine, settings: Settings, ai: Any) -> Any:
    """The background job: scan, then queue the next scan (while still switched on)."""

    async def handle(session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        connection_id = uuid.UUID(str(payload["connection_id"]))
        connection = (
            await session.execute(
                select(IntegrationConnection).where(IntegrationConnection.id == connection_id)
            )
        ).scalar_one_or_none()
        if (
            connection is None
            or not connection.config.get("inbox")
            or connection.config.get("inbox_chain") != payload.get("chain")
        ):
            return  # switched off, or replaced by a newer chain
        try:
            await scan(engine, settings, ai(), ctx, connection_id)
        except (microsoft.MicrosoftError, ModelNotConfiguredError, Exception):
            logger.warning("inbox_scan_failed", exc_info=True)
        await enqueue(
            session,
            ctx,
            INBOX_JOB,
            dict(payload),
            run_at=datetime.now(UTC) + timedelta(minutes=SCAN_MINUTES),
        )

    return handle


# --- Review ----------------------------------------------------------------------------


async def list_items(session: AsyncSession, ctx: TenantContext, status: str) -> list[InboxItem]:
    require_parent(ctx)
    order = (
        # Dismissed: the most recently dismissed first, to undo a mistake.
        (InboxItem.decided_at.desc().nulls_last(),)
        if status == "dismissed"
        else (
            InboxItem.due_on.asc().nulls_last(),
            InboxItem.starts_at.asc().nulls_last(),
            InboxItem.created_at,
        )
    )
    rows = await session.execute(
        select(InboxItem).where(InboxItem.status == status).order_by(*order).limit(200)
    )
    return list(rows.scalars())


async def _item(session: AsyncSession, item_id: uuid.UUID) -> InboxItem:
    item = (
        await session.execute(select(InboxItem).where(InboxItem.id == item_id))
    ).scalar_one_or_none()
    if item is None:
        raise NotFoundError
    if item.status != "suggested":
        raise InboxError("That has already been dealt with.")
    return item


async def dismiss(session: AsyncSession, ctx: TenantContext, item_id: uuid.UUID) -> InboxItem:
    require_parent(ctx)
    item = await _item(session, item_id)
    item.status, item.decided_by_membership_id = "dismissed", ctx.membership_id
    item.decided_at = datetime.now(UTC)
    await record(session, ctx, "inbox.dismissed", resource_type="inbox_item", resource_id=item.id)
    await session.flush()
    return item


async def restore(session: AsyncSession, ctx: TenantContext, item_id: uuid.UUID) -> InboxItem:
    """A dismissed suggestion back on the list (any parent). While it's dismissed, the same
    thing arriving again is skipped as a repeat; restoring it is how to get it back."""
    require_parent(ctx)
    item = (
        await session.execute(select(InboxItem).where(InboxItem.id == item_id))
    ).scalar_one_or_none()
    if item is None:
        raise NotFoundError
    if item.status != "dismissed":
        raise InboxError("Only a dismissed suggestion can be restored.")
    item.status, item.decided_by_membership_id, item.decided_at = "suggested", None, None
    await record(session, ctx, "inbox.restored", resource_type="inbox_item", resource_id=item.id)
    await session.flush()
    return item


async def _family_list(session: AsyncSession, ctx: TenantContext) -> uuid.UUID:
    await tasks.ensure_default_lists(session, ctx)
    found = (
        await session.execute(
            select(TaskList.id).where(
                TaskList.visibility == "family_shared", TaskList.archived_at.is_(None)
            )
        )
    ).scalar()
    if found is None:
        raise InboxError("There's no family task list to add it to.")
    return found


async def accept_as_task(
    session: AsyncSession,
    ctx: TenantContext,
    item_id: uuid.UUID,
    *,
    assignee_membership_id: uuid.UUID | None,
    title: str | None,
) -> InboxItem:
    require_parent(ctx)
    item = await _item(session, item_id)
    tz_name = (
        await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    due = item.due_on or (item.starts_at.date() if item.starts_at else None)
    due_at = datetime.combine(due, time(18, 0), tzinfo=zone(tz_name)) if due else None
    # Is the person it's for a child? (Their task goes in their own list.)
    for_child = bool(
        assignee_membership_id
        and (
            await session.execute(
                select(Role.is_child)
                .join(TenantMembership, TenantMembership.role_id == Role.id)
                .where(TenantMembership.id == assignee_membership_id)
            )
        ).scalar()
    )
    # Where it came from; the task shows the email itself ("View email"), not a raw link.
    source = f"From {item.sender}: {item.subject}"
    task = await tasks.create_task(
        session,
        ctx,
        # A child's task goes in their own list; anyone else's in the family list.
        list_id=None if for_child else await _family_list(session, ctx),
        title=(title or item.title)[:200],
        description=f"{item.details}\n\n{source}".strip(),
        assignee_membership_id=assignee_membership_id,
        due_at=due_at,
    )
    item.status, item.decided_by_membership_id = "accepted", ctx.membership_id
    item.decided_at, item.result = datetime.now(UTC), f"task:{task.id}"
    await record(session, ctx, "inbox.accepted", resource_type="inbox_item", resource_id=item.id)
    await session.flush()
    return item


async def accept_as_event(
    session: AsyncSession, ctx: TenantContext, tool_ctx: ToolContext, item_id: uuid.UUID
) -> tuple[InboxItem, str]:
    """Into the person's default calendar. Accepting here is the confirmation."""
    require_parent(ctx)
    item = await _item(session, item_id)
    if item.starts_at is None or item.all_day:
        raise InboxError("Only entries with a start time can go in the calendar for now.")
    minutes = 60
    if item.ends_at and item.ends_at > item.starts_at:
        minutes = min(int((item.ends_at - item.starts_at).total_seconds() // 60), 24 * 60)
    result = await create_event(
        tool_ctx,
        CreateEventArgs(
            title=item.title,
            start=item.starts_at,
            duration_minutes=max(minutes, 5),
            location=item.location or None,
        ),
    )
    if not result.ok:
        raise InboxError(result.content)
    item.status, item.decided_by_membership_id = "accepted", ctx.membership_id
    item.decided_at, item.result = datetime.now(UTC), (result.done or "Added to the calendar")[:300]
    await record(session, ctx, "inbox.accepted", resource_type="inbox_item", resource_id=item.id)
    await session.flush()
    return item, result.done or "Added to the calendar"


def due_label(item: InboxItem) -> date | None:
    return item.due_on or (item.starts_at.date() if item.starts_at else None)


# --- Viewing the email behind a suggestion ----------------------------------------------

MAX_VIEW_CHARS = 50_000


@dataclass(frozen=True, slots=True)
class EmailView:
    subject: str
    sender: str
    to: str
    received_at: datetime | None
    body: str
    has_attachments: bool
    link: str | None


def _addresses(value: Any) -> str:
    people: list[str] = []
    for entry in microsoft.objects(value):
        address = microsoft.obj(entry.get("emailAddress"))
        name, email = str(address.get("name", "")), str(address.get("address", ""))
        people.append(f"{name} <{email}>" if name and email and name != email else email or name)
    return ", ".join(p for p in people if p)


async def view_email(
    engine: AsyncEngine, settings: Settings, ai: AIServices, ctx: TenantContext, item_id: uuid.UUID
) -> EmailView:
    """The email a suggestion came from, fetched from Outlook now and not stored.

    Parents only, and only emails that produced a suggestion, so this can't be used to
    browse the mailbox. It's read with the mailbox owner's connection (the family
    mailbox), and each view is audited."""
    require_parent(ctx)
    async with tenant_transaction(engine, ctx) as session:
        item = (
            await session.execute(select(InboxItem).where(InboxItem.id == item_id))
        ).scalar_one_or_none()
        if item is None or item.source != "email":
            raise NotFoundError
        connection_id, owner_membership = (
            item.mailbox_connection_id,
            item.mailbox_owner_membership_id,
        )
        user_id = (
            (
                await session.execute(
                    select(TenantMembership.user_id).where(TenantMembership.id == owner_membership)
                )
            ).scalar()
            if owner_membership
            else None
        )
        await record(
            session, ctx, "inbox.email_viewed", resource_type="inbox_item", resource_id=item.id
        )
    if connection_id is not None and user_id is not None:
        # Read as the mailbox's owner: their private connection, the family mailbox.
        async with transaction(engine) as session:
            owner = await resolve_tenant_context(session, UserContext(user_id, None), ctx.tenant_id)
        if owner is not None and owner.membership_id == owner_membership:
            graph = microsoft.GraphClient(settings, ai.secrets, owner, engine, connection_id)
            try:
                data = microsoft.obj(
                    await graph.request(
                        "GET",
                        f"/me/messages/{quote(item.message_ref, safe='')}",
                        params={
                            "$select": "subject,from,toRecipients,receivedDateTime,"
                            "body,hasAttachments,webLink"
                        },
                        headers={
                            "Prefer": f'outlook.body-content-type="text", {microsoft.IMMUTABLE_IDS}'
                        },
                    )
                )
            except microsoft.MicrosoftError:
                data = None
            if data:
                received = data.get("receivedDateTime")
                return EmailView(
                    subject=str(data.get("subject") or "(no subject)"),
                    sender=_addresses([data.get("from")]),
                    to=_addresses(data.get("toRecipients")),
                    received_at=datetime.fromisoformat(str(received).replace("Z", "+00:00"))
                    if received
                    else None,
                    body=str(microsoft.obj(data.get("body")).get("content", ""))[:MAX_VIEW_CHARS],
                    has_attachments=bool(data.get("hasAttachments")),
                    link=microsoft.outlook_link(data.get("webLink"), item.message_ref),
                )
    raise InboxError(
        "That email couldn't be read from the family mailbox. It may have been deleted, or"
        " the mailbox has been disconnected."
    )


# --- WhatsApp: forwards to Jarvis, and the family group ----------------------------------


async def suggest_from_message(
    engine: AsyncEngine, settings: Settings, ai: AIServices, ctx: TenantContext, message: Message
) -> list[str]:
    """What needs doing in one WhatsApp message, added as suggestions for the parents to
    review. Returns the new suggestions' titles (repeats of existing ones are merged).
    Read as `ctx` (the member who forwarded or wrote it); the text isn't stored."""
    async with tenant_transaction(engine, ctx) as session:
        seen = (
            await session.execute(
                select(InboxMessage.id).where(
                    InboxMessage.source == message.source, InboxMessage.message_ref == message.ref
                )
            )
        ).first()
        if seen is not None:
            return []
        choice = await family_model(session, ctx, settings, ai)
        members = await member_names(session, ctx)
        about = (await get_profile(session, ctx)).describe()
        tz = zone(
            (
                await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
            ).scalar_one()
        )
    items = await extract(choice, message, datetime.now(tz).date(), members, about)
    async with tenant_transaction(engine, ctx) as session:
        added = await _store(session, ctx, message, items, tz)
        session.add(
            InboxMessage(
                tenant_id=ctx.tenant_id,
                source=message.source,
                message_ref=message.ref,
                received_at=message.received_at,
                items_found=added,
            )
        )
        await session.flush()
        titles = [
            row.title
            for row in (
                await session.execute(select(InboxItem).where(InboxItem.message_ref == message.ref))
            ).scalars()
        ]  # all new: this message hadn't been read before
    return titles
