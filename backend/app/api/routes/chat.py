import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile, status
from pydantic import BaseModel

from app.agent import calendar_context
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
    RequestModel,
    UpdateFactRequest,
    UpdateMemoryRequest,
)
from app.conversations import service as conversations
from app.memory import service as memory
from app.memory.service import FactView, MemoryView
from app.models.services import AIServices
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.voice import MAX_AUDIO_BYTES, VoiceError, VoiceUnavailableError, family_names
from app.voice.preferences import get_preferences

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


async def _turn(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    content: str,
    conversation_id: uuid.UUID | None,
) -> ChatResponse:
    """Run one whole chat turn and return the stored reply."""
    found_conversation: str | None = None
    message_id: str | None = None
    async for event in conversations.chat_turn(
        engine,
        _ai(request),
        ctx,
        settings=settings,
        content=content,
        conversation_id=conversation_id,
    ):
        if event["type"] == "conversation":
            found_conversation = event["conversation_id"]
        elif event["type"] == "done":
            message_id = event["message_id"]
    if found_conversation is None or message_id is None:  # chat_turn always emits both
        raise RuntimeError("chat turn ended without a reply")
    async with tenant_transaction(engine, ctx) as session:
        messages = await conversations.list_messages(session, ctx, uuid.UUID(found_conversation))
    reply = next(m for m in messages if str(m.id) == message_id)
    return ChatResponse(
        conversation_id=uuid.UUID(found_conversation), message=MessageOut.model_validate(reply)
    )


@router.post("/chat")
async def chat(
    body: ChatRequest,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ChatResponse:
    """Non-streaming chat (used by tests and channels). The web app uses the WebSocket."""
    return await _turn(request, engine, settings, ctx, body.content, body.conversation_id)


# --- Voice --------------------------------------------------------------------------


class VoiceConfig(BaseModel):
    listen: bool  # speech-to-text available
    speak: bool  # spoken replies available


class VoiceChatResponse(ChatResponse):
    transcript: str


class SpeechRequest(RequestModel):
    message_id: uuid.UUID


@router.get("/voice/config")
async def voice_config(
    request: Request, engine: EngineDep, settings: SettingsDep, ctx: CurrentTenant
) -> VoiceConfig:
    # Chat is opening: start loading the calendars so the first question finds them.
    await calendar_context.warm(ToolContext(engine, ctx, settings, _ai(request).secrets))
    voice = _ai(request).voice
    return VoiceConfig(listen=voice.transcriber is not None, speak=voice.synthesizer is not None)


@router.post("/chat/voice")
async def voice_chat(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    audio: Annotated[UploadFile, File()],
    conversation_id: Annotated[uuid.UUID | None, Form()] = None,
) -> VoiceChatResponse:
    """Push-to-talk: the recording is transcribed on this machine, then handled like a
    typed message. The audio itself is not stored."""
    transcriber = _ai(request).voice.transcriber
    if transcriber is None:
        raise VoiceUnavailableError
    data = await audio.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise VoiceError("That recording is too large.")
    transcript = await transcriber.transcribe(data, await family_names(engine, ctx))
    reply = await _turn(request, engine, settings, ctx, transcript, conversation_id)
    return VoiceChatResponse(transcript=transcript, **reply.model_dump())


@router.post("/speech")
async def speech(
    body: SpeechRequest, request: Request, session: DbSession, ctx: CurrentTenant
) -> Response:
    """One of the caller's own assistant replies, read aloud (WAV)."""
    # Check access first, so another family's id is always "not found".
    message = await conversations.get_assistant_message(session, ctx, body.message_id)
    synthesizer = _ai(request).voice.synthesizer
    if synthesizer is None:
        raise VoiceUnavailableError
    prefs = await get_preferences(session, ctx)  # the family's chosen voice and speed
    audio = await synthesizer.speak(message.content, voice=prefs.voice, speed=prefs.speed)
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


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
