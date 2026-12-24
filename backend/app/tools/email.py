"""Email tools over Microsoft Graph (BUILD_SPEC §21, §54).

* search / read: low risk, read-only.
* draft: saves to the member's Outlook Drafts folder; reversible, no confirmation.
* send: high risk, always needs the member's own confirmation (children: a guardian).

Email bodies are external, untrusted content.
"""

from typing import Any

from bs4 import BeautifulSoup
from pydantic import EmailStr, Field

from app.integrations import microsoft
from app.integrations.service import microsoft_connection
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

MAX_BODY_CHARS = 4000


async def graph_client(tool_ctx: ToolContext) -> microsoft.GraphClient | None:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        connection = await microsoft_connection(session, tool_ctx.ctx)
    if connection is None:
        return None
    return microsoft.GraphClient(
        tool_ctx.settings, tool_ctx.secrets, tool_ctx.ctx, tool_ctx.engine, connection.id
    )


async def has_microsoft(tool_ctx: ToolContext) -> bool:
    if not microsoft.configured(tool_ctx.settings):
        return False
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        return await microsoft_connection(session, tool_ctx.ctx) is not None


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


# --- search -------------------------------------------------------------------------


class SearchArgs(ToolArgs):
    query: str = Field(
        min_length=1, max_length=200, description="Words, a sender or a subject to look for"
    )
    limit: int = Field(default=8, ge=1, le=20)


async def search(tool_ctx: ToolContext, args: SearchArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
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
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    messages = microsoft.objects(microsoft.obj(data).get("value"))
    if not messages:
        return ToolResult(True, "No matching emails.")
    lines = [
        f"- [{m['id']}] {m.get('receivedDateTime', '')[:16].replace('T', ' ')} from {_sender(m)}: "
        f"{m.get('subject', '(no subject)')}\n  {m.get('bodyPreview', '')[:200]}"
        for m in messages
    ]
    return ToolResult(True, "Emails (use the id in brackets to read one):\n" + "\n".join(lines))


EMAIL_SEARCH = ToolDefinition(
    name="email.search",
    version=1,
    description="Search the person's email inbox. Returns ids, senders, subjects and previews.",
    input_model=SearchArgs,
    handler=search,
    permissions=(P.EMAIL_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("email",),
    available=has_microsoft,
    summarise=lambda a: f"Search email for “{a.query}”",
)


# --- read ---------------------------------------------------------------------------


class ReadArgs(ToolArgs):
    message_id: str = Field(min_length=10, max_length=300, description="Id from email_search")


async def read(tool_ctx: ToolContext, args: ReadArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        m = await graph.request(
            "GET",
            f"/me/messages/{args.message_id}",
            params={"$select": "subject,from,toRecipients,receivedDateTime,body"},
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    m = microsoft.obj(m)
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
    version=1,
    description="Read one email in full, by its id.",
    input_model=ReadArgs,
    handler=read,
    permissions=(P.EMAIL_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("email",),
    available=has_microsoft,
    summarise=lambda a: "Read an email",
)


# --- draft and send -----------------------------------------------------------------


class ComposeArgs(ToolArgs):
    to: list[EmailStr] = Field(min_length=1, max_length=10, description="Recipient email addresses")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10000, description="Plain-text message body")


async def draft(tool_ctx: ToolContext, args: ComposeArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        await graph.request(
            "POST",
            "/me/messages",
            body=_message(args.subject, args.body, [str(t) for t in args.to]),
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(
        True, f"Draft saved in Outlook Drafts: “{args.subject}” to {', '.join(map(str, args.to))}."
    )


async def send(tool_ctx: ToolContext, args: ComposeArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Microsoft account is connected.")
    try:
        await graph.request(
            "POST",
            "/me/sendMail",
            body={
                "message": _message(args.subject, args.body, [str(t) for t in args.to]),
                "saveToSentItems": True,
            },
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Sent “{args.subject}” to {', '.join(map(str, args.to))}.")


def _compose_summary(verb: str) -> Any:
    def summary(a: ComposeArgs) -> str:
        return f"{verb} email to {', '.join(map(str, a.to))}: “{a.subject}”\n\n{a.body[:500]}"

    return summary


EMAIL_DRAFT = ToolDefinition(
    name="email.draft",
    version=1,
    description="Write a draft email and save it in Outlook Drafts (doesn't send it).",
    input_model=ComposeArgs,
    handler=draft,
    permissions=(P.EMAIL_DRAFT,),
    risk=Risk.MEDIUM,
    data_scopes=("email",),
    available=has_microsoft,
    summarise=_compose_summary("Draft"),
)

EMAIL_SEND = ToolDefinition(
    name="email.send",
    version=1,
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
    available=has_microsoft,
    summarise=_compose_summary("Send"),
)
