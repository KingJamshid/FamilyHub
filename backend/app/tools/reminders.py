"""Reminder tools: set, list and cancel reminders from chat (BUILD_SPEC §22, §68.14).

Low risk: a reminder only sends the person (or, for parents, a child) a message later.
Times are local to the family's time zone.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field

from app.api.errors import AppError
from app.reminders import service as reminders
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult


class CreateArgs(ToolArgs):
    text: str = Field(min_length=1, max_length=300, description="What to remind them about")
    at: datetime = Field(description="When, in local time, e.g. 2026-12-27T17:00")
    repeat: Literal["none", "daily", "weekdays", "weekly", "monthly"] = "none"
    for_person: str | None = Field(
        default=None,
        max_length=80,
        description="A family member's name, to remind them instead of the person asking",
    )


async def create(tool_ctx: ToolContext, args: CreateArgs) -> ToolResult:
    ctx = tool_ctx.ctx
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        recipient: uuid.UUID | None = None
        if args.for_person:
            recipient = await reminders.find_member(session, ctx, args.for_person)
            if recipient is None:
                return ToolResult.error(
                    "UNKNOWN_PERSON", f"There's no one called “{args.for_person}” in the family."
                )
        try:
            reminders.ensure_not_child_reminding_others(ctx, recipient)
            reminder = await reminders.create_reminder(
                session,
                ctx,
                text=args.text,
                remind_at=args.at,
                repeat=args.repeat,
                recipient_membership_id=recipient,
            )
        except AppError as exc:
            return ToolResult.error(exc.code, exc.message)
        tz = await reminders.tenant_timezone(session, ctx)
    when = reminder.remind_at.astimezone(reminders.zone(tz))
    who = f" for {args.for_person}" if args.for_person else ""
    again = "" if args.repeat == "none" else f", repeating {args.repeat}"
    return ToolResult(True, f"Reminder set{who}: “{args.text}” at {when:%a %d %b %H:%M}{again}.")


REMINDERS_CREATE = ToolDefinition(
    name="reminders.create",
    version=1,
    description=(
        "Set a reminder ('remind me at 5 to pick up Dan', 'remind Rosa every weekday at 7"
        " to pack her kit'). It reaches them by WhatsApp, notification or email."
    ),
    input_model=CreateArgs,
    handler=create,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    data_scopes=("reminders",),
    summarise=lambda a: f"Remind {a.for_person or 'you'}: “{a.text}” at {a.at:%a %d %b %H:%M}",
)


class ListArgs(ToolArgs):
    pass


async def list_(tool_ctx: ToolContext, _args: ListArgs) -> ToolResult:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        views = await reminders.list_reminders(session, tool_ctx.ctx)
        tz = await reminders.tenant_timezone(session, tool_ctx.ctx)
    if not views:
        return ToolResult(True, "No reminders are set.")
    return ToolResult(
        True, "Upcoming reminders:\n" + "\n".join(reminders.describe(v, tz) for v in views)
    )


REMINDERS_LIST = ToolDefinition(
    name="reminders.list",
    version=1,
    description="List the reminders set by or for the person asking.",
    input_model=ListArgs,
    handler=list_,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("reminders",),
    summarise=lambda _a: "List reminders",
)


class CancelArgs(ToolArgs):
    reminder_id: uuid.UUID = Field(description="The id from reminders_list")


async def cancel(tool_ctx: ToolContext, args: CancelArgs) -> ToolResult:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        try:
            reminder = await reminders.cancel_reminder(session, tool_ctx.ctx, args.reminder_id)
        except AppError as exc:
            return ToolResult.error(exc.code, "That reminder wasn't found.")
    return ToolResult(True, f"Cancelled the reminder “{reminder.text or 'task reminder'}”.")


REMINDERS_CANCEL = ToolDefinition(
    name="reminders.cancel",
    version=1,
    description="Cancel one of the person's reminders, by its id from reminders_list.",
    input_model=CancelArgs,
    handler=cancel,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    data_scopes=("reminders",),
    summarise=lambda _a: "Cancel a reminder",
)
