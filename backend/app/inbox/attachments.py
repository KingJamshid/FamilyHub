"""Reading an email's attachments for the Inbox (ADR 0010).

School letters, consent forms and fixture lists often arrive as a PDF or Word file with
a one-line email. The Inbox reads the text of such attachments along with the email:

* only files attached to the email (not pictures in the signature, not attached emails
  or cloud links), of the types the vault can read (PDF, Word, Excel, text);
* at most a few per email, each within a size limit, and only their first part;
* the text is untrusted, like the email body, and is never stored: only what's found.

Reading an attachment has no side effects (nobody is notified), unlike opening a link.
"""

import base64
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import structlog

from app.integrations import microsoft
from app.vault.ingestion import UnreadableDocumentError, effective_type, extract_text, is_ingestible

logger = structlog.get_logger(__name__)

MAX_ATTACHMENTS = 3
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENT_CHARS = 4000  # each; the start of a letter or form is what matters
FILE_ATTACHMENT = "#microsoft.graph.fileAttachment"


@dataclass(frozen=True, slots=True)
class Attachment:
    name: str
    text: str


def _readable(entry: dict[str, Any]) -> bool:
    return (
        entry.get("@odata.type") == FILE_ATTACHMENT
        and not entry.get("isInline")
        and 0 < int(entry.get("size") or 0) <= MAX_ATTACHMENT_BYTES
        and is_ingestible(str(entry.get("contentType") or ""), str(entry.get("name") or ""))
    )


async def read_attachments(graph: microsoft.GraphClient, message_id: str) -> list[Attachment]:
    """The text of the email's readable attachments. A file that can't be read is
    skipped (the email itself is still read); so is everything if Outlook refuses."""
    base = f"/me/messages/{quote(message_id, safe='')}/attachments"
    headers = {"Prefer": microsoft.IMMUTABLE_IDS}
    try:
        listing = await graph.request(
            "GET",
            base,
            params={"$select": "id,name,contentType,size,isInline"},
            headers=headers,
        )
    except microsoft.MicrosoftError:
        logger.warning("inbox_attachments_unlisted")
        return []
    entries = [e for e in microsoft.objects(microsoft.obj(listing).get("value")) if _readable(e)]
    found: list[Attachment] = []
    for entry in entries[:MAX_ATTACHMENTS]:
        name = str(entry.get("name") or "attachment")[:200]
        try:
            data = microsoft.obj(
                await graph.request(
                    "GET", f"{base}/{quote(str(entry.get('id')), safe='')}", headers=headers
                )
            )
            raw = base64.b64decode(str(data.get("contentBytes") or ""), validate=True)
            kind = effective_type(str(entry.get("contentType") or ""), name)
            lines = (
                " ".join(line.split()) for line in (await extract_text(raw, kind)).splitlines()
            )
            text = "\n".join(line for line in lines if line)
        except (microsoft.MicrosoftError, UnreadableDocumentError, ValueError):
            logger.warning("inbox_attachment_unreadable", content_type=entry.get("contentType"))
            continue
        if text:
            found.append(Attachment(name, text[:MAX_ATTACHMENT_CHARS]))
    return found
