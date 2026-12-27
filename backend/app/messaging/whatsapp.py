"""The two WhatsApp adapters (ADR 0008). Both only move text; everything else is shared.

* CloudChannel: Meta's official WhatsApp Cloud API. Free-form replies are allowed (and
  free) for 24 hours after the person's last message. Webhooks are signed by Meta with
  the app secret (X-Hub-Signature-256).
* BridgeChannel: a linked personal account run by scripts/whatsapp-bridge (Node.js,
  Baileys). The bridge listens on 127.0.0.1 only; each direction is signed with the
  shared WHATSAPP_BRIDGE_SECRET, so nothing else on the machine can inject or send.
"""

import hashlib
import hmac
import time
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast

import httpx
import structlog

from app.config.settings import Settings
from app.messaging.base import Capabilities, ProactiveCost, SendResult

logger = structlog.get_logger(__name__)

# Tests replace this with an httpx.MockTransport.
transport_override: httpx.AsyncBaseTransport | None = None

MAX_TEXT = 4096  # WhatsApp's limit for one text message
# Bridge requests older than this are refused (stops replaying a captured request).
BRIDGE_MAX_AGE_SECONDS = 300


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0, transport=transport_override)


def _digits(address: str) -> str:
    return "".join(c for c in address if c.isdigit())


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_valid(secret: str, body: bytes, header: str | None, *, prefix: str = "") -> bool:
    if not secret or not header or not header.startswith(prefix):
        return False
    return hmac.compare_digest(sign(secret, body), header[len(prefix) :])


# --- Official Cloud API --------------------------------------------------------------


def cloud_configured(settings: Settings) -> bool:
    return bool(
        settings.whatsapp_cloud_token.get_secret_value()
        and settings.whatsapp_phone_number_id
        and settings.whatsapp_app_secret.get_secret_value()
        and settings.whatsapp_verify_token.get_secret_value()
    )


class CloudChannel:
    name = "whatsapp"
    capabilities = Capabilities(
        proactive=ProactiveCost.FREE_IN_WINDOW,
        free_window=timedelta(hours=24),
        voice=True,
        media=True,
        # Rough UK price of one utility template message, for the usage record only.
        paid_cost_estimate=Decimal("0.0220"),
    )

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def send_text(self, address: str, text: str) -> SendResult:
        s = self._settings
        url = (
            f"https://graph.facebook.com/{s.whatsapp_graph_version}"
            f"/{s.whatsapp_phone_number_id}/messages"
        )
        payload = {
            "messaging_product": "whatsapp",
            "to": _digits(address),
            "type": "text",
            "text": {"body": text[:MAX_TEXT], "preview_url": False},
        }
        try:
            async with _client() as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {s.whatsapp_cloud_token.get_secret_value()}"
                    },
                )
        except httpx.HTTPError as exc:
            logger.warning("whatsapp_cloud_send_failed", error=type(exc).__name__)
            return SendResult(False, error="WhatsApp couldn't be reached")
        if response.status_code >= 400:
            logger.warning("whatsapp_cloud_send_rejected", status=response.status_code)
            return SendResult(False, error=f"WhatsApp refused the message ({response.status_code})")
        data = cast(dict[str, Any], response.json())
        messages = cast(list[dict[str, Any]], data.get("messages") or [{}])
        return SendResult(True, provider_message_id=str(messages[0].get("id", "")) or None)


MAX_MEDIA_BYTES = 10 * 1024 * 1024


async def download_media(settings: Settings, media_id: str) -> bytes:
    """A voice note from the Cloud API: look up its (short-lived) URL, then fetch it, both
    with Jarvis's token. Only Meta's own hosts are contacted."""
    if not media_id.isdigit():
        raise ValueError("bad media id")
    token = {"Authorization": f"Bearer {settings.whatsapp_cloud_token.get_secret_value()}"}
    async with _client() as client:
        meta = await client.get(
            f"https://graph.facebook.com/{settings.whatsapp_graph_version}/{media_id}",
            headers=token,
        )
        meta.raise_for_status()
        url = str(cast(dict[str, Any], meta.json()).get("url", ""))
        host = httpx.URL(url).host if url else ""
        if not url.startswith("https://") or not (
            host.endswith(".fbcdn.net")
            or host.endswith(".whatsapp.net")
            or host == "lookaside.fbsbx.com"
        ):
            raise ValueError("unexpected media host")
        response = await client.get(url, headers=token)
        response.raise_for_status()
    if len(response.content) > MAX_MEDIA_BYTES:
        raise ValueError("voice note too large")
    return response.content


def parse_cloud_webhook(body: dict[str, Any]) -> list[dict[str, str]]:
    """Incoming messages in a Cloud API webhook: [{id, from, type, text}]. Status updates
    (sent/delivered/read) are ignored."""
    found: list[dict[str, str]] = []
    for entry in cast(list[dict[str, Any]], body.get("entry") or []):
        for change in cast(list[dict[str, Any]], entry.get("changes") or []):
            value = cast(dict[str, Any], change.get("value") or {})
            for message in cast(list[dict[str, Any]], value.get("messages") or []):
                kind = str(message.get("type", ""))
                text = ""
                if kind == "text":
                    text = str(cast(dict[str, Any], message.get("text") or {}).get("body", ""))
                elif kind == "button":
                    text = str(cast(dict[str, Any], message.get("button") or {}).get("text", ""))
                media = cast(dict[str, Any], message.get("audio") or {}) if kind == "audio" else {}
                found.append(
                    {
                        "id": str(message.get("id", "")),
                        "from": str(message.get("from", "")),
                        "type": kind,
                        "text": text,
                        "media_id": str(media.get("id", "")),
                    }
                )
    return found


# --- Linked-device bridge -------------------------------------------------------------


def bridge_configured(settings: Settings) -> bool:
    return bool(settings.whatsapp_bridge_secret.get_secret_value())


def bridge_headers(secret: str, body: bytes) -> dict[str, str]:
    stamp = str(int(time.time()))
    return {
        "X-Jarvis-Timestamp": stamp,
        "X-Jarvis-Signature": sign(secret, stamp.encode() + b"." + body),
        "Content-Type": "application/json",
    }


def bridge_request_valid(
    secret: str, body: bytes, timestamp: str | None, signature: str | None
) -> bool:
    if not timestamp or not timestamp.isdigit():
        return False
    if abs(time.time() - int(timestamp)) > BRIDGE_MAX_AGE_SECONDS:
        return False
    return signature_valid(secret, timestamp.encode() + b"." + body, signature)


class BridgeChannel:
    name = "whatsapp"
    capabilities = Capabilities(proactive=ProactiveCost.FREE, voice=True, media=True, groups=True)

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def send_text(self, address: str, text: str) -> SendResult:
        import json

        body = json.dumps({"to": _digits(address), "text": text[:MAX_TEXT]}).encode()
        secret = self._settings.whatsapp_bridge_secret.get_secret_value()
        try:
            async with _client() as client:
                response = await client.post(
                    f"{self._settings.whatsapp_bridge_url.rstrip('/')}/send",
                    content=body,
                    headers=bridge_headers(secret, body),
                )
        except httpx.HTTPError:
            return SendResult(False, error="the WhatsApp bridge isn't running")
        if response.status_code >= 400:
            return SendResult(
                False, error=f"the WhatsApp bridge refused it ({response.status_code})"
            )
        return SendResult(True, provider_message_id=str(response.json().get("id") or "") or None)
