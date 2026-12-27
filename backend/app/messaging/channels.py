"""Builds the messaging channels this install runs, from settings (ADR 0008).

WHATSAPP_MODE picks the WhatsApp adapter: "cloud" (official Cloud API) or "personal"
(linked-device bridge). A mode whose settings are incomplete runs nothing (and says so
in the startup log); proactive messages then fall back to web push and email.
"""

import structlog

from app.config.settings import Settings
from app.messaging.base import MessagingChannel
from app.messaging.whatsapp import BridgeChannel, CloudChannel, bridge_configured, cloud_configured

logger = structlog.get_logger(__name__)


def build_channels(settings: Settings) -> dict[str, MessagingChannel]:
    channels: dict[str, MessagingChannel] = {}
    mode = settings.whatsapp_mode
    if mode == "cloud":
        if cloud_configured(settings):
            channels["whatsapp"] = CloudChannel(settings)
        else:
            logger.warning("whatsapp_not_configured", mode=mode)
    elif mode == "personal":
        if bridge_configured(settings):
            channels["whatsapp"] = BridgeChannel(settings)
        else:
            logger.warning("whatsapp_not_configured", mode=mode)
    return channels
