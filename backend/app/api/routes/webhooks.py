"""Incoming WhatsApp messages from each family's bridge (ADR 0008).

No bearer token: every request is verified with that family's bridge secret before
anything is read, and the sender is identified only by a linked number. A message on a
family's bridge can only ever concern that family.

Messages are acknowledged at once and handled in the background (a local model can take
a minute to answer); provider message ids de-duplicate any retries.
"""

import asyncio
import base64
import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import structlog
from fastapi import APIRouter, Request, Response, status

from app.messaging import whatsapp
from app.messaging.base import MessagingChannel, send
from app.messaging.bridges import BridgeChannel, Channels
from app.messaging.identities import normalise_address
from app.messaging.inbound import first_time, handle_group, handle_inbound

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["webhooks"], include_in_schema=False)

TEXT_ONLY = "I can only read text messages and voice notes for now. Please type your message."

_running: set[asyncio.Task[None]] = set()


async def drain() -> None:
    """Wait for background message handling (tests, shutdown)."""
    while _running:
        await asyncio.gather(*list(_running), return_exceptions=True)


def _handle_later(request: Request, channel: BridgeChannel, message: dict[str, str]) -> None:
    app = request.app
    text = message["text"] if message.get("type", "text") in ("text", "button") else ""

    async def run() -> None:
        try:
            if message.get("group"):
                # The family group: read quietly, answer only when addressed.
                if text:
                    await handle_group(
                        app.state.engine,
                        app.state.ai,
                        app.state.settings,
                        channel,
                        group=message["group"],
                        group_name=message.get("group_name", ""),
                        address=message["from"],
                        text=text,
                        provider_message_id=message["id"],
                        mentioned=message.get("mentioned") == "true",
                        send_to_group=channel.send_to_group,
                    )
                return
            is_voice = message.get("type") == "audio" and bool(message.get("audio"))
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
                audio=(lambda: _audio(message)) if is_voice else None,
                forwarded=message.get("forwarded") == "true",
            )
        except Exception:
            logger.exception("inbound_message_failed", channel=channel.name)

    task = asyncio.create_task(run())
    _running.add(task)
    task.add_done_callback(_running.discard)


async def _audio(message: dict[str, str]) -> bytes:
    """The voice note, sent inline by the bridge."""
    return base64.b64decode(message["audio"], validate=True)


async def _say(app: Any, channel: MessagingChannel, message: dict[str, str], text: str) -> None:
    """A fixed reply, without identifying the sender (it reveals nothing)."""
    if await first_time(app.state.engine, channel.name, message["id"]):
        address = normalise_address(channel.name, message["from"])
        if address:
            await send(
                channel, app.state.settings, address, text, last_inbound_at=datetime.now(UTC)
            )


@router.post("/webhooks/whatsapp-bridge/{bridge_id}")
async def bridge_webhook(bridge_id: uuid.UUID, request: Request) -> Response:
    channel = cast(Channels, request.app.state.channels).by_bridge_id(bridge_id)
    if channel is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    body = await request.body()
    if not whatsapp.bridge_request_valid(
        channel.secret,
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
        "forwarded": "true" if raw.get("forwarded") is True else "",
        # A group Jarvis is in: its id and name, and whether Jarvis was @mentioned.
        "group": str(raw.get("group") or "")[:100],
        "group_name": str(raw.get("group_name") or "")[:100],
        "mentioned": "true" if raw.get("mentioned") is True else "",
    }
    if message["id"] and message["from"]:
        _handle_later(request, channel, message)
    return Response(status_code=status.HTTP_200_OK)
