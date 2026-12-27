"""Email tools over Microsoft Graph and IMAP/SMTP accounts (BUILD_SPEC §21, §54).

* search / read: low risk, read-only. Search covers every account the person connected.
* draft: saves to the account's Drafts folder; reversible, no confirmation.
* send: high risk, always needs the member's own confirmation (children: a guardian).

Accounts are personal: a member's tools only ever use their own. Email bodies are
external, untrusted content.
"""

import uuid
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup
from pydantic import EmailStr, Field

from app.database.entities import IntegrationConnection
from app.integrations import family, mail, microsoft
from app.integrations.service import (
    microsoft_connection,
    open_secret,
)
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

MAX_BODY_CHARS = 4000


async def _family_email(tool_ctx: ToolContext) -> IntegrationConnection | None:
    if not family.can_read_email(tool_ctx.ctx):
        return None
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        return (await family.family_accounts(session, tool_ctx.ctx)).email


async def graph_client(tool_ctx: ToolContext) -> microsoft.GraphClient | None:
    """For the family's Outlook account: its email (if that's the family's email) and its
    calendar. The calendar tool checks it's the family's calendar itself."""
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        connection = await microsoft_connection(session, tool_ctx.ctx)
    if connection is None:
        return None
    return microsoft.GraphClient(
        tool_ctx.settings, tool_ctx.secrets, tool_ctx.ctx, tool_ctx.engine, connection.id
    )


async def has_microsoft(tool_ctx: ToolContext) -> bool:
    """Whether the family's email is its Outlook account."""
    email = await _family_email(tool_ctx)
    return email is not None and email.kind == "microsoft"


@dataclass(frozen=True, slots=True)
class MailAccount:
    connection: IntegrationConnection
    account: mail.Account


async def imap_accounts(tool_ctx: ToolContext) -> list[MailAccount]:
    email = await _family_email(tool_ctx)
    accounts: list[MailAccount] = []
    for c in [email] if email is not None and email.kind == "imap" else []:
        secret = open_secret(tool_ctx.secrets, c)
        if secret:
            accounts.append(MailAccount(c, mail.Account(**secret)))
    return accounts


async def has_email(tool_ctx: ToolContext) -> bool:
    return await has_microsoft(tool_ctx) or bool(await imap_accounts(tool_ctx))


def _sender(message: dict[str, Any]) -> str:
    address = microsoft.obj(microsoft.obj(message.get("from")).get("emailAddress"))
    name, email = str(address.get("name", "")), str(address.get("address", ""))
    return f"{name} <{email}>" if name and email else (email or name or "unknown")


def _text(body: dict[str, Any]) -> str:
    content = str(body.get("content", ""))
    if body.get("contentType") == "html":
        content = BeautifulSoup(content, "html.parser").get_text(" ")
    return " ".join(content.split())


def _recipients(addresses: list[str]) -> list[dict[str, Any]]:
    return [{"emailAddress": {"address": a}} for a in addresses]


def _message(subject: str, body: str, to: list[str]) -> dict[str, Any]:
    return {
        "subject": subject,
        "body": {"contentType": "Text", "content": body},
        "toRecipients": _recipients(to),
    }


def _imap_ref(connection: IntegrationConnection, uid: str) -> str:
    return f"imap:{connection.id}:{uid}"


def _parse_imap_ref(ref: str) -> tuple[uuid.UUID, str] | None:
    parts = ref.split(":")
    if len(parts) != 3 or parts[0] != "imap" or not parts[2].isdigit():
        return None
    try:
        return uuid.UUID(parts[1]), parts[2]
    except ValueError:
        return None


# --- search -------------------------------------------------------------------------


class SearchArgs(ToolArgs):
    query: str = Field(
        min_length=1, max_length=200, description="Words, a sender or a subject to look for"
    )
    limit: int = Field(default=8, ge=1, le=20)


async def _search_microsoft(tool_ctx: ToolContext, args: SearchArgs) -> list[str]:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return []
    data = await graph.request(
        "GET",
        "/me/messages",
        params={
            "$search": f'"{args.query.replace(chr(34), "")}"',
            "$top": args.limit,
            "$select": "id,subject,from,receivedDateTime,bodyPreview,isRead",
        },
        headers={"ConsistencyLevel": "eventual"},
    )
    return [
        f"- [{m['id']}] {m.get('receivedDateTime', '')[:16].replace('T', ' ')} from {_sender(m)}: "
        f"{m.get('subject', '(no subject)')}\n  {m.get('bodyPreview', '')[:200]}"
        for m in microsoft.objects(microsoft.obj(data).get("value"))
    ]


async def search(tool_ctx: ToolContext, args: SearchArgs) -> ToolResult:
    lines: list[str] = []
    problems: list[str] = []
    try:
        lines += await _search_microsoft(tool_ctx, args)
    except microsoft.MicrosoftError as exc:
        problems.append(f"Outlook: {exc.message}")
    for box in await imap_accounts(tool_ctx):
        try:
            found = await mail.client.search(box.account, args.query, args.limit)
        except mail.MailError as exc:
            problems.append(f"{box.account.address}: {exc.message}")
            continue
        lines += [
            f"- [{_imap_ref(box.connection, m.uid)}] {m.date} from {m.sender}: {m.subject}"
            f"\n  {m.preview}"
            for m in found
        ]
    if not lines and problems:
        return ToolResult.error("EMAIL_UNAVAILABLE", "; ".join(problems))
    text = (
        "Emails (use the id in brackets to read one):\n" + "\n".join(lines)
        if lines
        else "No matching emails."
    )
    if problems:
        text += "\nCouldn't search: " + "; ".join(problems)
    return ToolResult(True, text)


EMAIL_SEARCH = ToolDefinition(
    name="email.search",
    version=2,
    description=(
        "Search the person's email (every account they connected). Returns ids, senders,"
        " subjects and previews."
    ),
    input_model=SearchArgs,
    handler=search,
    permissions=(P.EMAIL_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("email",),
    available=has_email,
    summarise=lambda a: f"Search email for “{a.query}”",
)


# --- read ---------------------------------------------------------------------------


class ReadArgs(ToolArgs):
    message_id: str = Field(min_length=10, max_length=300, description="Id from email_search")


async def read(tool_ctx: ToolContext, args: ReadArgs) -> ToolResult:
    ref = _parse_imap_ref(args.message_id) if args.message_id.startswith("imap:") else None
    if args.message_id.startswith("imap:"):
        box = next(
            (b for b in await imap_accounts(tool_ctx) if ref and b.connection.id == ref[0]), None
        )
        if box is None or ref is None:
            return ToolResult.error("UNKNOWN_EMAIL", "That email isn't in one of your accounts.")
        try:
            m = await mail.client.read(box.account, ref[1])
        except mail.MailError as exc:
            return ToolResult.error(exc.code, exc.message)
        return ToolResult(
            True, f"Subject: {m.subject}\nFrom: {m.sender}\nTo: {m.to}\nDate: {m.date}\n\n{m.body}"
        )
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        data = await graph.request(
            "GET",
            f"/me/messages/{args.message_id}",
            params={"$select": "subject,from,toRecipients,receivedDateTime,body"},
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    m = microsoft.obj(data)
    to = ", ".join(
        str(microsoft.obj(r.get("emailAddress")).get("address", ""))
        for r in microsoft.objects(m.get("toRecipients"))
    )
    body = _text(microsoft.obj(m.get("body")))[:MAX_BODY_CHARS]
    return ToolResult(
        True,
        f"Subject: {m.get('subject', '')}\nFrom: {_sender(m)}\nTo: {to}\n"
        f"Date: {m.get('receivedDateTime', '')}\n\n{body}",
    )


EMAIL_READ = ToolDefinition(
    name="email.read",
    version=2,
    description="Read one email in full, by its id.",
    input_model=ReadArgs,
    handler=read,
    permissions=(P.EMAIL_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("email",),
    available=has_email,
    summarise=lambda a: "Read an email",
)


# --- draft and send -----------------------------------------------------------------


class ComposeArgs(ToolArgs):
    to: list[EmailStr] = Field(min_length=1, max_length=10, description="Recipient email addresses")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10000, description="Plain-text message body")
    from_address: EmailStr | None = Field(
        default=None, description="Which of the person's own addresses to use, if several"
    )


async def _sending_account(
    tool_ctx: ToolContext, args: ComposeArgs
) -> tuple[str, MailAccount | None] | ToolResult:
    """("outlook", None) or ("imap", account), or an error result."""
    outlook = await has_microsoft(tool_ctx)
    boxes = await imap_accounts(tool_ctx)
    if args.from_address:
        wanted = str(args.from_address).lower()
        box = next((b for b in boxes if b.account.address.lower() == wanted), None)
        if box is not None:
            return "imap", box
        if outlook:
            async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
                connection = await microsoft_connection(session, tool_ctx.ctx)
            if connection and str(connection.config.get("account", "")).lower() == wanted:
                return "outlook", None
        return ToolResult.error(
            "UNKNOWN_ACCOUNT", f"{args.from_address} isn't one of your accounts."
        )
    if outlook:
        return "outlook", None
    if boxes:
        return "imap", boxes[0]
    return ToolResult.error("NOT_CONNECTED", "No email account is connected.")


async def draft(tool_ctx: ToolContext, args: ComposeArgs) -> ToolResult:
    chosen = await _sending_account(tool_ctx, args)
    if isinstance(chosen, ToolResult):
        return chosen
    to = [str(t) for t in args.to]
    kind, box = chosen
    if kind == "imap" and box is not None:
        try:
            await mail.client.save_draft(
                box.account, mail.compose(box.account, to, args.subject, args.body)
            )
        except mail.MailError as exc:
            return ToolResult.error(exc.code, exc.message)
        return ToolResult(
            True,
            f"Draft saved in {box.account.address}'s Drafts: “{args.subject}” to {', '.join(to)}.",
        )
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        await graph.request("POST", "/me/messages", body=_message(args.subject, args.body, to))
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Draft saved in Outlook Drafts: “{args.subject}” to {', '.join(to)}.")


async def send(tool_ctx: ToolContext, args: ComposeArgs) -> ToolResult:
    chosen = await _sending_account(tool_ctx, args)
    if isinstance(chosen, ToolResult):
        return chosen
    to = [str(t) for t in args.to]
    kind, box = chosen
    if kind == "imap" and box is not None:
        try:
            await mail.client.send(
                box.account, mail.compose(box.account, to, args.subject, args.body)
            )
        except mail.MailError as exc:
            return ToolResult.error(exc.code, exc.message)
        return ToolResult(
            True, f"Sent “{args.subject}” to {', '.join(to)} from {box.account.address}."
        )
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        await graph.request(
            "POST",
            "/me/sendMail",
            body={"message": _message(args.subject, args.body, to), "saveToSentItems": True},
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Sent “{args.subject}” to {', '.join(to)}.")


def _compose_summary(verb: str) -> Any:
    def summary(a: ComposeArgs) -> str:
        sender = f" from {a.from_address}" if a.from_address else ""
        return (
            f"{verb} email{sender} to {', '.join(map(str, a.to))}: “{a.subject}”\n\n{a.body[:500]}"
        )

    return summary


EMAIL_DRAFT = ToolDefinition(
    name="email.draft",
    version=2,
    description="Write a draft email and save it in the account's Drafts (doesn't send it).",
    input_model=ComposeArgs,
    handler=draft,
    permissions=(P.EMAIL_DRAFT,),
    risk=Risk.MEDIUM,
    data_scopes=("email",),
    available=has_email,
    summarise=_compose_summary("Draft"),
)

EMAIL_SEND = ToolDefinition(
    name="email.send",
    version=2,
    description=(
        "Send an email from the person's account. The person always confirms before it is"
        " actually sent."
    ),
    input_model=ComposeArgs,
    handler=send,
    permissions=(P.EMAIL_SEND,),
    risk=Risk.HIGH,
    requires_confirmation=True,
    child_requires_approval=True,
    data_scopes=("email",),
    available=has_email,
    summarise=_compose_summary("Send"),
)
