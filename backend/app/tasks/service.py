"""Task lists and tasks for families and businesses (BUILD_SPEC §68.4-68.6).

The service, not the UI or an LLM, validates assignments, visibility, permissions and
status transitions.

Who can do what:
* read: `task_read_clause` (visible list, or for me / for a child I guard);
* edit details: writers of the task's list, or the task's creator;
* change status: list writers, the creator, or any of the task's people;
* review (approve / send back): the creator or a guardian of one of its people, never
  one of its people themselves;
* assign to someone else: `tasks.assign` (children don't have it by default).

A task can be for several people (`TaskAssignee`): one shared task, in each of their
lists, that any of them can mark done. The first is also `Task.assignee_membership_id`.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import (
    Reminder,
    Role,
    Task,
    TaskAssignee,
    TaskEvent,
    TaskList,
    TaskListMember,
    Tenant,
    TenantMembership,
    User,
)
from app.database.entities.tasks import PRIORITIES
from app.reminders import service as reminders_service
from app.tasks.recurrence import next_occurrence, validate_rule
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require
from app.tenancy.policies import task_list_read_clause, task_list_write_clause, task_read_clause

# Allowed manual transitions. "completed" may be redirected to "needs_review".
TRANSITIONS: dict[str, frozenset[str]] = {
    "inbox": frozenset({"not_started", "in_progress", "waiting", "completed", "cancelled"}),
    "not_started": frozenset({"in_progress", "waiting", "completed", "cancelled"}),
    "in_progress": frozenset({"not_started", "waiting", "completed", "cancelled"}),
    "waiting": frozenset({"not_started", "in_progress", "completed", "cancelled"}),
    "needs_review": frozenset(),  # only via review()
    "completed": frozenset({"in_progress", "archived"}),
    "cancelled": frozenset({"not_started", "archived"}),
    "archived": frozenset(),
}


# The list shown for a task in a list you can't read (someone's own list).
SHARED_WITH_YOU = "Shared with you"


class InvalidTaskRequestError(AppError):
    code = "INVALID_REQUEST"


class InvalidTransitionError(AppError):
    status_code = 409
    code = "INVALID_TRANSITION"
    message = "That status change isn't allowed."


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ListView:
    task_list: TaskList
    can_write: bool
    owner_name: str | None


@dataclass(frozen=True, slots=True)
class TaskView:
    task: Task
    list_name: str
    assignee_name: str | None
    can_edit: bool
    can_change_status: bool
    can_review: bool
    # Everyone it's for, main person first: (membership id, display name).
    people: list[tuple[uuid.UUID, str]] = field(default_factory=list[tuple[uuid.UUID, str]])


# --- Lists --------------------------------------------------------------------------


async def _member(
    session: AsyncSession, ctx: TenantContext, membership_id: uuid.UUID
) -> tuple[TenantMembership, Role]:
    row = (
        await session.execute(
            select(TenantMembership, Role)
            .join(Role, Role.id == TenantMembership.role_id)
            .where(
                TenantMembership.id == membership_id,
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError
    membership, role = row
    return membership, role


async def create_list(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    name: str,
    category: str,
    for_child_membership_id: uuid.UUID | None = None,
    member_ids: list[uuid.UUID] | None = None,
    color: str | None = None,
    icon: str | None = None,
) -> TaskList:
    owner: uuid.UUID | None
    if for_child_membership_id is not None:
        # A guardian creating a list for their child: owned by the child, visible to
        # the child and their guardians.
        if for_child_membership_id not in ctx.guardian_of:
            raise PermissionDeniedError
        owner, visibility, category = for_child_membership_id, "guardians", "personal"
    elif category == "personal":
        require(ctx, P.TASKS_PERSONAL_WRITE)
        owner, visibility = ctx.membership_id, ("guardians" if ctx.is_child else "private")
    elif category in ("family", "team", "project"):
        require(ctx, P.TASKS_FAMILY_WRITE)
        owner, visibility = None, "family_shared"
    elif category == "shared":
        require(ctx, P.TASKS_PERSONAL_WRITE)
        if ctx.is_child:
            raise PermissionDeniedError
        owner, visibility = ctx.membership_id, "shared_with_users"
    else:
        raise InvalidTaskRequestError("Unknown list category.")

    task_list = TaskList(
        tenant_id=ctx.tenant_id,
        name=name.strip(),
        category=category,
        owner_membership_id=owner,
        visibility=visibility,
        color=color,
        icon=icon,
        created_by_membership_id=ctx.membership_id,
    )
    session.add(task_list)
    await session.flush()
    if visibility == "shared_with_users":
        for member_id in {*(member_ids or []), ctx.membership_id}:
            await _member(session, ctx, member_id)
            session.add(
                TaskListMember(
                    tenant_id=ctx.tenant_id,
                    task_list_id=task_list.id,
                    membership_id=member_id,
                    access_level="admin" if member_id == ctx.membership_id else "write",
                )
            )
        await session.flush()
    await record(
        session,
        ctx,
        "task_list.created",
        resource_type="task_list",
        resource_id=task_list.id,
        metadata={"category": category, "visibility": visibility},
    )
    return task_list


async def ensure_default_lists(session: AsyncSession, ctx: TenantContext) -> None:
    """Idempotently create the caller's personal list and the tenant's shared list."""
    # Pages call this on load, often twice at once (e.g. React's double effects). Without
    # a lock both requests see "no list yet" and both create one. Lock per tenant, since
    # the shared list is per tenant; held until this transaction commits.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"task-list-defaults:{ctx.tenant_id}"},
    )
    if ctx.has(P.TASKS_PERSONAL_WRITE):
        mine = (
            await session.execute(
                select(TaskList.id).where(
                    TaskList.tenant_id == ctx.tenant_id,
                    TaskList.owner_membership_id == ctx.membership_id,
                    TaskList.category == "personal",
                    TaskList.archived_at.is_(None),
                )
            )
        ).first()
        if mine is None:
            await create_list(session, ctx, name="My tasks", category="personal")
    if ctx.has(P.TASKS_FAMILY_WRITE):
        shared = (
            await session.execute(
                select(TaskList.id).where(
                    TaskList.tenant_id == ctx.tenant_id,
                    TaskList.visibility == "family_shared",
                    TaskList.archived_at.is_(None),
                )
            )
        ).first()
        if shared is None:
            name = "Team tasks" if ctx.tenant_type == "business" else "Family jobs"
            await create_list(session, ctx, name=name, category="family")


async def child_list(session: AsyncSession, ctx: TenantContext, child_id: uuid.UUID) -> TaskList:
    """The child's personal list, created by a guardian if it doesn't exist yet."""
    existing = (
        (
            await session.execute(
                select(TaskList).where(
                    TaskList.tenant_id == ctx.tenant_id,
                    TaskList.owner_membership_id == child_id,
                    TaskList.category == "personal",
                    TaskList.archived_at.is_(None),
                    task_list_read_clause(ctx),
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing
    _membership, role = await _member(session, ctx, child_id)
    if not role.is_child:
        raise InvalidTaskRequestError("That member is not a child.")
    return await create_list(
        session, ctx, name="Tasks", category="personal", for_child_membership_id=child_id
    )


async def list_lists(session: AsyncSession, ctx: TenantContext) -> list[ListView]:
    rows = (
        await session.execute(
            select(TaskList, User.display_name)
            .outerjoin(TenantMembership, TenantMembership.id == TaskList.owner_membership_id)
            .outerjoin(User, User.id == TenantMembership.user_id)
            .where(task_list_read_clause(ctx))
            .order_by(TaskList.category, TaskList.sort_order, TaskList.name)
        )
    ).all()
    writable = set(
        (await session.execute(select(TaskList.id).where(task_list_write_clause(ctx)))).scalars()
    )
    return [ListView(lst, lst.id in writable, owner) for lst, owner in rows]


async def _writable_list(session: AsyncSession, ctx: TenantContext, list_id: uuid.UUID) -> TaskList:
    readable = (
        await session.execute(
            select(TaskList).where(TaskList.id == list_id, task_list_read_clause(ctx))
        )
    ).scalar_one_or_none()
    if readable is None:
        raise NotFoundError
    writable = (
        await session.execute(
            select(TaskList.id).where(TaskList.id == list_id, task_list_write_clause(ctx))
        )
    ).scalar_one_or_none()
    if writable is None:
        raise PermissionDeniedError
    return readable


async def archive_list(session: AsyncSession, ctx: TenantContext, list_id: uuid.UUID) -> None:
    task_list = await _writable_list(session, ctx, list_id)
    task_list.archived_at = _now()
    await record(session, ctx, "task_list.archived", resource_type="task_list", resource_id=list_id)


# --- Tasks --------------------------------------------------------------------------


async def _event(
    session: AsyncSession,
    ctx: TenantContext,
    task: Task,
    event_type: str,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    note: str | None = None,
) -> None:
    session.add(
        TaskEvent(
            tenant_id=ctx.tenant_id,
            task_id=task.id,
            membership_id=ctx.membership_id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            note=note,
        )
    )
    await session.flush()


async def _validate_assignee(
    session: AsyncSession, ctx: TenantContext, assignee_id: uuid.UUID | None
) -> bool:
    """Validate the assignee; returns True if this is a guardian assigning to their child."""
    if assignee_id is None or assignee_id == ctx.membership_id:
        return False
    require(ctx, P.TASKS_ASSIGN)
    _membership, role = await _member(session, ctx, assignee_id)
    return role.is_child and assignee_id in ctx.guardian_of


async def _validate_people(
    session: AsyncSession, ctx: TenantContext, people: Sequence[uuid.UUID]
) -> bool:
    """Validate each person; True if any is a child of mine (a parent's assignment)."""
    found = False
    for person in people:
        found = await _validate_assignee(session, ctx, person) or found
    return found


def _people(single: uuid.UUID | None, several: Sequence[uuid.UUID] | None) -> list[uuid.UUID]:
    """One list of people from the single and list forms, in order, without repeats."""
    return list(dict.fromkeys([*([single] if single else []), *(several or [])]))


async def task_people(
    session: AsyncSession, task_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[uuid.UUID, str]]]:
    """Each task's people, main person first."""
    found: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {t: [] for t in task_ids}
    if not task_ids:
        return found
    rows = await session.execute(
        select(TaskAssignee.task_id, TaskAssignee.membership_id, User.display_name)
        .join(TenantMembership, TenantMembership.id == TaskAssignee.membership_id)
        .join(User, User.id == TenantMembership.user_id)
        .where(TaskAssignee.task_id.in_(task_ids))
        .order_by(TaskAssignee.position, TaskAssignee.created_at)
    )
    for task_id, membership_id, name in rows:
        found[task_id].append((membership_id, name))
    return found


async def _ids_of(session: AsyncSession, task: Task) -> list[uuid.UUID]:
    return [m for m, _ in (await task_people(session, [task.id]))[task.id]]


async def _set_people(
    session: AsyncSession, ctx: TenantContext, task: Task, people: Sequence[uuid.UUID]
) -> None:
    await session.execute(delete(TaskAssignee).where(TaskAssignee.task_id == task.id))
    for position, person in enumerate(people):
        session.add(
            TaskAssignee(
                tenant_id=ctx.tenant_id, task_id=task.id, membership_id=person, position=position
            )
        )
    task.assignee_membership_id = people[0] if people else None
    await session.flush()


async def create_task(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    list_id: uuid.UUID | None,
    title: str,
    description: str = "",
    assignee_membership_id: uuid.UUID | None = None,
    assignee_membership_ids: Sequence[uuid.UUID] | None = None,
    priority: str = "normal",
    due_at: datetime | None = None,
    starts_at: datetime | None = None,
    recurrence_rule: str | None = None,
    requires_review: bool | None = None,
    parent_task_id: uuid.UUID | None = None,
    remind_minutes_before: int | None = None,
) -> Task:
    if priority not in PRIORITIES:
        raise InvalidTaskRequestError("Unknown priority.")
    people = _people(assignee_membership_id, assignee_membership_ids)
    parent_assignment = await _validate_people(session, ctx, people)
    if list_id is None:
        if not (parent_assignment and len(people) == 1):
            raise InvalidTaskRequestError("Choose a list.")
        # A guardian assigning to a child without a list: use the child's own list.
        list_id = (await child_list(session, ctx, people[0])).id
    await _writable_list(session, ctx, list_id)
    if recurrence_rule:
        recurrence_rule = validate_rule(recurrence_rule)
        if due_at is None:
            raise InvalidTaskRequestError("A repeating task needs a due date.")
    if parent_task_id is not None:
        await _visible_task(session, ctx, parent_task_id)

    task = Task(
        tenant_id=ctx.tenant_id,
        task_list_id=list_id,
        title=title.strip(),
        description=description,
        created_by_membership_id=ctx.membership_id,
        assignee_membership_id=people[0] if people else None,
        priority=priority,
        due_at=due_at,
        starts_at=starts_at,
        recurrence_rule=recurrence_rule,
        requires_review=parent_assignment if requires_review is None else requires_review,
        parent_task_id=parent_task_id,
        source="parent_assignment" if parent_assignment else "user",
    )
    session.add(task)
    await session.flush()
    await _set_people(session, ctx, task, people)
    await _event(session, ctx, task, "created", to_status=task.status)
    if any(p != ctx.membership_id for p in people):
        await _event(session, ctx, task, "assigned")
    if remind_minutes_before is not None and due_at is not None:
        for person in people or [ctx.membership_id]:
            reminder = Reminder(
                tenant_id=ctx.tenant_id,
                task_id=task.id,
                membership_id=person,
                created_by_membership_id=ctx.membership_id,
                kind="task",
                remind_at=due_at - timedelta(minutes=remind_minutes_before),
            )
            session.add(reminder)
            await session.flush()
            await reminders_service.schedule(session, ctx, reminder)
    await record(
        session,
        ctx,
        "task.created",
        resource_type="task",
        resource_id=task.id,
        metadata={"source": task.source, "assigned": bool(people), "people": len(people)},
    )
    return task


async def _visible_task(session: AsyncSession, ctx: TenantContext, task_id: uuid.UUID) -> Task:
    task = (
        await session.execute(select(Task).where(Task.id == task_id, task_read_clause(ctx)))
    ).scalar_one_or_none()
    if task is None:
        raise NotFoundError
    return task


async def _can_write_list(session: AsyncSession, ctx: TenantContext, list_id: uuid.UUID) -> bool:
    return (
        await session.execute(
            select(TaskList.id).where(TaskList.id == list_id, task_list_write_clause(ctx))
        )
    ).scalar_one_or_none() is not None


def _is_reviewer(ctx: TenantContext, task: Task, people: Sequence[uuid.UUID]) -> bool:
    if ctx.membership_id in people:
        return False
    return task.created_by_membership_id == ctx.membership_id or any(
        p in ctx.guardian_of for p in people
    )


async def _abilities(
    session: AsyncSession, ctx: TenantContext, task: Task, people: Sequence[uuid.UUID]
) -> tuple[bool, bool, bool]:
    list_writer = await _can_write_list(session, ctx, task.task_list_id)
    can_edit = list_writer or task.created_by_membership_id == ctx.membership_id
    if _assigned_by_someone_else(ctx, task, people):
        # A task a parent (or manager) assigned can be progressed, not rewritten.
        can_edit = False
    can_status = can_edit or ctx.membership_id in people
    return can_edit, can_status, _is_reviewer(ctx, task, people)


def _assigned_by_someone_else(ctx: TenantContext, task: Task, people: Sequence[uuid.UUID]) -> bool:
    return ctx.membership_id in people and task.created_by_membership_id != ctx.membership_id


async def update_task(
    session: AsyncSession, ctx: TenantContext, task_id: uuid.UUID, changes: dict[str, object]
) -> Task:
    task = await _visible_task(session, ctx, task_id)
    can_edit, _can_status, _ = await _abilities(session, ctx, task, await _ids_of(session, task))
    if not can_edit:
        raise PermissionDeniedError
    if "assignee_membership_ids" in changes or "assignee_membership_id" in changes:
        several = changes.get("assignee_membership_ids")
        single = changes.get("assignee_membership_id")
        assert single is None or isinstance(single, uuid.UUID)  # noqa: S101
        listed = cast(list[object], several) if isinstance(several, list) else []
        people = _people(single, [p for p in listed if isinstance(p, uuid.UUID)])
        await _validate_people(session, ctx, people)
        await _set_people(session, ctx, task, people)
        await _event(session, ctx, task, "assigned")
    if "recurrence_rule" in changes:
        rule = changes["recurrence_rule"]
        task.recurrence_rule = validate_rule(str(rule)) if rule else None
    if "priority" in changes and changes["priority"] not in PRIORITIES:
        raise InvalidTaskRequestError("Unknown priority.")
    for field_name in (
        "title",
        "description",
        "priority",
        "due_at",
        "starts_at",
        "requires_review",
    ):
        if field_name in changes:
            setattr(task, field_name, changes[field_name])
    await _event(session, ctx, task, "edited")
    await record(
        session,
        ctx,
        "task.updated",
        resource_type="task",
        resource_id=task.id,
        metadata={"fields": sorted(changes)},
    )
    return task


async def _spawn_next_occurrence(session: AsyncSession, ctx: TenantContext, task: Task) -> None:
    if not task.recurrence_rule or task.due_at is None:
        return
    already = (
        await session.execute(select(Task.id).where(Task.previous_occurrence_id == task.id))
    ).first()
    if already is not None:
        return
    timezone_name = (
        await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    next_due = next_occurrence(task.recurrence_rule, task.due_at, timezone_name)
    if next_due is None:
        return
    shift = next_due - task.due_at
    follow_up = Task(
        tenant_id=task.tenant_id,
        task_list_id=task.task_list_id,
        title=task.title,
        description=task.description,
        created_by_membership_id=task.created_by_membership_id,
        assignee_membership_id=task.assignee_membership_id,
        priority=task.priority,
        due_at=next_due,
        starts_at=task.starts_at + shift if task.starts_at else None,
        recurrence_rule=task.recurrence_rule,
        requires_review=task.requires_review,
        previous_occurrence_id=task.id,
        source="recurring_rule",
    )
    session.add(follow_up)
    await session.flush()
    await _set_people(session, ctx, follow_up, await _ids_of(session, task))
    await _event(session, ctx, follow_up, "created", to_status=follow_up.status)


async def change_status(
    session: AsyncSession,
    ctx: TenantContext,
    task_id: uuid.UUID,
    to_status: str,
    note: str | None = None,
) -> Task:
    task = await _visible_task(session, ctx, task_id)
    people = await _ids_of(session, task)
    _can_edit, can_status, is_reviewer = await _abilities(session, ctx, task, people)
    if not can_status:
        raise PermissionDeniedError
    if to_status not in TRANSITIONS.get(task.status, frozenset()):
        raise InvalidTransitionError
    if _assigned_by_someone_else(ctx, task, people) and to_status in ("cancelled", "archived"):
        raise PermissionDeniedError("Only the person who assigned this task can cancel it.")
    from_status = task.status
    if to_status == "completed" and task.requires_review and not is_reviewer:
        to_status = "needs_review"
    task.status = to_status
    if to_status in ("completed", "needs_review"):
        task.completed_at = _now()
    elif from_status == "completed":
        task.completed_at = None
    await _event(
        session,
        ctx,
        task,
        "status_changed",
        from_status=from_status,
        to_status=to_status,
        note=note,
    )
    if to_status == "completed":
        await _spawn_next_occurrence(session, ctx, task)
    await record(
        session,
        ctx,
        "task.status_changed",
        resource_type="task",
        resource_id=task.id,
        metadata={"from": from_status, "to": to_status},
    )
    return task


async def review(
    session: AsyncSession,
    ctx: TenantContext,
    task_id: uuid.UUID,
    *,
    approve: bool,
    note: str | None = None,
) -> Task:
    task = await _visible_task(session, ctx, task_id)
    if not _is_reviewer(ctx, task, await _ids_of(session, task)):
        raise PermissionDeniedError
    if task.status != "needs_review":
        raise InvalidTransitionError("This task isn't waiting for review.")
    task.reviewed_by_membership_id = ctx.membership_id
    task.reviewed_at = _now()
    if approve:
        task.status = "completed"
    else:
        task.status, task.completed_at = "in_progress", None
    await _event(
        session, ctx, task, "reviewed", from_status="needs_review", to_status=task.status, note=note
    )
    if approve:
        await _spawn_next_occurrence(session, ctx, task)
    await record(
        session,
        ctx,
        "task.reviewed",
        resource_type="task",
        resource_id=task.id,
        metadata={"approved": approve},
    )
    return task


async def add_note(
    session: AsyncSession, ctx: TenantContext, task_id: uuid.UUID, note: str
) -> None:
    task = await _visible_task(session, ctx, task_id)
    await _event(session, ctx, task, "note", note=note)


async def list_tasks(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    list_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    statuses: list[str] | None = None,
    include_closed: bool = False,
    task_id: uuid.UUID | None = None,
) -> list[TaskView]:
    query = (
        select(Task, TaskList.name, User.display_name)
        # Outer: a task's people see it even in a list they can't read (someone's own).
        .outerjoin(TaskList, TaskList.id == Task.task_list_id)
        .outerjoin(TenantMembership, TenantMembership.id == Task.assignee_membership_id)
        .outerjoin(User, User.id == TenantMembership.user_id)
        .where(task_read_clause(ctx), or_(TaskList.id.is_(None), TaskList.archived_at.is_(None)))
        .order_by(Task.due_at.asc().nulls_last(), Task.created_at)
    )
    if task_id is not None:
        query = query.where(Task.id == task_id)
        include_closed = True
    if list_id is not None:
        query = query.where(Task.task_list_id == list_id)
    if assignee_id is not None:
        query = query.where(
            or_(
                Task.assignee_membership_id == assignee_id,
                Task.id.in_(
                    select(TaskAssignee.task_id).where(TaskAssignee.membership_id == assignee_id)
                ),
            )
        )
    if statuses:
        query = query.where(Task.status.in_(statuses))
    elif not include_closed:
        query = query.where(Task.status.not_in(("completed", "cancelled", "archived")))
    rows = (await session.execute(query)).all()
    everyone = await task_people(session, [task.id for task, _, _ in rows])
    views: list[TaskView] = []
    for task, list_name, assignee_name in rows:
        people = everyone[task.id]
        can_edit, can_status, can_review = await _abilities(
            session, ctx, task, [m for m, _ in people]
        )
        views.append(
            TaskView(
                task,
                list_name or SHARED_WITH_YOU,
                assignee_name,
                can_edit,
                can_status,
                can_review,
                people,
            )
        )
    return views


async def task_history(
    session: AsyncSession, ctx: TenantContext, task_id: uuid.UUID
) -> list[tuple[TaskEvent, str]]:
    await _visible_task(session, ctx, task_id)
    rows = (
        await session.execute(
            select(TaskEvent, User.display_name)
            .outerjoin(TenantMembership, TenantMembership.id == TaskEvent.membership_id)
            .outerjoin(User, User.id == TenantMembership.user_id)
            .where(TaskEvent.task_id == task_id)
            .order_by(TaskEvent.created_at)
        )
    ).all()
    return [(event, name or "Former member") for event, name in rows]
