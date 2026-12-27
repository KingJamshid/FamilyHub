"""An in-memory channel for tests: records what Jarvis sent."""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from app.messaging.base import Capabilities, ProactiveCost, SendResult

# Behaves like the WhatsApp Cloud API: replies are free for 24h after the person writes.
CLOUD_LIKE = Capabilities(
    proactive=ProactiveCost.FREE_IN_WINDOW, free_window=timedelta(hours=24), voice=True
)


@dataclass
class FakeChannel:
    name: str = "whatsapp"
    capabilities: Capabilities = CLOUD_LIKE
    tenant_id: uuid.UUID | None = None  # set: one family's number
    sent: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    fail: bool = False

    async def send_text(self, address: str, text: str) -> SendResult:
        if self.fail:
            return SendResult(False, error="provider unavailable")
        self.sent.append((address, text))
        return SendResult(True, provider_message_id=f"fake-{len(self.sent)}")

    def last_to(self, address: str) -> str:
        return next(text for to, text in reversed(self.sent) if to == address)
