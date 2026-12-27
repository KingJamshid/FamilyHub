"""IMAP/SMTP email accounts (Gmail, iCloud Mail, Yahoo, Fastmail and others).

* Encrypted transport only: IMAP over TLS (993); SMTP over TLS (465) or STARTTLS (587).
* Server names are checked against the public-address rule before every connection.
* App passwords are recommended (Gmail and iCloud require them with two-step sign-in).
* Mail content is untrusted. Search terms are sent as an IMAP literal, never spliced into
  the command, so a search can't inject IMAP commands.

The stdlib imaplib is synchronous, so IMAP work runs in a worker thread.
"""

import asyncio
import contextlib
import email
import email.policy
import imaplib
import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage, Message
from email.utils import formatdate, make_msgid, parsedate_to_datetime
from typing import Any, Protocol, TypeVar, cast

import aiosmtplib
from bs4 import BeautifulSoup

from app.api.errors import AppError
from app.tools.web import BlockedAddressError, check_host

IMAP_PORTS = (993,)
SMTP_PORTS = (465, 587)
TIMEOUT = 20
MAX_MESSAGE_BYTES = 2 * 1024 * 1024
MAX_BODY_CHARS = 4000
DRAFT_FLAG = r"\Draft"
T = TypeVar("T")

# Settings for well-known providers, keyed by the address's domain.
PRESETS: dict[str, tuple[str, str, int]] = {
    "gmail.com": ("imap.gmail.com", "smtp.gmail.com", 587),
    "googlemail.com": ("imap.gmail.com", "smtp.gmail.com", 587),
    "icloud.com": ("imap.mail.me.com", "smtp.mail.me.com", 587),
    "me.com": ("imap.mail.me.com", "smtp.mail.me.com", 587),
    "mac.com": ("imap.mail.me.com", "smtp.mail.me.com", 587),
    "yahoo.com": ("imap.mail.yahoo.com", "smtp.mail.yahoo.com", 465),
    "yahoo.co.uk": ("imap.mail.yahoo.com", "smtp.mail.yahoo.com", 465),
    "fastmail.com": ("imap.fastmail.com", "smtp.fastmail.com", 465),
}


class MailError(AppError):
    status_code = 502
    code = "MAIL_ERROR"
    message = "The email server couldn't complete that request."


@dataclass(frozen=True, slots=True)
class Account:
    address: str
    username: str
    password: str
    imap_host: str
    smtp_host: str
    smtp_port: int
    imap_port: int = 993


@dataclass(frozen=True, slots=True)
class Summary:
    uid: str
    sender: str
    subject: str
    date: str
    preview: str


@dataclass(frozen=True, slots=True)
class FullMessage:
    sender: str
    to: str
    subject: str
    date: str
    body: str


def preset_for(address: str) -> tuple[str, str, int] | None:
    return PRESETS.get(address.rsplit("@", 1)[-1].lower())


def search_term(query: str) -> bytes:
    """Printable text only, as UTF-8 for an IMAP literal (no CR/LF, no control chars)."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", query).strip()[:200]
    return cleaned.encode()


def _text(message: Message) -> str:
    if message.is_multipart():
        parts = list(message.walk())
        part = next((p for p in parts if p.get_content_type() == "text/plain"), None) or next(
            (p for p in parts if p.get_content_type() == "text/html"), None
        )
    else:
        part = message
    if part is None:
        return ""
    payload = part.get_payload(decode=True)
    charset = part.get_content_charset() or "utf-8"
    raw = payload.decode(charset, errors="replace") if isinstance(payload, bytes) else ""
    if part.get_content_type() == "text/html":
        raw = BeautifulSoup(raw, "html.parser").get_text(" ")
    return " ".join(raw.split())


def _date(message: Message) -> str:
    try:
        return f"{parsedate_to_datetime(str(message.get('Date', ''))):%Y-%m-%d %H:%M}"
    except (TypeError, ValueError):
        return ""


def parse(raw: bytes) -> FullMessage:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    return FullMessage(
        sender=str(message.get("From", "")),
        to=str(message.get("To", "")),
        subject=str(message.get("Subject", "")),
        date=_date(message),
        body=_text(message)[:MAX_BODY_CHARS],
    )


def compose(account: Account, to: list[str], subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = account.address
    message["To"] = ", ".join(to)
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=account.address.rsplit("@", 1)[-1])
    message.set_content(body)
    return message


_LIST_LINE = re.compile(r'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')


def drafts_folder(lines: list[str]) -> str:
    r"""The folder flagged \Drafts in a LIST reply (e.g. "[Gmail]/Drafts"), else Drafts."""
    for line in lines:
        match = _LIST_LINE.match(line.strip())
        if match and r"\drafts" in match.group("flags").lower():
            return match.group("name").strip().strip('"')
    return "Drafts"


class Client(Protocol):
    async def verify(self, account: Account) -> None: ...
    async def search(self, account: Account, query: str, limit: int) -> list[Summary]: ...
    async def read(self, account: Account, uid: str) -> FullMessage: ...
    async def save_draft(self, account: Account, message: EmailMessage) -> None: ...
    async def send(self, account: Account, message: EmailMessage) -> None: ...


async def _check(account: Account) -> None:
    try:
        await check_host(account.imap_host, account.imap_port, IMAP_PORTS)
        await check_host(account.smtp_host, account.smtp_port, SMTP_PORTS)
    except BlockedAddressError as exc:
        raise MailError(str(exc)) from exc


def _parts(data: Any) -> list[bytes]:
    """The literal payloads of an imaplib FETCH reply."""
    items = cast(list[Any], data or [])
    found: list[bytes] = []
    for item in items:
        if isinstance(item, tuple):
            pair = cast(tuple[Any, ...], item)
            if len(pair) > 1 and isinstance(pair[1], bytes):
                found.append(pair[1])
    return found


class ImapSmtpClient:
    def _imap(self, account: Account) -> imaplib.IMAP4_SSL:
        context = ssl.create_default_context()
        imap = imaplib.IMAP4_SSL(
            account.imap_host, account.imap_port, ssl_context=context, timeout=TIMEOUT
        )
        try:
            imap.login(account.username, account.password)
        except imaplib.IMAP4.error as exc:
            imap.shutdown()
            raise MailError("The email server didn't accept that username and password.") from exc
        return imap

    async def _run(self, account: Account, work: Callable[[imaplib.IMAP4_SSL], T]) -> T:
        await _check(account)

        def job() -> T:
            imap = self._imap(account)
            try:
                return work(imap)
            finally:
                with contextlib.suppress(imaplib.IMAP4.error, OSError):
                    imap.logout()

        try:
            return await asyncio.to_thread(job)
        except MailError:
            raise
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError("The email server couldn't be reached.") from exc

    async def _smtp(self, account: Account) -> aiosmtplib.SMTP:
        smtp = aiosmtplib.SMTP(
            hostname=account.smtp_host,
            port=account.smtp_port,
            use_tls=account.smtp_port == 465,
            start_tls=account.smtp_port == 587,
            timeout=TIMEOUT,
        )
        await smtp.connect()
        await smtp.login(account.username, account.password)
        return smtp

    async def verify(self, account: Account) -> None:
        await self._run(account, lambda imap: imap.select("INBOX", readonly=True))
        try:
            smtp = await self._smtp(account)
            await smtp.quit()
        except aiosmtplib.SMTPAuthenticationError as exc:
            raise MailError("The outgoing mail server didn't accept that password.") from exc
        except aiosmtplib.SMTPException as exc:
            raise MailError("The outgoing mail server couldn't be reached.") from exc

    async def search(self, account: Account, query: str, limit: int) -> list[Summary]:
        term = search_term(query)

        def work(imap: imaplib.IMAP4_SSL) -> list[Summary]:
            imap.select("INBOX", readonly=True)
            if term:
                # Sent as a literal: no injection into the command.
                imap.literal = term  # pyright: ignore[reportAttributeAccessIssue]
                status, data = imap.uid("SEARCH", "CHARSET", "UTF-8", "TEXT")
            else:
                status, data = imap.uid("SEARCH", "ALL")
            first = (data or [b""])[0]
            if status != "OK" or not isinstance(first, bytes):
                return []
            found: list[Summary] = []
            for uid in first.split()[-limit:][::-1]:  # newest first
                status, data = imap.uid(
                    "FETCH",
                    uid.decode(),
                    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.600>)",
                )
                chunks = _parts(data)
                if status != "OK" or not chunks:
                    continue
                headers = email.message_from_bytes(chunks[0], policy=email.policy.default)
                preview = chunks[1].decode("utf-8", errors="replace") if len(chunks) > 1 else ""
                found.append(
                    Summary(
                        uid=uid.decode(),
                        sender=str(headers.get("From", "")),
                        subject=str(headers.get("Subject", "")) or "(no subject)",
                        date=_date(headers),
                        preview=" ".join(preview.split())[:200],
                    )
                )
            return found

        return await self._run(account, work)

    async def read(self, account: Account, uid: str) -> FullMessage:
        if not uid.isdigit():
            raise MailError("That email id isn't valid.")

        def work(imap: imaplib.IMAP4_SSL) -> FullMessage:
            imap.select("INBOX", readonly=True)
            status, data = imap.uid("FETCH", uid, f"(BODY.PEEK[]<0.{MAX_MESSAGE_BYTES}>)")
            chunks = _parts(data)
            if status != "OK" or not chunks:
                raise MailError("That email wasn't found.")
            return parse(chunks[0])

        return await self._run(account, work)

    async def save_draft(self, account: Account, message: EmailMessage) -> None:
        def work(imap: imaplib.IMAP4_SSL) -> None:
            status, folders = imap.list()
            listed = [
                f.decode(errors="replace")
                for f in cast(list[Any], folders or [])
                if isinstance(f, bytes)
            ]
            drafts = drafts_folder(listed if status == "OK" else [])
            status, _ = imap.append(
                f'"{drafts}"',
                DRAFT_FLAG,
                imaplib.Time2Internaldate(time.time()),
                message.as_bytes(),
            )
            if status != "OK":
                raise MailError("The email server didn't save the draft.")

        await self._run(account, work)

    async def send(self, account: Account, message: EmailMessage) -> None:
        await _check(account)
        try:
            smtp = await self._smtp(account)
            try:
                await smtp.send_message(message)
            finally:
                await smtp.quit()
        except aiosmtplib.SMTPException as exc:
            raise MailError("The email couldn't be sent.") from exc


# Tests replace this with a fake.
client: Client = ImapSmtpClient()
