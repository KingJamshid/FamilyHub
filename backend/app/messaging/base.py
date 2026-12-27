"""The channel abstraction (BUILD_SPEC §70.3) and the paid-message block (§70.4).

A channel adapter (WhatsApp Cloud API, WhatsApp linked device, Telegram, a test fake)
only moves text. Who the sender is, which tenant applies and what Jarvis replies are
decided by the inbound handler and the conversation service, never by the adapter.

Every outbound message goes through `send`, which refuses anything the channel would
charge for unless `ALLOW_PAID_MESSAGES` is explicitly turned on.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from app.config.settings import Settings


class ProactiveCost(StrEnum):
    """What it costs Jarvis to message someone who hasn't just messaged it."""

    FREE = "free"  # e.g. a linked personal account
    FREE_IN_WINDOW = "free_in_window"  # e.g. Cloud API: free within 24h of their message
    PAID = "paid"


@dataclass(frozen=True, slots=True)
class Capabilities:
    proactive: ProactiveCost
    # How long after the person's last message replies stay free (FREE_IN_WINDOW only).
    free_window: timedelta | None = None
    voice: bool = False
    media: bool = False
    groups: bool = False
    calls: bool = False
    # Estimated price of a message outside the free window, for the usage record.
    paid_cost_estimate: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class SendResult:
    ok: bool
    provider_message_id: str | None = None
    error: str | None = None


class MessagingChannel(Protocol):
    name: str
    capabilities: Capabilities

    @property
    def tenant_id(self) -> uuid.UUID | None:
        """The family this channel belongs to (each family has its own WhatsApp
        number); None for a channel shared by every family."""
        ...

    async def send_text(self, address: str, text: str) -> SendResult: ...


class PaidMessageBlockedError(Exception):
    """The message would be charged and paid messages are switched off."""


def is_free_now(
    capabilities: Capabilities, last_inbound_at: datetime | None, now: datetime | None = None
) -> bool:
    match capabilities.proactive:
        case ProactiveCost.FREE:
            return True
        case ProactiveCost.PAID:
            return False
        case ProactiveCost.FREE_IN_WINDOW:
            if last_inbound_at is None or capabilities.free_window is None:
                return False
            # A minute's margin so a message queued at the edge isn't charged.
            margin = timedelta(minutes=1)
            return (now or datetime.now(UTC)) < last_inbound_at + capabilities.free_window - margin


@dataclass(slots=True)
class Sent:
    result: SendResult
    paid: bool = False
    cost_estimate: Decimal = field(default_factory=lambda: Decimal("0"))


async def send(
    channel: MessagingChannel,
    settings: Settings,
    address: str,
    text: str,
    *,
    last_inbound_at: datetime | None,
) -> Sent:
    """The only way anything is sent on a messaging channel."""
    if is_free_now(channel.capabilities, last_inbound_at):
        return Sent(await channel.send_text(address, text))
    if not settings.allow_paid_messages:
        raise PaidMessageBlockedError(f"{channel.name}: would be charged (paid messages are off)")
    return Sent(
        await channel.send_text(address, text),
        paid=True,
        cost_estimate=channel.capabilities.paid_cost_estimate,
    )
