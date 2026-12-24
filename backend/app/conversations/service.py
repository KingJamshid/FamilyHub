"""Conversations and the chat turn (BUILD_SPEC §8, §32, §37, §68.9).

Every channel (web now; WhatsApp and voice later) calls `chat_turn`, so all history
lands in one place. A turn is split into short transactions so no database transaction
is held open while the model streams:

1. persist the user message, retrieve permitted context, create the assistant message;
2. stream from the routed model (cancellable);
3. persist the final text, status and usage.

Explicit memory commands ("Remember that ...") are handled deterministically, without
asking the model, so what gets saved is exactly what the person said.
"""

import asyncio
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.prompts import Persona, build_messages
from app.api.errors import AppError, NotFoundError
from app.database.entities import Conversation, ConversationMessage, Tenant, UsageRecord, User
from app.database.session import set_rls_context, transaction
from app.memory import service as memory_service
from app.memory.retrieval import retrieve
from app.models.base import ChatMessage, GenerationOptions, ModelUnavailableError, Usage
from app.models.router import ModelNotConfiguredError, ModelRouter
from app.tenancy.context import TenantContext

logger = structlog.get_logger(__name__)

HISTORY_MESSAGES = 12
MAX_MESSAGE_CHARS = 8000
Event = dict[str, Any]

NO_MODEL_MESSAGE = (
    "No local AI model is configured yet, so I can't answer. An administrator can set "
    "DEFAULT_CHAT_MODEL (see Documents/PREREQUISITES.md)."
)
MODEL_DOWN_MESSAGE = (
    "I couldn't reach the local AI model. Is Ollama running? Your message has been saved."
)

_REMEMBER = re.compile(
    r"^\s*(?:please\s+)?remember(?P<family>\s+for\s+(?:the\s+)?(?:family|everyone|us\s+all))?"
    r"\s*(?:that|:|,)?\s+(?P<content>.+)$",
    re.IGNORECASE | re.DOTALL,
)


# A user message and its reply can be written in the same transaction (same timestamp);
# the user's message always comes first.
_ROLE_ORDER = case((ConversationMessage.role == "user", 0), else_=1)


class InvalidChatRequestError(AppError):
    code = "INVALID_REQUEST"


@dataclass(frozen=True, slots=True)
class RememberCommand:
    content: str
    scope: str


def parse_remember(text: str) -> RememberCommand | None:
    match = _REMEMBER.match(text)
    if not match:
        return None
    content = match.group("content").strip().rstrip(".")
    if len(content) < 3:
        return None
    return RememberCommand(
        content[0].upper() + content[1:] + ".", "family" if match.group("family") else "personal"
    )


@asynccontextmanager
async def tenant_transaction(
    engine: AsyncEngine, ctx: TenantContext
) -> AsyncGenerator[AsyncSession]:
    async with transaction(engine) as session:
        await set_rls_context(
            session, user_id=ctx.user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
        )
        yield session


# --- Conversation management --------------------------------------------------------


async def list_conversations(session: AsyncSession, ctx: TenantContext) -> list[Conversation]:
    rows = await session.execute(
        select(Conversation)
        .where(
            Conversation.tenant_id == ctx.tenant_id,
            Conversation.owner_membership_id == ctx.membership_id,
        )
        .order_by(Conversation.updated_at.desc())
        .limit(100)
    )
    return list(rows.scalars().all())


async def get_conversation(
    session: AsyncSession, ctx: TenantContext, conversation_id: uuid.UUID
) -> Conversation:
    conversation = (
        await session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.tenant_id == ctx.tenant_id,
                Conversation.owner_membership_id == ctx.membership_id,
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise NotFoundError
    return conversation


async def list_messages(
    session: AsyncSession, ctx: TenantContext, conversation_id: uuid.UUID
) -> list[ConversationMessage]:
    await get_conversation(session, ctx, conversation_id)
    rows = await session.execute(
        select(ConversationMessage)
        .where(ConversationMessage.conversation_id == conversation_id)
        .order_by(ConversationMessage.created_at, _ROLE_ORDER)
    )
    return list(rows.scalars().all())


async def rename_conversation(
    session: AsyncSession, ctx: TenantContext, conversation_id: uuid.UUID, title: str
) -> Conversation:
    conversation = await get_conversation(session, ctx, conversation_id)
    conversation.title = title.strip()[:200] or conversation.title
    return conversation


async def delete_conversation(
    session: AsyncSession, ctx: TenantContext, conversation_id: uuid.UUID
) -> None:
    conversation = await get_conversation(session, ctx, conversation_id)
    await session.delete(conversation)  # messages cascade


# --- The chat turn ------------------------------------------------------------------


async def _persona(session: AsyncSession, ctx: TenantContext) -> Persona:
    tenant = (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()
    name = (
        await session.execute(select(User.display_name).where(User.id == ctx.user_id))
    ).scalar_one()
    return Persona(
        assistant_name=tenant.assistant_name,
        tenant_name=tenant.name,
        tenant_type=tenant.tenant_type,
        member_name=name,
        locale=tenant.locale,
        is_child=ctx.is_child,
    )


async def _history(
    session: AsyncSession, conversation_id: uuid.UUID, exclude: uuid.UUID
) -> list[ChatMessage]:
    rows = (
        await session.execute(
            select(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.id != exclude,
                ConversationMessage.status == "complete",
            )
            .order_by(ConversationMessage.created_at.desc(), _ROLE_ORDER.desc())
            .limit(HISTORY_MESSAGES)
        )
    ).scalars()
    return [
        ChatMessage("user" if m.role == "user" else "assistant", m.content)
        for m in reversed(list(rows))
    ]


async def _finish(
    engine: AsyncEngine,
    ctx: TenantContext,
    message_id: uuid.UUID,
    *,
    text: str,
    status: str,
    provider: str | None = None,
    model: str | None = None,
    is_local: bool = True,
    usage: Usage | None = None,
    succeeded: bool = True,
) -> None:
    async with tenant_transaction(engine, ctx) as session:
        await session.execute(
            update(ConversationMessage)
            .where(ConversationMessage.id == message_id)
            .values(content=text, status=status)
        )
        if provider and model:
            u = usage or Usage()
            session.add(
                UsageRecord(
                    tenant_id=ctx.tenant_id,
                    membership_id=ctx.membership_id,
                    kind="llm",
                    provider=provider,
                    model=model,
                    is_local=is_local,
                    prompt_tokens=u.prompt_tokens,
                    completion_tokens=u.completion_tokens,
                    duration_ms=u.duration_ms,
                    succeeded=succeeded,
                )
            )


async def chat_turn(
    engine: AsyncEngine,
    router: ModelRouter,
    ctx: TenantContext,
    *,
    content: str,
    conversation_id: uuid.UUID | None = None,
    cancel: asyncio.Event | None = None,
) -> AsyncIterator[Event]:
    content = content.strip()
    if not content or len(content) > MAX_MESSAGE_CHARS:
        raise InvalidChatRequestError("Messages must be between 1 and 8000 characters.")

    # 1. Persist the user message and prepare everything the model will see.
    async with tenant_transaction(engine, ctx) as session:
        if conversation_id is None:
            conversation = Conversation(
                tenant_id=ctx.tenant_id,
                owner_membership_id=ctx.membership_id,
                title=content[:60] + ("…" if len(content) > 60 else ""),
            )
            session.add(conversation)
            await session.flush()
        else:
            conversation = await get_conversation(session, ctx, conversation_id)
            conversation.updated_at = func.now()  # type: ignore[assignment]
        user_message = ConversationMessage(
            tenant_id=ctx.tenant_id, conversation_id=conversation.id, role="user", content=content
        )
        session.add(user_message)
        await session.flush()
        yield {
            "type": "conversation",
            "conversation_id": str(conversation.id),
            "title": conversation.title,
        }
        yield {"type": "user_message", "message_id": str(user_message.id)}

        command = parse_remember(content)
        if command is not None:
            memory = await memory_service.create_memory(
                session,
                ctx,
                router,
                content=command.content,
                scope=command.scope,
                source_conversation_id=conversation.id,
            )
            reply = (
                "Got it. I'll remember that for the whole family."
                if command.scope == "family"
                else "Got it. I'll remember that."
            )
            assistant = ConversationMessage(
                tenant_id=ctx.tenant_id,
                conversation_id=conversation.id,
                role="assistant",
                content=reply,
                sources=[
                    {
                        "kind": "memory",
                        "id": str(memory.id),
                        "label": "Saved to memory",
                        "scope": command.scope,
                    }
                ],
            )
            session.add(assistant)
            await session.flush()
            yield {"type": "token", "content": reply}
            yield {"type": "done", "message_id": str(assistant.id), "status": "complete"}
            return

        yield {"type": "status", "status": "retrieving"}
        retrieved = await retrieve(session, ctx, router, content)
        persona = await _persona(session, ctx)
        history = await _history(session, conversation.id, user_message.id)
        try:
            choice = router.choose()
        except ModelNotConfiguredError:
            choice = None
        assistant = ConversationMessage(
            tenant_id=ctx.tenant_id,
            conversation_id=conversation.id,
            role="assistant",
            status="streaming" if choice else "error",
            content="" if choice else NO_MODEL_MESSAGE,
            model=choice.label if choice else None,
            routing_reason=choice.reason if choice else None,
            sources=[s.as_json() for s in retrieved.sources],
        )
        session.add(assistant)
        await session.flush()
        assistant_id = assistant.id

    yield {
        "type": "context",
        "sources": [s.as_json() for s in retrieved.sources],
        "model": choice.label if choice else None,
        "reason": choice.reason if choice else None,
    }
    if choice is None:
        yield {"type": "error", "code": "MODEL_NOT_CONFIGURED", "message": NO_MODEL_MESSAGE}
        yield {"type": "done", "message_id": str(assistant_id), "status": "error"}
        return

    # 2. Stream from the model. No database transaction is open here.
    messages = build_messages(persona, retrieved, history, content)
    yield {"type": "status", "status": "thinking"}
    parts: list[str] = []
    usage = Usage()
    status = "complete"
    try:
        async for chunk in choice.provider.stream(
            messages, model=choice.model, options=GenerationOptions()
        ):
            if cancel is not None and cancel.is_set():
                status = "cancelled"
                break
            if chunk.text:
                parts.append(chunk.text)
                yield {"type": "token", "content": chunk.text}
            if chunk.done:
                usage = chunk.usage
    except asyncio.CancelledError:
        await asyncio.shield(
            _finish(
                engine,
                ctx,
                assistant_id,
                text="".join(parts).strip(),
                status="cancelled",
                provider=choice.provider.name,
                model=choice.model,
                is_local=choice.provider.is_local,
                usage=usage,
            )
        )
        raise
    except ModelUnavailableError:
        logger.warning("chat_model_unavailable", model=choice.label)
        await _finish(
            engine,
            ctx,
            assistant_id,
            text=MODEL_DOWN_MESSAGE,
            status="error",
            provider=choice.provider.name,
            model=choice.model,
            succeeded=False,
        )
        yield {"type": "error", "code": "MODEL_UNAVAILABLE", "message": MODEL_DOWN_MESSAGE}
        yield {"type": "done", "message_id": str(assistant_id), "status": "error"}
        return

    # 3. Persist the result.
    await _finish(
        engine,
        ctx,
        assistant_id,
        text="".join(parts).strip(),
        status=status,
        provider=choice.provider.name,
        model=choice.model,
        is_local=choice.provider.is_local,
        usage=usage,
    )
    yield {"type": "done", "message_id": str(assistant_id), "status": status}
