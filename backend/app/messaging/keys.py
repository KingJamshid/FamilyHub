"""Generate a VAPID key pair for web push.

    uv run python -m app.messaging.keys

prints VAPID_PRIVATE_KEY / VAPID_PUBLIC_KEY lines for backend/.env (scripts/setup.ps1
runs this automatically). The private key stays on the server; the public key is given
to browsers when they subscribe.
"""

import base64
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_vapid() -> tuple[str, str]:
    """(private, public): raw private scalar and uncompressed public point, base64url."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64url(private), _b64url(public)


if __name__ == "__main__":
    private_key, public_key = generate_vapid()
    sys.stdout.write(f"VAPID_PRIVATE_KEY={private_key}\nVAPID_PUBLIC_KEY={public_key}\n")
