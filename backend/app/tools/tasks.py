"""Task tools: what's left to do, add a task, tick one off (BUILD_SPEC §22, §68.14).

They act as the person asking, through the task service, so the usual rules apply: each
person sees only the lists they can see (their own, the family's, a parent sees their
children's), and a child can't assign to others. Low risk: tasks stay inside Jarvis.
Times are local to the family's time zone.
"""

import re
import uuid
from datetime import datetime

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.reminders.service import find_member, tenant_timezone
from app.tasks import service as tasks
from app.tasks.recurrence import zone
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

MAX_LISTED = 60
STATUS_WORDS = {
    "inbox": "new",
    "not_started": "to do",
    "in_progress": "in progress",
    "waiting": "waiting",
    "needs_review": "needs checking",
    "completed": "done",
    "cancelled": "cancelled",
}


def _local(at: datetime, tz: str) -> datetime:
    """A time the model gave in local time (with or without an offset), as UTC-aware."""
    return at.replace(tzinfo=zone(tz)) if at.tzinfo is None else at


def _line(view: tasks.TaskView, tz: str) -> str:
    t = view.task
    parts = [f"- [{STATUS_WORDS.get(t.status, t.status)}] {t.title}", f"list: {view.list_name}"]
    if view.people:
        parts.append("for " + " and ".join(name for _, name in view.people))
    elif view.assignee_name:
        parts.append(f"for {view.assignee_name}")
    if t.due_at is not None:
        parts.append(f"due {t.due_at.astimezone(zone(tz)):%a %d %b %H:%M}")
    return "; ".join(parts) + f" (id: {t.id})"


class ListArgs(ToolArgs):
    person: str | None = Field(
        default=None, max_length=80, description="Only tasks for this family member"
    )
    include_done: bool = Field(default=False, description="Also show finished tasks")


async def list_(tool_ctx: ToolContext, args: ListArgs) -> ToolResult:
    ctx = tool_ctx.ctx
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        assignee: uuid.UUID | None = None
        if args.person:
            assignee = await find_member(session, ctx, args.person)
            if assignee is None:
                return ToolResult.error(
                    "UNKNOWN_PERSON", f"There's no one called “{args.person}” in the family."
                )
        views = await tasks.list_tasks(
            session, ctx, assignee_id=assignee, include_closed=args.include_done
        )
        tz = await tenant_timezone(session, ctx)
    if not views:
        return ToolResult(True, "No tasks to show.")
    shown = views[:MAX_LISTED]
    more = len(views) - len(shown)
    text = "Tasks (soonest due first):\n" + "\n".join(_line(v, tz) for v in shown)
    return ToolResult(True, text + (f"\n…and {more} more." if more else ""))


TASKS_LIST = ToolDefinition(
    name="tasks.list",
    version=1,
    description=(
        "List the tasks the person asking can see: what's left to do, who it's for and when"
        " it's due ('what's left to do this week?', 'what does Lila still have to do?')."
    ),
    input_model=ListArgs,
    handler=list_,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("tasks",),
    summarise=lambda a: f"List tasks{f' for {a.person}' if a.person else ''}",
)


def _names(text: str) -> list[str]:
    """'Sam and Alex', 'Sam, Alex & Jo' -> each name."""
    return [n.strip() for n in re.split(r",|&|\band\b", text) if n.strip()]


class CreateArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=200, description="What needs doing")
    due: datetime | None = Field(
        default=None, description="When it's due, in local time, e.g. 2027-01-08T09:00"
    )
    for_person: str | None = Field(
        default=None,
        max_length=200,
        description="Who it's for: a family member's name, or several ('Sam and Alex')",
    )
    list_name: str | None = Field(
        default=None, max_length=120, description="A task list's name; default: the family list"
    )
    notes: str = Field(default="", max_length=2000)


async def _choose_list(
    session: AsyncSession, tool_ctx: ToolContext, name: str | None
) -> uuid.UUID | None:
    """The named list, else the family's shared list, else the person's own."""
    ctx = tool_ctx.ctx
    await tasks.ensure_default_lists(session, ctx)
    writable = [v.task_list for v in await tasks.list_lists(session, ctx) if v.can_write]
    if name:
        wanted = name.strip().casefold()
        return next((t.id for t in writable if t.name.casefold() == wanted), None)
    shared = [t for t in writable if t.visibility == "family_shared"]
    own = [t for t in writable if t.owner_membership_id == ctx.membership_id]
    chosen = (shared or own or writable)[:1]
    return chosen[0].id if chosen else None


async def create(tool_ctx: ToolContext, args: CreateArgs) -> ToolResult:
    ctx = tool_ctx.ctx
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        people: list[uuid.UUID] = []
        for name in _names(args.for_person or ""):
            person = await find_member(session, ctx, name)
            if person is None:
                return ToolResult.error(
                    "UNKNOWN_PERSON", f"There's no one called “{name}” in the family."
                )
            people.append(person)
        list_id = await _choose_list(session, tool_ctx, args.list_name)
        if list_id is None:
            return ToolResult.error(
                "UNKNOWN_LIST",
                f"There's no list called “{args.list_name}” they can add to."
                if args.list_name
                else "There's no list they can add to.",
            )
        tz = await tenant_timezone(session, ctx)
        try:
            task = await tasks.create_task(
                session,
                ctx,
                list_id=list_id,
                title=args.title,
                description=args.notes,
                assignee_membership_ids=people,
                due_at=_local(args.due, tz) if args.due else None,
            )
        except AppError as exc:
            return ToolResult.error(exc.code, exc.message)
        [view] = await tasks.list_tasks(session, ctx, task_id=task.id)
    return ToolResult(True, "Added the task: " + _line(view, tz).removeprefix("- "))


TASKS_CREATE = ToolDefinition(
    name="tasks.create",
    version=1,
    description=(
        "Add a task to the family's task list (or a named list), optionally for a family"
        " member and with a due time ('add sign Ayda's trip form by Friday')."
    ),
    input_model=CreateArgs,
    handler=create,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    data_scopes=("tasks",),
    summarise=lambda a: f"Add task: “{a.title}”{f' for {a.for_person}' if a.for_person else ''}",
)


class CompleteArgs(ToolArgs):
    task_id: uuid.UUID = Field(description="The id from tasks_list")


async def complete(tool_ctx: ToolContext, args: CompleteArgs) -> ToolResult:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        try:
            task = await tasks.change_status(session, tool_ctx.ctx, args.task_id, "completed")
        except AppError as exc:
            return ToolResult.error(exc.code, exc.message or "That task can't be ticked off.")
    if task.status == "needs_review":
        return ToolResult(True, f"Marked “{task.title}” done; it's waiting for a parent to check.")
    return ToolResult(True, f"Ticked off “{task.title}”.")


TASKS_COMPLETE = ToolDefinition(
    name="tasks.complete",
    version=1,
    description="Mark one of the tasks done, by its id from tasks_list.",
    input_model=CompleteArgs,
    handler=complete,
    permissions=(P.TASKS_PERSONAL_WRITE,),
    risk=Risk.LOW,
    data_scopes=("tasks",),
    summarise=lambda _a: "Tick off a task",
)
