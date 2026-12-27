"""The family's accounts: one email account and one calendar account per family.

Accounts belong to the family, not to a person: an owner or admin connects them, and
Jarvis uses them for everyone, within these rules:

* **Calendar:** everyone in the family can read it (children included); parents can add
  and change events (always with a confirmation). For an account with several calendars
  (iCloud, Google), the family chooses which of them count as the family's.
* **Email:** everyone can search and read it (children included); parents draft and
  send (sending always needs a confirmation). It's also the mailbox the Inbox scans.

Which account is which lives in the tenant's settings ("family_accounts"). With nothing
chosen, the only candidate is used (for the calendar, iCloud before Google, Outlook and a
read-only calendar link).
"""

from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.entities import IntegrationConnection, Tenant
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext

EMAIL_KINDS = ("microsoft", "imap")
CALENDAR_KINDS = ("caldav", "google", "microsoft", "ical")
_CALENDAR_PREFERENCE = {kind: n for n, kind in enumerate(CALENDAR_KINDS)}


@dataclass(frozen=True, slots=True)
class FamilyAccounts:
    email: IntegrationConnection | None
    calendar: IntegrationConnection | None
    # Calendars of the calendar account that count as the family's (hrefs for iCloud, ids
    # for Google); None: all of them.
    calendars: list[str] | None


def can_read_email(ctx: TenantContext) -> bool:
    return ctx.has(P.EMAIL_READ)


def can_write_email(ctx: TenantContext) -> bool:
    return ctx.has(P.EMAIL_DRAFT) and not ctx.is_child


def can_change_calendar(ctx: TenantContext) -> bool:
    return ctx.has(P.CALENDAR_WRITE) and not ctx.is_child


async def _settings(session: AsyncSession, ctx: TenantContext) -> dict[str, Any]:
    raw: dict[str, Any] = (
        await session.execute(select(Tenant.settings).where(Tenant.id == ctx.tenant_id))
    ).scalar_one() or {}
    chosen: object = raw.get("family_accounts")
    return cast(dict[str, Any], chosen) if isinstance(chosen, dict) else {}


async def connections(session: AsyncSession, ctx: TenantContext) -> list[IntegrationConnection]:
    """The family's live accounts, oldest first."""
    rows = await session.execute(
        select(IntegrationConnection)
        .where(
            IntegrationConnection.tenant_id == ctx.tenant_id,
            IntegrationConnection.visibility == "family_shared",
            IntegrationConnection.status.in_(("active", "error")),
        )
        .order_by(IntegrationConnection.created_at)
    )
    return list(rows.scalars())


def _pick(
    rows: list[IntegrationConnection], chosen: object, kinds: tuple[str, ...]
) -> IntegrationConnection | None:
    candidates = [c for c in rows if c.kind in kinds]
    by_id = next((c for c in candidates if str(c.id) == str(chosen)), None)
    if by_id is not None:
        return by_id
    if kinds == CALENDAR_KINDS:
        candidates.sort(key=lambda c: _CALENDAR_PREFERENCE[c.kind])
    return candidates[0] if candidates else None


async def family_accounts(session: AsyncSession, ctx: TenantContext) -> FamilyAccounts:
    rows = await connections(session, ctx)
    chosen = await _settings(session, ctx)
    calendars = chosen.get("calendars")
    return FamilyAccounts(
        email=_pick(rows, chosen.get("email"), EMAIL_KINDS),
        calendar=_pick(rows, chosen.get("calendar"), CALENDAR_KINDS),
        calendars=[str(c) for c in cast(list[object], calendars)]
        if isinstance(calendars, list)
        else None,
    )


async def choose(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    email: str | None = None,
    calendar: str | None = None,
    calendars: list[str] | None = None,
    set_calendars: bool = False,
) -> None:
    """Record the family's choices (the caller has checked admin.integrations)."""
    tenant = (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()
    current = dict(await _settings(session, ctx))
    if email is not None:
        current["email"] = email
    if calendar is not None:
        if str(current.get("calendar")) != calendar:
            current.pop("calendars", None)  # another account: its own calendars
        current["calendar"] = calendar
    if set_calendars:
        current["calendars"] = calendars
    tenant.settings = {**(tenant.settings or {}), "family_accounts": current}
    await session.flush()
