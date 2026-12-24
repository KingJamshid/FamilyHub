"""Builds the messaging channels this install runs, from settings (ADR 0008).

WHATSAPP_MODE picks the WhatsApp adapter: "cloud" (official Cloud API) or "personal"
(linked-device bridge). Adapters arrive in Phase 4b.2; until then no channel runs and
proactive messages fall back to web push and email.
"""

from app.config.settings import Settings
from app.messaging.base import MessagingChannel


def build_channels(settings: Settings) -> dict[str, MessagingChannel]:
    del settings  # adapters are registered here in 4b.2
    return {}
