import uuid

from fastapi import APIRouter, Request, status

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import (
    ChatRequest,
    ChatResponse,
    ConversationOut,
    CreateFactRequest,
    CreateMemoryRequest,
    FactOut,
    MemoryOut,
    MessageOut,
    RenameConversationRequest,
    UpdateFactRequest,
    UpdateMemoryRequest,
)
from app.conversations import service as conversations
from app.memory import service as memory
from app.memory.service import FactView, MemoryView
from app.models.services import AIServices
from app.tenancy.transactions import tenant_transaction

router = APIRouter(tags=["chat"])


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


# --- Conversations ------------------------------------------------------------------


@router.get("/conversations")
async def list_conversations(session: DbSession, ctx: CurrentTenant) -> list[ConversationOut]:
    rows = await conversations.list_conversations(session, ctx)
    return [ConversationOut.model_validate(c) for c in rows]


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> list[MessageOut]:
    rows = await conversations.list_messages(session, ctx, conversation_id)
    return [MessageOut.model_validate(m) for m in rows]


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: uuid.UUID,
    body: RenameConversationRequest,
    session: DbSession,
    ctx: CurrentTenant,
) -> ConversationOut:
    conversation = await conversations.rename_conversation(
        session, ctx, conversation_id, body.title
    )
    return ConversationOut.model_validate(conversation)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await conversations.delete_conversation(session, ctx, conversation_id)


@router.post("/chat")
async def chat(
    body: ChatRequest,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ChatResponse:
    """Non-streaming chat (used by tests and future channels). The web app uses the WebSocket."""
    conversation_id: str | None = None
    message_id: str | None = None
    async for event in conversations.chat_turn(
        engine,
        _ai(request),
        ctx,
        settings=settings,
        content=body.content,
        conversation_id=body.conversation_id,
    ):
        if event["type"] == "conversation":
            conversation_id = event["conversation_id"]
        elif event["type"] == "done":
            message_id = event["message_id"]
    if conversation_id is None or message_id is None:  # chat_turn always emits both
        raise RuntimeError("chat turn ended without a reply")
    async with tenant_transaction(engine, ctx) as session:
        messages = await conversations.list_messages(session, ctx, uuid.UUID(conversation_id))
    reply = next(m for m in messages if str(m.id) == message_id)
    return ChatResponse(
        conversation_id=uuid.UUID(conversation_id), message=MessageOut.model_validate(reply)
    )


# --- Memories -----------------------------------------------------------------------


def _memory_out(view: MemoryView) -> MemoryOut:
    m = view.memory
    return MemoryOut(
        id=m.id,
        content=m.content,
        memory_type=m.memory_type,
        scope=memory.scope_of(m),
        owner_name=view.owner_name,
        importance=m.importance,
        confidence=m.confidence,
        source=m.source,
        status=m.status,
        is_authoritative=m.is_authoritative,
        has_embedding=m.embedding is not None,
        can_edit=view.can_edit,
        source_conversation_id=m.source_conversation_id,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


async def _memory_view(session: DbSession, ctx: CurrentTenant, memory_id: uuid.UUID) -> MemoryOut:
    views = await memory.list_memories(session, ctx)
    return _memory_out(next(v for v in views if v.memory.id == memory_id))


@router.get("/memories", tags=["memory"])
async def list_memories(
    session: DbSession, ctx: CurrentTenant, q: str | None = None, scope: str | None = None
) -> list[MemoryOut]:
    return [_memory_out(v) for v in await memory.list_memories(session, ctx, query=q, scope=scope)]


@router.post("/memories", status_code=status.HTTP_201_CREATED, tags=["memory"])
async def create_memory(
    body: CreateMemoryRequest, request: Request, session: DbSession, ctx: CurrentTenant
) -> MemoryOut:
    created = await memory.create_memory(
        session,
        ctx,
        _ai(request).router,
        content=body.content,
        scope=body.scope,
        memory_type=body.memory_type,
        importance=body.importance,
    )
    return await _memory_view(session, ctx, created.id)


@router.patch("/memories/{memory_id}", tags=["memory"])
async def update_memory(
    memory_id: uuid.UUID,
    body: UpdateMemoryRequest,
    request: Request,
    session: DbSession,
    ctx: CurrentTenant,
) -> MemoryOut:
    await memory.update_memory(
        session, ctx, _ai(request).router, memory_id, **body.model_dump(exclude_unset=True)
    )
    return await _memory_view(session, ctx, memory_id)


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["memory"])
async def delete_memory(memory_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await memory.delete_memory(session, ctx, memory_id)


# --- Facts --------------------------------------------------------------------------


def _fact_out(view: FactView) -> FactOut:
    f = view.fact
    return FactOut(
        id=f.id,
        subject=f.subject,
        attribute=f.attribute,
        value=f.value,
        value_date=f.value_date,  # type: ignore[arg-type]
        scope=memory.scope_of(f),
        can_edit=view.can_edit,
        updated_at=f.updated_at,
    )


@router.get("/facts", tags=["memory"])
async def list_facts(session: DbSession, ctx: CurrentTenant, q: str | None = None) -> list[FactOut]:
    return [_fact_out(v) for v in await memory.list_facts(session, ctx, query=q)]


@router.post("/facts", status_code=status.HTTP_201_CREATED, tags=["memory"])
async def create_fact(body: CreateFactRequest, session: DbSession, ctx: CurrentTenant) -> FactOut:
    fact = await memory.create_fact(session, ctx, **body.model_dump())
    return _fact_out(FactView(fact, True))


@router.patch("/facts/{fact_id}", tags=["memory"])
async def update_fact(
    fact_id: uuid.UUID, body: UpdateFactRequest, session: DbSession, ctx: CurrentTenant
) -> FactOut:
    fact = await memory.update_fact(session, ctx, fact_id, body.model_dump(exclude_unset=True))
    return _fact_out(FactView(fact, True))


@router.delete("/facts/{fact_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["memory"])
async def delete_fact(fact_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await memory.delete_fact(session, ctx, fact_id)
