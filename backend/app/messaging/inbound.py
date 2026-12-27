"""Messages arriving from a messaging channel (BUILD_SPEC §70.3, §70.5).

Order of checks for every message, after the adapter has verified it really came from
the provider:

1. Drop provider retries (same message id seen before).
2. "LINK <code>": first step of linking a number. Nothing else is revealed.
3. Identify the sender from the linked number and re-validate their channel session,
   account and membership. Unlinked numbers get a generic reply with no tenant data.
4. Commands: YES / NO (pending confirmation), SWITCH (change family), HELP.
5. Otherwise a normal chat turn in the member's rolling conversation for this channel.

The message text is untrusted: it only ever becomes the user's turn in the
conversation. The tenant is never taken from the content.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth import service as auth_service
from app.config.settings import Settings
from app.conversations.service import chat_turn, decide_and_record
from app.database.entities import (
    Conversation,
    ConversationMessage,
    InboundReceipt,
    ToolConfirmation,
)
from app.database.session import set_rls_context, transaction
from app.messaging import identities
from app.messaging.base import MessagingChannel, PaidMessageBlockedError, send
from app.messaging.identities import ClaimOutcome, Sender
from app.models.services import AIServices
from app.tenancy import service as tenancy_service
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext
from app.tenancy.transactions import tenant_transaction
from app.voice import family_names

logger = structlog.get_logger(__name__)

MAX_INBOUND_CHARS = 4000
# A new conversation starts after this long without messages.
CONVERSATION_GAP = timedelta(hours=12)

YES = {"yes", "y", "confirm", "ok", "go ahead"}
NO = {"no", "n", "cancel", "stop"}
SWITCH = re.compile(r"^\s*switch(?:\s+(\d{1,2}))?\s*$", re.IGNORECASE)

UNLINKED = (
    "Hi, I'm Jarvis. This number isn't linked to a Jarvis account yet. To link it, open"
    " Jarvis, go to Settings and choose Link WhatsApp."
)
CLAIM_REPLIES = {
    ClaimOutcome.CLAIMED: (
        "Nearly done. Open Jarvis in your browser and approve this number to finish linking."
    ),
    ClaimOutcome.INVALID: (
        "That code didn't work. It may have expired. Ask for a new one in Jarvis Settings."
    ),
    ClaimOutcome.THROTTLED: "Too many attempts. Please wait an hour and try again.",
    ClaimOutcome.ALREADY_LINKED: "This number is already linked to a Jarvis account.",
}
HELP = (
    "Just message me like you would in the Jarvis app.\n"
    "• YES or NO: answer when I ask before doing something\n"
    "• SWITCH: see your families and switch between them\n"
    "• To unlink this number, go to Settings in the Jarvis app."
)
NO_TENANT = "You're not in an active family on Jarvis right now. Reply SWITCH to choose one."
NO_VOICE = "Voice notes aren't set up on this Jarvis yet. Please type your message."
UNHEARD = "Sorry, I couldn't make out that voice note. Could you type it instead?"


@dataclass(slots=True)
class InboundResult:
    """What happened, for the adapter's logs and for tests."""

    handled: bool
    reply: str | None = None
    events: list[str] = field(default_factory=list[str])


async def first_time(engine: AsyncEngine, channel: str, provider_message_id: str) -> bool:
    async with transaction(engine) as session:
        session.add(InboundReceipt(channel=channel, provider_message_id=provider_message_id))
        try:
            async with session.begin_nested():
                await session.flush()
        except IntegrityError:
            return False
    return True


async def _reply(channel: MessagingChannel, settings: Settings, address: str, text: str) -> None:
    # They have just messaged us, so this is inside any free reply window.
    try:
        result = await send(channel, settings, address, text, last_inbound_at=datetime.now(UTC))
    except PaidMessageBlockedError:  # pragma: no cover - only if the window were zero
        logger.warning("reply_blocked_as_paid", channel=channel.name)
        return
    if not result.result.ok:
        logger.warning("reply_failed", channel=channel.name, error=result.result.error)


async def _current_conversation(
    engine: AsyncEngine, ctx: TenantContext, channel: str
) -> uuid.UUID | None:
    async with tenant_transaction(engine, ctx) as session:
        return (
            await session.execute(
                select(Conversation.id)
                .where(
                    Conversation.owner_membership_id == ctx.membership_id,
                    Conversation.channel == channel,
                    Conversation.updated_at > datetime.now(UTC) - CONVERSATION_GAP,
                )
                .order_by(Conversation.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()


async def _chat(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    ctx: TenantContext,
    channel: str,
    content: str,
) -> tuple[str, list[str]]:
    conversation_id = await _current_conversation(engine, ctx, channel)
    message_id: str | None = None
    error: str | None = None
    events: list[str] = []
    async for event in chat_turn(
        engine,
        ai,
        ctx,
        settings=settings,
        content=content,
        conversation_id=conversation_id,
        channel=channel,
    ):
        events.append(str(event["type"]))
        if event["type"] == "done":
            message_id = str(event["message_id"])
        elif event["type"] == "error":
            error = str(event["message"])
    # The stored message is the source of truth (it includes confirmation notes).
    if message_id is not None:
        async with tenant_transaction(engine, ctx) as session:
            stored = (
                await session.execute(
                    select(ConversationMessage.content).where(
                        ConversationMessage.id == uuid.UUID(message_id)
                    )
                )
            ).scalar_one_or_none()
        if stored:
            return stored, events
    return error or "Sorry, something went wrong. Please try again.", events


async def _decide(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    ctx: TenantContext,
    channel: str,
    confirm: bool,
) -> str:
    """YES/NO applies to the newest pending action from a conversation on this channel."""
    async with tenant_transaction(engine, ctx) as session:
        confirmation_id = (
            await session.execute(
                select(ToolConfirmation.id)
                .join(Conversation, Conversation.id == ToolConfirmation.conversation_id)
                .where(
                    ToolConfirmation.status == "pending",
                    ToolConfirmation.membership_id == ctx.membership_id,
                    ToolConfirmation.expires_at > datetime.now(UTC),
                    Conversation.channel == channel,
                )
                .order_by(ToolConfirmation.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if confirmation_id is None:
        return "There's nothing waiting for a yes or no right now."
    _outcome, message = await decide_and_record(
        engine, ai, ctx, settings=settings, confirmation_id=confirmation_id, confirm=confirm
    )
    return message


async def _switch(engine: AsyncEngine, sender: Sender, choice: str | None) -> str:
    user = UserContext(sender.user_id, sender.session_id)
    async with transaction(engine) as session:
        await set_rls_context(session, user_id=sender.user_id)
        memberships = await tenancy_service.list_my_memberships(session, user)
        if not memberships:
            return "You're not a member of any family on Jarvis."
        if choice is None:
            active = sender.ctx.tenant_id if sender.ctx else None
            lines = [
                f"{i}. {m.tenant_name}{' (current)' if m.tenant_id == active else ''}"
                for i, m in enumerate(memberships, start=1)
            ]
            return "Your families:\n" + "\n".join(lines) + "\nReply SWITCH and a number."
        index = int(choice) - 1
        if not 0 <= index < len(memberships):
            return "There's no family with that number. Reply SWITCH to see the list."
        chosen = memberships[index]
        await auth_service.switch_tenant(session, user, chosen.membership_id)
        return f"Switched to {chosen.tenant_name}."


@dataclass(frozen=True, slots=True)
class Heard:
    text: str | None  # the transcript, or None when `reply` should be sent instead
    reply: str = ""


async def _transcribe(
    engine: AsyncEngine, ai: AIServices, sender: Sender, audio: Callable[[], Awaitable[bytes]]
) -> Heard:
    transcriber = ai.voice.transcriber
    if transcriber is None:
        return Heard(None, NO_VOICE)
    try:
        recording = await audio()
        hints = await family_names(engine, sender.ctx) if sender.ctx else []
        return Heard(await transcriber.transcribe(recording, hints))
    except Exception:  # download, decoding or model errors all end the same way
        logger.warning("voice_note_failed")
        return Heard(None, UNHEARD)


async def handle_inbound(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    channel: MessagingChannel,
    *,
    address: str,
    text: str,
    provider_message_id: str,
    audio: Callable[[], Awaitable[bytes]] | None = None,
) -> InboundResult:
    """`audio` fetches a voice note. It is only called once the sender is identified, so
    a stranger's recording is never downloaded or transcribed."""
    normalised = identities.normalise_address(channel.name, address)
    if normalised is None:
        return InboundResult(False)
    if not await first_time(engine, channel.name, provider_message_id):
        return InboundResult(False)
    content = text.strip()[:MAX_INBOUND_CHARS]
    if not content and audio is None:
        return InboundResult(True)

    link = identities.LINK_MESSAGE.match(content)
    if link is not None:
        outcome = await identities.claim_code(engine, channel.name, normalised, link.group(1))
        reply = CLAIM_REPLIES[outcome]
        await _reply(channel, settings, normalised, reply)
        return InboundResult(True, reply, [f"link_{outcome.value}"])

    sender = await identities.resolve_sender(engine, channel.name, normalised)
    if sender is None:
        await _reply(channel, settings, normalised, UNLINKED)
        return InboundResult(True, UNLINKED, ["unlinked"])

    if audio is not None and not content:
        heard = await _transcribe(engine, ai, sender, audio)
        if heard.text is None:
            await _reply(channel, settings, normalised, heard.reply)
            return InboundResult(True, heard.reply, ["voice_not_heard"])
        content = heard.text[:MAX_INBOUND_CHARS]

    word = content.lower().rstrip(".!")
    switch = SWITCH.match(content)
    events: list[str] = []
    if switch is not None:
        reply = await _switch(engine, sender, switch.group(1))
    elif word in ("help", "?"):
        reply = HELP
    elif sender.ctx is None:
        reply = NO_TENANT
    elif not sender.ctx.has(P.MESSAGING_READ):
        reply = "Messaging Jarvis isn't turned on for your account. Ask a parent or the owner."
    elif word in YES or word in NO:
        reply = await _decide(engine, ai, settings, sender.ctx, channel.name, word in YES)
    else:
        reply, events = await _chat(engine, ai, settings, sender.ctx, channel.name, content)
    await _reply(channel, settings, normalised, reply)
    return InboundResult(True, reply, events)
