"""Memories (semantic) and facts (structured): create, edit, delete, change scope.

Scope maps to database visibility:
* "personal" -> owned by the member; 'private' for adults, 'guardians' for children
  (a child's memories are visible to their stored guardians, BUILD_SPEC §68.4);
* "family"   -> no owner, 'family_shared'.

Only explicit memories are saved automatically (§14). Embeddings are computed when a
memory is saved; if the embedding model is unavailable the memory is still saved and
falls back to keyword retrieval.
"""

import uuid
from dataclasses import dataclass
from datetime import date

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import Fact, Memory, TenantMembership, User
from app.database.entities.knowledge import MEMORY_TYPES
from app.models.base import ModelUnavailableError
from app.models.router import ModelRouter
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require
from app.tenancy.policies import fact_read_clause, memory_read_clause

logger = structlog.get_logger(__name__)


class InvalidMemoryRequestError(AppError):
    code = "INVALID_REQUEST"


@dataclass(frozen=True, slots=True)
class Scope:
    owner_membership_id: uuid.UUID | None
    visibility: str


def resolve_scope(ctx: TenantContext, scope: str) -> Scope:
    if scope == "personal":
        require(ctx, P.MEMORY_PERSONAL_WRITE)
        return Scope(ctx.membership_id, "guardians" if ctx.is_child else "private")
    if scope == "family":
        require(ctx, P.MEMORY_FAMILY_WRITE)
        return Scope(None, "family_shared")
    raise InvalidMemoryRequestError("Scope must be 'personal' or 'family'.")


def scope_of(item: Memory | Fact) -> str:
    return "family" if item.visibility == "family_shared" else "personal"


def _can_edit(ctx: TenantContext, item: Memory | Fact) -> bool:
    if item.visibility == "family_shared":
        return ctx.has(P.MEMORY_FAMILY_WRITE)
    # Personal items: only their owner. Guardians may read a child's memories, not edit them.
    return item.owner_membership_id == ctx.membership_id and ctx.has(P.MEMORY_PERSONAL_WRITE)


async def embed_text(router: ModelRouter, text: str) -> tuple[list[float] | None, str | None]:
    choice = router.embedding()
    if choice is None:
        return None, None
    try:
        [vector] = await choice.provider.embed([text], model=choice.model)
    except ModelUnavailableError:
        logger.warning("embedding_unavailable", model=choice.model)
        return None, None
    return vector, choice.model


# --- Memories -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemoryView:
    memory: Memory
    owner_name: str | None
    can_edit: bool


async def create_memory(
    session: AsyncSession,
    ctx: TenantContext,
    router: ModelRouter,
    *,
    content: str,
    scope: str = "personal",
    memory_type: str = "context",
    importance: int = 3,
    source_conversation_id: uuid.UUID | None = None,
) -> Memory:
    if memory_type not in MEMORY_TYPES:
        raise InvalidMemoryRequestError("Unknown memory type.")
    target = resolve_scope(ctx, scope)
    vector, model = await embed_text(router, content)
    memory = Memory(
        tenant_id=ctx.tenant_id,
        owner_membership_id=target.owner_membership_id,
        visibility=target.visibility,
        memory_type=memory_type,
        content=content.strip(),
        importance=importance,
        source="explicit",
        classification="tenant" if target.visibility == "family_shared" else "personal",
        source_conversation_id=source_conversation_id,
        embedding=vector,
        embedding_model=model,
        created_by_membership_id=ctx.membership_id,
    )
    session.add(memory)
    await session.flush()
    await record(
        session,
        ctx,
        "memory.created",
        resource_type="memory",
        resource_id=memory.id,
        metadata={"scope": scope, "type": memory_type},
    )
    return memory


async def list_memories(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    query: str | None = None,
    scope: str | None = None,
) -> list[MemoryView]:
    stmt = (
        select(Memory, User.display_name)
        .outerjoin(TenantMembership, TenantMembership.id == Memory.owner_membership_id)
        .outerjoin(User, User.id == TenantMembership.user_id)
        .where(memory_read_clause(ctx))
        .order_by(Memory.updated_at.desc())
        .limit(200)
    )
    if query:
        stmt = stmt.where(Memory.content.ilike(f"%{query}%"))
    if scope == "family":
        stmt = stmt.where(Memory.visibility == "family_shared")
    elif scope == "personal":
        stmt = stmt.where(Memory.visibility != "family_shared")
    rows = (await session.execute(stmt)).all()
    return [MemoryView(m, name, _can_edit(ctx, m)) for m, name in rows]


async def _visible_memory(
    session: AsyncSession, ctx: TenantContext, memory_id: uuid.UUID
) -> Memory:
    memory = (
        await session.execute(select(Memory).where(Memory.id == memory_id, memory_read_clause(ctx)))
    ).scalar_one_or_none()
    if memory is None:
        raise NotFoundError
    return memory


async def update_memory(
    session: AsyncSession,
    ctx: TenantContext,
    router: ModelRouter,
    memory_id: uuid.UUID,
    *,
    content: str | None = None,
    scope: str | None = None,
    memory_type: str | None = None,
    importance: int | None = None,
    is_authoritative: bool | None = None,
) -> Memory:
    memory = await _visible_memory(session, ctx, memory_id)
    if not _can_edit(ctx, memory):
        raise PermissionDeniedError
    if scope is not None and scope != scope_of(memory):
        # Moving between personal and family needs write rights on both sides, and only
        # the owner can share their own personal memory.
        if scope == "family" and memory.owner_membership_id != ctx.membership_id:
            raise PermissionDeniedError
        target = resolve_scope(ctx, scope)
        memory.owner_membership_id, memory.visibility = (
            target.owner_membership_id,
            target.visibility,
        )
    if memory_type is not None:
        if memory_type not in MEMORY_TYPES:
            raise InvalidMemoryRequestError("Unknown memory type.")
        memory.memory_type = memory_type
    if importance is not None:
        memory.importance = importance
    if is_authoritative is not None:
        memory.is_authoritative = is_authoritative
    if content is not None and content.strip() != memory.content:
        memory.content = content.strip()
        memory.embedding, memory.embedding_model = await embed_text(router, memory.content)
    await session.flush()
    await record(session, ctx, "memory.updated", resource_type="memory", resource_id=memory.id)
    return memory


async def delete_memory(session: AsyncSession, ctx: TenantContext, memory_id: uuid.UUID) -> None:
    memory = await _visible_memory(session, ctx, memory_id)
    if not _can_edit(ctx, memory):
        raise PermissionDeniedError
    await session.delete(memory)
    await record(session, ctx, "memory.deleted", resource_type="memory", resource_id=memory_id)


# --- Facts --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FactView:
    fact: Fact
    can_edit: bool


async def create_fact(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    subject: str,
    attribute: str,
    value: str,
    value_date: date | None = None,
    scope: str = "family",
) -> Fact:
    target = resolve_scope(ctx, scope)
    fact = Fact(
        tenant_id=ctx.tenant_id,
        owner_membership_id=target.owner_membership_id,
        visibility=target.visibility,
        subject=subject.strip(),
        attribute=attribute.strip(),
        value=value.strip(),
        value_date=value_date,
        classification="tenant" if target.visibility == "family_shared" else "personal",
        created_by_membership_id=ctx.membership_id,
    )
    session.add(fact)
    await session.flush()
    await record(session, ctx, "fact.created", resource_type="fact", resource_id=fact.id)
    return fact


async def list_facts(
    session: AsyncSession, ctx: TenantContext, *, query: str | None = None
) -> list[FactView]:
    stmt = select(Fact).where(fact_read_clause(ctx)).order_by(Fact.subject, Fact.attribute)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(Fact.subject.ilike(like), Fact.attribute.ilike(like), Fact.value.ilike(like))
        )
    facts = (await session.execute(stmt)).scalars().all()
    return [FactView(f, _can_edit(ctx, f)) for f in facts]


async def _visible_fact(session: AsyncSession, ctx: TenantContext, fact_id: uuid.UUID) -> Fact:
    fact = (
        await session.execute(select(Fact).where(Fact.id == fact_id, fact_read_clause(ctx)))
    ).scalar_one_or_none()
    if fact is None:
        raise NotFoundError
    return fact


async def update_fact(
    session: AsyncSession, ctx: TenantContext, fact_id: uuid.UUID, changes: dict[str, object]
) -> Fact:
    fact = await _visible_fact(session, ctx, fact_id)
    if not _can_edit(ctx, fact):
        raise PermissionDeniedError
    for name in ("subject", "attribute", "value", "value_date"):
        if name in changes:
            setattr(fact, name, changes[name])
    await session.flush()
    await session.refresh(fact)
    await record(session, ctx, "fact.updated", resource_type="fact", resource_id=fact.id)
    return fact


async def delete_fact(session: AsyncSession, ctx: TenantContext, fact_id: uuid.UUID) -> None:
    fact = await _visible_fact(session, ctx, fact_id)
    if not _can_edit(ctx, fact):
        raise PermissionDeniedError
    await session.delete(fact)
    await record(session, ctx, "fact.deleted", resource_type="fact", resource_id=fact_id)
