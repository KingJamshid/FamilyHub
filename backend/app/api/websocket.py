"""Streaming chat over WebSocket (BUILD_SPEC §37).

Protocol (JSON messages):

client -> {"type": "auth", "token": "<access token>"}        first message, and on refresh
client -> {"type": "user_message", "content": "...", "conversation_id": "..."?}
client -> {"type": "cancel"}

server -> {"type": "ready"}
server -> {"type": "conversation" | "user_message" | "status" | "context" | "token" | "done"}
server -> {"type": "error", "code": "...", "message": "..."}

Security:
* the Origin header must be an allowed web origin (stops cross-site WebSocket hijacking);
* browsers can't send an Authorization header on WebSockets, and tokens in URLs leak into
  logs, so the access token is the first message;
* identity and tenant membership are re-validated for every user message, so signing out,
  switching tenant or removal from a family takes effect immediately.
"""

import asyncio
import json
import uuid
from typing import Any

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.errors import AppError
from app.auth import service as auth_service
from app.config.settings import Settings
from app.conversations.service import chat_turn
from app.database.session import transaction
from app.models.services import AIServices
from app.tenancy.context import TenantContext, resolve_tenant_context

logger = structlog.get_logger(__name__)
router = APIRouter()

AUTH_TIMEOUT_SECONDS = 10
# Turns still finishing after their socket closed (kept referenced until done).
_background: set[asyncio.Task[None]] = set()
POLICY_VIOLATION = 1008


async def _send_error(ws: WebSocket, code: str, message: str) -> None:
    await ws.send_json({"type": "error", "code": code, "message": message})


async def _context(ws: WebSocket, token: str) -> TenantContext | None:
    settings: Settings = ws.app.state.settings
    async with transaction(ws.app.state.engine) as session:
        try:
            user = await auth_service.authenticate(session, settings, token, None)
        except AppError:
            return None
        return await resolve_tenant_context(session, user, user.active_tenant_id)


@router.websocket("/api/v1/chat/ws")
async def chat_socket(ws: WebSocket) -> None:
    settings: Settings = ws.app.state.settings
    origin = ws.headers.get("origin")
    if origin is not None and origin not in settings.cors_origins:
        await ws.close(code=POLICY_VIOLATION)
        return
    await ws.accept()

    try:
        first: dict[str, Any] = json.loads(
            await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
        )
    except (TimeoutError, json.JSONDecodeError, WebSocketDisconnect):
        await ws.close(code=POLICY_VIOLATION)
        return
    token = str(first.get("token", "")) if first.get("type") == "auth" else ""
    if not token or await _context(ws, token) is None:
        await _send_error(ws, "UNAUTHENTICATED", "Sign in and select a family first.")
        await ws.close(code=POLICY_VIOLATION)
        return
    await ws.send_json({"type": "ready"})

    ai: AIServices = ws.app.state.ai
    cancel = asyncio.Event()
    current: asyncio.Task[None] | None = None

    async def run_turn(ctx: TenantContext, content: str, conversation_id: uuid.UUID | None) -> None:
        connected = True
        try:
            async for event in chat_turn(
                ws.app.state.engine,
                ai,
                ctx,
                settings=settings,
                content=content,
                conversation_id=conversation_id,
                cancel=cancel,
            ):
                if not connected:
                    continue  # keep draining so the turn is saved (as cancelled)
                try:
                    await ws.send_json(event)
                except Exception:
                    # The client went away: stop the model and let chat_turn persist the
                    # partial reply as "cancelled" instead of abandoning it mid-stream.
                    connected = False
                    cancel.set()
        except AppError as exc:
            await _send_error(ws, exc.code, exc.message)
        except Exception:
            logger.exception("chat_turn_failed")
            await _send_error(ws, "INTERNAL_ERROR", "Something went wrong.")

    try:
        while True:
            message: dict[str, Any] = json.loads(await ws.receive_text())
            kind = message.get("type")
            if kind == "auth":
                token = str(message.get("token", ""))
            elif kind == "cancel":
                cancel.set()
            elif kind == "user_message":
                if current is not None and not current.done():
                    await _send_error(ws, "BUSY", "Wait for the current reply to finish.")
                    continue
                ctx = await _context(ws, token)
                if ctx is None:
                    await _send_error(
                        ws, "UNAUTHENTICATED", "Your session has ended. Sign in again."
                    )
                    continue
                raw_id = message.get("conversation_id")
                try:
                    conversation_id = uuid.UUID(str(raw_id)) if raw_id else None
                except ValueError:
                    await _send_error(ws, "INVALID_REQUEST", "Unknown conversation.")
                    continue
                cancel.clear()
                current = asyncio.create_task(
                    run_turn(ctx, str(message.get("content", "")), conversation_id)
                )
            else:
                await _send_error(ws, "INVALID_REQUEST", "Unknown message type.")
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    finally:
        cancel.set()
        if current is not None and not current.done():
            # Let the turn wind down and persist itself; never cancel it mid-write.
            _background.add(current)
            current.add_done_callback(_background.discard)
