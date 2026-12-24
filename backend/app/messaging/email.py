"""Email delivery through an SMTP account Jarvis may send from (free fallback, §70.4)."""

from collections.abc import Awaitable, Callable
from email.message import EmailMessage

import aiosmtplib

from app.config.settings import Settings

# (settings, to, subject, body). Tests replace this.
EmailSender = Callable[[Settings, str, str, str], Awaitable[None]]
sender_override: EmailSender | None = None


def available(settings: Settings) -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


async def send_email(settings: Settings, to: str, subject: str, body: str) -> None:
    if sender_override is not None:
        await sender_override(settings, to, subject, body)
        return
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    await aiosmtplib.send(
        message,
        hostname=settings.smtp_host,
        port=settings.smtp_port,
        username=settings.smtp_username or None,
        password=settings.smtp_password.get_secret_value() or None,
        use_tls=settings.smtp_port == 465,
        start_tls=settings.smtp_port == 587,
        timeout=20,
    )
