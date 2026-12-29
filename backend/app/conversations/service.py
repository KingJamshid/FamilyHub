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
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.calendar_context import (
    calendar_context,
    earlier_questions,
    full_agenda,
    wants_agenda,
)
from app.agent.prompts import Persona, build_messages, wrap_tool_result
from app.api.errors import AppError, NotFoundError
from app.config.settings import Settings
from app.database.entities import (
    Conversation,
    ConversationMessage,
    Tenant,
    TenantMembership,
    ToolConfirmation,
    UsageRecord,
    User,
)
from app.memory import service as memory_service
from app.memory.retrieval import retrieve
from app.models.base import ChatMessage, GenerationOptions, ModelUnavailableError, ToolCall, Usage
from app.models.cloud import CLOUD_PROVIDER_NAMES, tenant_cloud
from app.models.router import ModelNotConfiguredError
from app.models.services import AIServices
from app.tasks.recurrence import zone
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.tools.executor import Outcome, decide_confirmation, execute
from app.tools.registry import specs

logger = structlog.get_logger(__name__)

# Enough for a planning chat (a list agreed a few turns ago, then "add those").
HISTORY_MESSAGES = 30
# Tool rounds per turn, and calls per round (a small model can loop).
MAX_TOOL_ROUNDS = 3
# A question this short is a follow-up to the one before (app: search_query).
FOLLOW_UP_WORDS = 6
MAX_CALLS_PER_ROUND = 3
MAX_MESSAGE_CHARS = 8000
Event = dict[str, Any]

NO_MODEL_MESSAGE = (
    "No local AI model is configured yet, so I can't answer. An administrator can set "
    "DEFAULT_CHAT_MODEL (see Documents/PREREQUISITES.md)."
)
CONFIRM_NOTE = "\n\nI need your go-ahead before doing that. Please confirm or cancel below."
APPROVAL_NOTE = "\n\nA parent needs to approve that first. I've sent them a request."
# Messaging apps have no buttons: the person replies YES or NO (see messaging/inbound.py).
TEXT_CONFIRM_NOTE = "\n\nI need your go-ahead first. Reply YES to do it, or NO to cancel."
MODEL_DOWN_MESSAGE = (
    "I couldn't reach the local AI model. Is Ollama running? Your message has been saved."
)
EMPTY_REPLY_MESSAGE = "Sorry, I didn't come up with an answer to that. Could you ask again?"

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


async def get_assistant_message(
    session: AsyncSession, ctx: TenantContext, message_id: uuid.UUID
) -> ConversationMessage:
    """One of the caller's own assistant replies (conversations are private to their owner)."""
    message = (
        await session.execute(
            select(ConversationMessage)
            .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
            .where(
                ConversationMessage.id == message_id,
                ConversationMessage.role == "assistant",
                Conversation.owner_membership_id == ctx.membership_id,
            )
        )
    ).scalar_one_or_none()
    if message is None or not message.content:
        raise NotFoundError
    return message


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
    now = datetime.now(zone(tenant.timezone))
    return Persona(
        assistant_name=tenant.assistant_name,
        tenant_name=tenant.name,
        tenant_type=tenant.tenant_type,
        member_name=name,
        locale=tenant.locale,
        is_child=ctx.is_child,
        now_local=f"{now:%A %d %B %Y, %H:%M} ({tenant.timezone})",
    )


async def _member_names(session: AsyncSession, ctx: TenantContext) -> list[str]:
    """First names of the family's members (to recognise them in calendar questions)."""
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


def search_query(content: str, history: Sequence[ChatMessage]) -> str:
    """What to search memories and documents for. A short follow-up ("policy number?",
    "and when does it renew?") means the thing asked about just before, so it's searched
    together with the person's previous question."""
    if len(content.split()) > FOLLOW_UP_WORDS:
        return content
    previous = next((m.content for m in reversed(history) if m.role == "user"), "")
    return f"{previous[:300]} {content}".strip()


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
    sources: list[dict[str, Any]] | None = None,
) -> None:
    values: dict[str, Any] = {"content": text, "status": status}
    if sources is not None:
        values["sources"] = sources
    async with tenant_transaction(engine, ctx) as session:
        await session.execute(
            update(ConversationMessage).where(ConversationMessage.id == message_id).values(**values)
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
                    cost_estimate=u.cost_estimate,
                )
            )


async def chat_turn(
    engine: AsyncEngine,
    ai: AIServices,
    ctx: TenantContext,
    *,
    settings: Settings,
    content: str,
    conversation_id: uuid.UUID | None = None,
    cancel: asyncio.Event | None = None,
    channel: str = "web",
    family_only: bool = False,
) -> AsyncIterator[Event]:
    router = ai.router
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
                channel=channel,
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
        # family_only: the answer is seen by the whole family (the family WhatsApp group).
        history = await _history(session, conversation.id, user_message.id)
        retrieved = await retrieve(
            session, ctx, router, search_query(content, history), family_only=family_only
        )
        persona = await _persona(session, ctx)
        if family_only:
            persona = replace(persona, audience="family")
        # Jarvis looks in the calendars itself, so the model needn't decide to.
        names = await _member_names(session, ctx)
        found = await calendar_context(
            ToolContext(
                engine,
                ctx,
                settings,
                ai.secrets,
                conversation_id=conversation.id,
                family_only=family_only,
            ),
            content,
            earlier_questions(history),
            names,
        )
        if found is not None:
            retrieved.calendar, retrieved.calendars = found.text, found.sources
        policy = await cloud_policy(session, ctx)
        cloud = await tenant_cloud(session, ctx, settings, ai.secrets, ai.cloud)
        cloud_reason, local_note = await _cloud_decision(
            session, policy, conversation.id, user_message.id, bool(retrieved.sources)
        )
        try:
            choice = router.choose(cloud=cloud, cloud_reason=cloud_reason, local_note=local_note)
        except ModelNotConfiguredError:
            choice = None
        # A cloud model the family allows everything gets the whole upcoming agenda for
        # calendar questions, so it doesn't depend on a keyword search (calendar_context).
        if (
            choice is not None
            and not choice.provider.is_local
            and policy == "all"
            and wants_agenda(content, earlier_questions(history), names)
        ):
            agenda = await full_agenda(
                ToolContext(
                    engine,
                    ctx,
                    settings,
                    ai.secrets,
                    conversation_id=conversation.id,
                    family_only=family_only,
                )
            )
            if agenda is not None:
                searched = [f"Search results for this question:\n{found.text}"] if found else []
                retrieved.calendar = "\n".join([agenda.text, *searched])
                retrieved.calendars = agenda.sources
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
        conversation_id_value = conversation.id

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

    # 2. The agent loop. No database transaction is open while the model runs.
    tool_ctx = ToolContext(
        engine,
        ctx,
        settings,
        ai.secrets,
        conversation_id=conversation_id_value,
        family_only=family_only,
    )
    offered = await ai.tools.available_for(tool_ctx)
    if family_only:
        # In the family group: look things up only (the internet, the family calendars);
        # nothing personal (email, reminders, MCP) and nothing that needs a confirmation.
        offered = [
            t
            for t in offered
            if set(t.data_scopes) <= {"internet", "calendar"} and not t.requires_confirmation
        ]
    if not choice.provider.is_local and policy == "general":
        # A general question sent to the cloud gets only internet tools, never ones that
        # read the family's calendars, email, reminders or MCP servers.
        offered = [t for t in offered if set(t.data_scopes) <= {"internet"}]
    messages = build_messages(persona, retrieved, history, content, tools_available=bool(offered))
    yield {"type": "status", "status": "thinking"}
    parts: list[str] = []
    usage = Usage()
    status = "complete"
    sources = [s.as_json() for s in retrieved.sources]
    try:
        for round_number in range(MAX_TOOL_ROUNDS + 1):
            # The final round offers no tools, so the model must answer.
            round_tools = specs(offered) if round_number < MAX_TOOL_ROUNDS else []
            calls: list[ToolCall] = []
            round_text: list[str] = []
            async for chunk in choice.provider.stream(
                messages, model=choice.model, options=GenerationOptions(), tools=round_tools
            ):
                if cancel is not None and cancel.is_set():
                    status = "cancelled"
                    break
                if chunk.text:
                    parts.append(chunk.text)
                    round_text.append(chunk.text)
                    yield {"type": "token", "content": chunk.text}
                calls.extend(chunk.tool_calls)
                if chunk.done:
                    usage = chunk.usage
            if status == "cancelled" or not calls:
                break
            messages.append(ChatMessage("assistant", "".join(round_text), tool_calls=tuple(calls)))
            human_note: str | None = None
            for call in calls[:MAX_CALLS_PER_ROUND]:
                yield {"type": "tool_started", "tool": call.name}
                outcome = await execute(ai.tools, tool_ctx, call.name, call.arguments)
                yield {"type": "tool_completed", "tool": outcome.tool, "status": outcome.status}
                sources.append(
                    {
                        "kind": "tool",
                        "id": outcome.tool,
                        "label": outcome.tool,
                        "scope": outcome.status,
                    }
                )
                if outcome.status == "confirmation_required":
                    human_note = CONFIRM_NOTE if channel == "web" else TEXT_CONFIRM_NOTE
                    yield {
                        "type": "confirmation_required",
                        "confirmation_id": str(outcome.confirmation_id),
                        "tool": outcome.tool,
                        "summary": outcome.summary,
                    }
                elif outcome.status == "approval_required":
                    human_note = APPROVAL_NOTE
                    yield {
                        "type": "approval_required",
                        "approval_id": str(outcome.approval_id),
                        "tool": outcome.tool,
                        "summary": outcome.summary,
                    }
                messages.append(
                    ChatMessage(
                        "tool",
                        wrap_tool_result(outcome.tool, outcome.result.content),
                        tool_name=call.name,
                    )
                )
            if human_note:
                # Fixed wording: the model never claims, or gives, the go-ahead itself.
                parts.append(human_note)
                yield {"type": "token", "content": human_note}
                break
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
                sources=sources,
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

    # 3. Persist the result. Small local models occasionally return nothing at all;
    # never leave the person looking at an empty bubble.
    reply = "".join(parts).strip()
    if not reply and status == "complete":
        logger.warning("chat_empty_reply", model=choice.label)
        reply = EMPTY_REPLY_MESSAGE
        yield {"type": "token", "content": reply}
    await _finish(
        engine,
        ctx,
        assistant_id,
        text=reply,
        status=status,
        provider=choice.provider.name,
        model=choice.model,
        is_local=choice.provider.is_local,
        usage=usage,
        sources=sources,
    )
    yield {"type": "done", "message_id": str(assistant_id), "status": status}


CLOUD_POLICIES = ("off", "general", "all")


async def cloud_policy(session: AsyncSession, ctx: TenantContext) -> str:
    """The family's choice: "off" (default), "general" (only turns with no family data)
    or "all". It applies only once the family has its own key (app/models/cloud.py)."""
    settings = (
        await session.execute(select(Tenant.settings).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    policy = (settings or {}).get("cloud_ai", "off")
    return policy if policy in CLOUD_POLICIES else "off"


async def _cloud_decision(
    session: AsyncSession,
    policy: str,
    conversation_id: uuid.UUID,
    current_message_id: uuid.UUID,
    has_family_context: bool,
) -> tuple[str | None, str | None]:
    """(cloud reason, local note) for this turn. In "general" mode a turn may use the
    cloud only if nothing from the family is involved: no memories, facts or documents
    were retrieved, and no earlier answer in this conversation came from the local model
    (it may have used family data, which the cloud would then see in the history)."""
    if policy == "all":
        return "cloud model (the family allows cloud AI for everything)", None
    if policy == "off":
        return None, "the family keeps AI on this computer"
    earlier_local = (
        await session.execute(
            select(func.count())
            .select_from(ConversationMessage)
            .where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.role == "assistant",
                ConversationMessage.id != current_message_id,
                or_(
                    ConversationMessage.model.is_(None),
                    and_(
                        *(
                            ConversationMessage.model.not_like(f"{name}/%")
                            for name in CLOUD_PROVIDER_NAMES
                        )
                    ),
                ),
            )
        )
    ).scalar_one()
    if has_family_context or earlier_local:
        return None, "family data involved, so it stayed on this computer"
    return "cloud model (a general question with no family data)", None


async def decide_and_record(
    engine: AsyncEngine,
    ai: AIServices,
    ctx: TenantContext,
    *,
    settings: Settings,
    confirmation_id: uuid.UUID,
    confirm: bool,
) -> tuple[Outcome, str]:
    """Confirm or cancel a pending action, and note the outcome in its conversation so the
    history shows what actually happened. Shared by the web app and messaging channels."""
    tool_ctx = ToolContext(engine, ctx, settings, ai.secrets)
    outcome = await decide_confirmation(ai.tools, tool_ctx, confirmation_id, confirm=confirm)
    if outcome.status == "cancelled":
        message = f"Cancelled: {outcome.summary}"
    elif outcome.status == "success":
        message = f"Done: {outcome.result.done or outcome.summary}"
    else:
        message = f"That didn't work: {outcome.result.content}"
    async with tenant_transaction(engine, ctx) as session:
        conversation_id = (
            await session.execute(
                select(ToolConfirmation.conversation_id).where(
                    ToolConfirmation.id == confirmation_id
                )
            )
        ).scalar_one_or_none()
        if conversation_id is not None:
            session.add(
                ConversationMessage(
                    tenant_id=ctx.tenant_id,
                    conversation_id=conversation_id,
                    role="assistant",
                    content=message,
                    sources=[
                        {
                            "kind": "tool",
                            "id": outcome.tool,
                            "label": outcome.tool,
                            "scope": outcome.status,
                        }
                    ],
                )
            )
    return outcome, message
