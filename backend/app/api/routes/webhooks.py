"""Inbound WhatsApp webhooks (ADR 0008). No bearer token: every request is verified by
signature before anything is read, and the sender is identified only by a linked number.

Meta retries a webhook that isn't acknowledged within seconds, while a local model can
take a minute to answer. So verified messages are acknowledged at once and handled in
the background; provider message ids de-duplicate any retries.
"""

import asyncio
import base64
import hmac
import json
from datetime import UTC, datetime
from typing import Any, cast

import structlog
from fastapi import APIRouter, Request, Response, status
from fastapi.responses import PlainTextResponse

from app.api.dependencies import EngineDep, SettingsDep
from app.messaging import whatsapp
from app.messaging.base import MessagingChannel, send
from app.messaging.identities import normalise_address
from app.messaging.inbound import first_time, handle_inbound

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["webhooks"], include_in_schema=False)

TEXT_ONLY = "I can only read text messages for now. Please type your message."

_running: set[asyncio.Task[None]] = set()


async def drain() -> None:
    """Wait for background message handling (tests, shutdown)."""
    while _running:
        await asyncio.gather(*list(_running), return_exceptions=True)


def _channel(request: Request, expected: type) -> MessagingChannel | None:
    channel = cast(dict[str, MessagingChannel], request.app.state.channels).get("whatsapp")
    return channel if isinstance(channel, expected) else None


def _handle_later(request: Request, channel: MessagingChannel, message: dict[str, str]) -> None:
    app = request.app
    text = message["text"] if message.get("type", "text") in ("text", "button") else ""

    async def run() -> None:
        try:
            is_voice = message.get("type") == "audio"
            if not text and not is_voice:
                # Not text (an image or sticker): say so rather than stay silent.
                await _say(app, channel, message, TEXT_ONLY)
                return
            await handle_inbound(
                app.state.engine,
                app.state.ai,
                app.state.settings,
                channel,
                address=message["from"],
                text=text,
                provider_message_id=message["id"],
                audio=(lambda: _fetch_audio(app, message)) if is_voice else None,
            )
        except Exception:
            logger.exception("inbound_message_failed", channel=channel.name)

    task = asyncio.create_task(run())
    _running.add(task)
    task.add_done_callback(_running.discard)


async def _fetch_audio(app: Any, message: dict[str, str]) -> bytes:
    """The voice note: sent inline by the bridge, or downloaded from Meta (Cloud API)."""
    if message.get("audio"):
        return base64.b64decode(message["audio"], validate=True)
    return await whatsapp.download_media(app.state.settings, message.get("media_id", ""))


async def _say(app: Any, channel: MessagingChannel, message: dict[str, str], text: str) -> None:
    """A fixed reply, without identifying the sender (it reveals nothing)."""
    if await first_time(app.state.engine, channel.name, message["id"]):
        address = normalise_address(channel.name, message["from"])
        if address:
            await send(
                channel, app.state.settings, address, text, last_inbound_at=datetime.now(UTC)
            )


# --- Official Cloud API ---------------------------------------------------------------


@router.get("/webhooks/whatsapp")
async def verify_cloud_webhook(request: Request, settings: SettingsDep) -> Response:
    """Meta's one-time check that this URL belongs to us (the verify token)."""
    params = request.query_params
    expected = settings.whatsapp_verify_token.get_secret_value()
    token = params.get("hub.verify_token", "")
    if params.get("hub.mode") == "subscribe" and expected and hmac.compare_digest(token, expected):
        return PlainTextResponse(params.get("hub.challenge", ""))
    return Response(status_code=status.HTTP_403_FORBIDDEN)


@router.post("/webhooks/whatsapp")
async def cloud_webhook(request: Request, settings: SettingsDep, _engine: EngineDep) -> Response:
    channel = _channel(request, whatsapp.CloudChannel)
    if channel is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    body = await request.body()
    if not whatsapp.signature_valid(
        settings.whatsapp_app_secret.get_secret_value(),
        body,
        request.headers.get("x-hub-signature-256"),
        prefix="sha256=",
    ):
        logger.warning("whatsapp_webhook_bad_signature")
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        payload = cast(dict[str, Any], json.loads(body))
    except ValueError:
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    for message in whatsapp.parse_cloud_webhook(payload):
        if message["id"] and message["from"]:
            _handle_later(request, channel, message)
    return Response(status_code=status.HTTP_200_OK)


# --- Linked-device bridge --------------------------------------------------------------


@router.post("/webhooks/whatsapp-bridge")
async def bridge_webhook(request: Request, settings: SettingsDep) -> Response:
    channel = _channel(request, whatsapp.BridgeChannel)
    if channel is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    body = await request.body()
    if not whatsapp.bridge_request_valid(
        settings.whatsapp_bridge_secret.get_secret_value(),
        body,
        request.headers.get("x-jarvis-timestamp"),
        request.headers.get("x-jarvis-signature"),
    ):
        logger.warning("whatsapp_bridge_bad_signature")
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        raw = cast(dict[str, Any], json.loads(body))
    except ValueError:
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    message = {
        "id": str(raw.get("id", "")),
        "from": str(raw.get("from", "")),
        "type": str(raw.get("type", "text")),
        "text": str(raw.get("text", "")),
        "audio": str(raw.get("audio", ""))[: 14 * 1024 * 1024],  # base64 voice note, if any
    }
    if message["id"] and message["from"]:
        _handle_later(request, channel, message)
    return Response(status_code=status.HTTP_200_OK)
