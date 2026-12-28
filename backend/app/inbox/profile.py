"""What the family is like, so the Inbox suggests only what applies to it (ADR 0010).

School emails and club messages often cover several year groups, teams or activities.
Parents describe each person briefly ("Year 7 at Hampton High; netball and hockey") and
add notes for the whole family. Extraction then skips anything meant for a year group,
team or activity nobody in the family belongs to.

Kept in the tenant's settings ("family_profile"). Parents read and change it; it's
audited. Its text goes to the model that reads the family's messages.
"""

from dataclasses import dataclass, field
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record
from app.database.entities import Tenant
from app.tenancy.context import TenantContext

MAX_PEOPLE = 20
MAX_ABOUT = 300
MAX_NOTES = 1000


@dataclass(frozen=True, slots=True)
class Person:
    name: str
    about: str


@dataclass(frozen=True, slots=True)
class FamilyProfile:
    people: list[Person] = field(default_factory=list[Person])
    notes: str = ""

    def describe(self) -> str:
        """For the extraction prompt; empty when nothing is filled in."""
        lines = [f"- {p.name}: {p.about}" for p in self.people if p.about.strip()]
        if self.notes.strip():
            lines.append(f"- Family notes: {self.notes.strip()}")
        return "\n".join(lines)


async def _tenant(session: AsyncSession, ctx: TenantContext) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()


async def get_profile(session: AsyncSession, ctx: TenantContext) -> FamilyProfile:
    raw: object = ((await _tenant(session, ctx)).settings or {}).get("family_profile")
    saved = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    people_raw = saved.get("people")
    people: list[Person] = []
    for p in cast(list[object], people_raw) if isinstance(people_raw, list) else []:
        if isinstance(p, dict):
            entry = cast(dict[str, object], p)
            name, about = entry.get("name"), entry.get("about")
            if isinstance(name, str) and isinstance(about, str):
                people.append(Person(name, about))
    notes = saved.get("notes")
    return FamilyProfile(people, notes if isinstance(notes, str) else "")


async def set_profile(
    session: AsyncSession, ctx: TenantContext, profile: FamilyProfile
) -> FamilyProfile:
    """The caller has checked that they're a parent."""
    clean = FamilyProfile(
        [
            Person(p.name.strip()[:80], p.about.strip()[:MAX_ABOUT])
            for p in profile.people[:MAX_PEOPLE]
            if p.name.strip()
        ],
        profile.notes.strip()[:MAX_NOTES],
    )
    tenant = await _tenant(session, ctx)
    tenant.settings = {
        **(tenant.settings or {}),
        "family_profile": {
            "people": [{"name": p.name, "about": p.about} for p in clean.people],
            "notes": clean.notes,
        },
    }
    await record(
        session,
        ctx,
        "inbox.family_profile_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"people": len(clean.people)},
    )
    await session.flush()
    return clean


# --- Links Jarvis may open (app/inbox/links.py) ---------------------------------------


async def get_link_domains(session: AsyncSession, ctx: TenantContext) -> list[str]:
    raw: object = ((await _tenant(session, ctx)).settings or {}).get("inbox_links")
    saved = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    domains = saved.get("domains")
    return (
        [d for d in cast(list[object], domains) if isinstance(d, str)]
        if isinstance(domains, list)
        else []
    )


async def set_link_domains(
    session: AsyncSession, ctx: TenantContext, domains: list[str]
) -> list[str]:
    """The caller has checked that they're a parent, and cleaned the domains."""
    unique = list(dict.fromkeys(domains))
    tenant = await _tenant(session, ctx)
    tenant.settings = {**(tenant.settings or {}), "inbox_links": {"domains": unique}}
    await record(
        session,
        ctx,
        "inbox.link_domains_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"domains": unique},
    )
    await session.flush()
    return unique
