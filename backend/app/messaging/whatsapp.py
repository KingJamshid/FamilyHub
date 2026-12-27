"""Signing between Jarvis and a family's WhatsApp bridge (ADR 0008).

Each family's bridge (bridge/whatsapp, run by app/messaging/bridges.py) listens on
127.0.0.1 only, and every request in either direction is signed with that family's own
shared secret, with a timestamp so a captured request can't be replayed. Nothing else on
the machine can inject a message or send one.
"""

import hashlib
import hmac
import time

MAX_TEXT = 4096  # WhatsApp's limit for one text message
# Bridge requests older than this are refused (stops replaying a captured request).
BRIDGE_MAX_AGE_SECONDS = 300


def digits(address: str) -> str:
    return "".join(c for c in address if c.isdigit())


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_valid(secret: str, body: bytes, header: str | None) -> bool:
    if not secret or not header:
        return False
    return hmac.compare_digest(sign(secret, body), header)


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
