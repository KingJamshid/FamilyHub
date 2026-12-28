"""Messages arriving from a messaging channel (BUILD_SPEC §70.3, §70.5).

Order of checks for every message, after the adapter has verified it really came from
the provider:

1. Drop provider retries (same message id seen before).
2. "LINK <code>": first step of linking a number. Nothing else is revealed.
3. Identify the sender from the linked number and re-validate their channel session,
   account and membership *in the family whose number this is* (each family has its own
   Jarvis number). Unlinked numbers, and people not in that family, get a generic reply
   with no tenant data.
4. Commands: YES / NO (pending confirmation), HELP.
5. Otherwise a normal chat turn in the member's rolling conversation for this channel.

The message text is untrusted: it only ever becomes the user's turn in the
conversation. The tenant comes from the number it was sent to, never from the content.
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

from app.config.settings import Settings
from app.conversations.service import chat_turn, decide_and_record
from app.database.entities import (
    Conversation,
    ConversationMessage,
    InboundReceipt,
    ToolConfirmation,
    User,
)
from app.database.session import transaction
from app.messaging import identities
from app.messaging.base import MessagingChannel, PaidMessageBlockedError, send
from app.messaging.identities import ClaimOutcome, Sender
from app.models.services import AIServices
from app.planning import share
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction
from app.voice import family_names

logger = structlog.get_logger(__name__)

MAX_INBOUND_CHARS = 4000
# A new conversation starts after this long without messages.
CONVERSATION_GAP = timedelta(hours=12)

YES = {"yes", "y", "confirm", "ok", "go ahead"}
NO = {"no", "n", "cancel", "stop"}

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
    "• To unlink this number, go to Settings in the Jarvis app."
)
NOT_THIS_FAMILY = (
    "Hi, I'm Jarvis. This number isn't linked to anyone in this family on Jarvis. If you're"
    " in another family, message that family's Jarvis number."
)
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
    *,
    family_only: bool = False,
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
        family_only=family_only,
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
    forwarded: bool = False,
) -> InboundResult:
    """`audio` fetches a voice note. It is only called once the sender is identified, so
    a stranger's recording is never downloaded or transcribed. A `forwarded` message from
    a parent becomes Inbox suggestions (ADR 0010) rather than a question."""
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

    sender = await identities.resolve_sender(
        engine, channel.name, normalised, tenant_id=channel.tenant_id
    )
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
    events: list[str] = []
    if sender.ctx is None:
        reply = NOT_THIS_FAMILY
    elif word in ("help", "?"):
        reply = HELP
    elif not sender.ctx.has(P.MESSAGING_READ):
        reply = "Messaging Jarvis isn't turned on for your account. Ask a parent or the owner."
    elif word in YES or word in NO:
        reply = await _decide(engine, ai, settings, sender.ctx, channel.name, word in YES)
    elif forwarded and _is_parent(sender.ctx):
        reply = await _forwarded(engine, ai, settings, sender.ctx, provider_message_id, content)
        events = ["forwarded"]
    else:
        reply, events = await _chat(engine, ai, settings, sender.ctx, channel.name, content)
    await _reply(channel, settings, normalised, reply)
    return InboundResult(True, reply, events)


# --- Forwards to Jarvis, and the family group (ADR 0010) ---------------------------------

# "Jarvis, ...", "Hey Jarvis ...", "@Jarvis ...": a message in the group meant for Jarvis.
ADDRESSED = re.compile(r"^\s*(?:hey\s+|hi\s+|ok\s+)?@?jarvis\b[\s,:!.-]*", re.IGNORECASE)
GROUP_CHANNEL = "whatsapp_group"
# Too short to hold anything to do ("ok", "thanks!", an emoji).
MIN_GROUP_WORDS = 4


def _is_parent(ctx: TenantContext) -> bool:
    return ctx.has(P.TASKS_ASSIGN) and not ctx.is_child


async def _member_name(engine: AsyncEngine, ctx: TenantContext) -> str:
    async with tenant_transaction(engine, ctx) as session:
        name = (
            await session.execute(select(User.display_name).where(User.id == ctx.user_id))
        ).scalar_one_or_none()
    return (name or "a family member").split(" ")[0]


async def _suggest(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    ctx: TenantContext,
    *,
    ref: str,
    sender: str,
    subject: str,
    text: str,
) -> list[str]:
    from app.inbox.extract import Message  # the inbox imports the conversation service
    from app.inbox.service import suggest_from_message

    message = Message("whatsapp", f"wa:{ref}", sender, subject, datetime.now(UTC), text)
    return await suggest_from_message(engine, settings, ai, ctx, message)


async def _forwarded(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    ctx: TenantContext,
    ref: str,
    text: str,
) -> str:
    name = await _member_name(engine, ctx)
    titles = await _suggest(
        engine,
        ai,
        settings,
        ctx,
        ref=ref,
        sender=f"Forwarded by {name}",
        subject="WhatsApp message",
        text=text,
    )
    if not titles:
        return "I didn't find anything to do in that. If something needs doing, just tell me."
    listed = "\n".join(f"• {t}" for t in titles)
    return f"Added to the Inbox for the parents to review:\n{listed}"


async def handle_group(
    engine: AsyncEngine,
    ai: AIServices,
    settings: Settings,
    channel: MessagingChannel,
    *,
    group: str,
    group_name: str,
    address: str,
    text: str,
    provider_message_id: str,
    mentioned: bool = False,
    send_to_group: Callable[[str, str], Awaitable[object]] | None = None,
) -> InboundResult:
    """A message in a group Jarvis is in (the family group).

    Only messages from people linked to *this* family are read at all; others in the
    group are ignored, so their messages never reach a model. Jarvis stays quiet, reading
    messages for things to do (Inbox suggestions), and replies in the group only when
    addressed ("Jarvis, ..." or an @mention), using only what the whole family may see."""
    normalised = identities.normalise_address(channel.name, address)
    if normalised is None or not group:
        return InboundResult(False)
    if not await first_time(engine, channel.name, provider_message_id):
        return InboundResult(False)
    sender = await identities.resolve_sender(
        engine, channel.name, normalised, tenant_id=channel.tenant_id
    )
    if sender is None or sender.ctx is None or not sender.ctx.has(P.MESSAGING_READ):
        return InboundResult(True, None, ["group_ignored"])
    # The family's group (where the week's picture is posted): the one they write in.
    await share.remember_group(engine, sender.ctx, group, group_name)
    content = text.strip()[:MAX_INBOUND_CHARS]
    addressed = ADDRESSED.match(content)
    if mentioned or addressed:
        question = content[addressed.end() :] if addressed else content
        reply, events = await _chat(
            engine,
            ai,
            settings,
            sender.ctx,
            GROUP_CHANNEL,
            question.strip() or "Hello",
            family_only=True,
        )
        if send_to_group is not None:
            await send_to_group(group, reply)
        return InboundResult(True, reply, ["group_answered", *events])
    if len(content.split()) < MIN_GROUP_WORDS:
        return InboundResult(True, None, ["group_skipped"])
    name = await _member_name(engine, sender.ctx)
    titles = await _suggest(
        engine,
        ai,
        settings,
        sender.ctx,
        ref=provider_message_id,
        sender=f"{name} in {group_name or 'the family group'}",
        subject=group_name or "Family group",
        text=content,
    )
    return InboundResult(True, None, ["group_read", *(f"suggested:{t}" for t in titles)])
