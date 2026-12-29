import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalOut,
    CreateTaskListRequest,
    CreateTaskRequest,
    MyMembershipOut,
    TaskEventOut,
    TaskListOut,
    TaskNoteRequest,
    TaskOut,
    TaskPersonOut,
    TaskReviewRequest,
    TaskStatusRequest,
    UpdateTaskRequest,
)
from app.approvals import service as approvals
from app.database.entities import InboxItem
from app.tasks import service as tasks
from app.tasks.service import ListView, TaskView

router = APIRouter(tags=["tasks"])


@router.get("/tenants/current/me", tags=["tenants"])
async def my_membership(ctx: CurrentTenant) -> MyMembershipOut:
    return MyMembershipOut(
        membership_id=ctx.membership_id,
        tenant_id=ctx.tenant_id,
        tenant_type=ctx.tenant_type,
        role_key=ctx.role_key,
        is_owner=ctx.is_owner,
        is_child=ctx.is_child,
        is_screen=ctx.is_screen,
        permissions=sorted(ctx.permissions),
        guardian_of=sorted(ctx.guardian_of),
    )


def _list_out(view: ListView) -> TaskListOut:
    lst = view.task_list
    return TaskListOut(
        id=lst.id,
        name=lst.name,
        category=lst.category,
        visibility=lst.visibility,
        owner_membership_id=lst.owner_membership_id,
        owner_name=view.owner_name,
        can_write=view.can_write,
        color=lst.color,
        icon=lst.icon,
    )


async def _origins(
    session: DbSession, views: list[TaskView]
) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    """For tasks accepted from the Inbox: task id -> (suggestion id, its source)."""
    if not views:
        return {}
    refs = {f"task:{v.task.id}": v.task.id for v in views}
    rows = await session.execute(
        select(InboxItem.result, InboxItem.id, InboxItem.source).where(
            InboxItem.result.in_(list(refs))
        )
    )
    return {refs[str(result)]: (item_id, source) for result, item_id, source in rows}


def _task_out(view: TaskView, origin: tuple[uuid.UUID, str] | None = None) -> TaskOut:
    t = view.task
    return TaskOut(
        id=t.id,
        task_list_id=t.task_list_id,
        list_name=view.list_name,
        title=t.title,
        description=t.description,
        status=t.status,
        priority=t.priority,
        created_by_membership_id=t.created_by_membership_id,
        assignee_membership_id=t.assignee_membership_id,
        assignee_name=view.assignee_name,
        assignees=[TaskPersonOut(membership_id=m, name=n) for m, n in view.people],
        due_at=t.due_at,
        starts_at=t.starts_at,
        completed_at=t.completed_at,
        recurrence_rule=t.recurrence_rule,
        requires_review=t.requires_review,
        reviewed_at=t.reviewed_at,
        source=t.source,
        parent_task_id=t.parent_task_id,
        inbox_item_id=origin[0] if origin else None,
        inbox_source=origin[1] if origin else None,
        can_edit=view.can_edit,
        can_change_status=view.can_change_status,
        can_review=view.can_review,
    )


async def _single(session: DbSession, ctx: CurrentTenant, task_id: uuid.UUID) -> TaskOut:
    views = await tasks.list_tasks(session, ctx, task_id=task_id)
    return _task_out(views[0], (await _origins(session, views)).get(task_id))


# --- Lists --------------------------------------------------------------------------


@router.get("/task-lists")
async def list_task_lists(session: DbSession, ctx: CurrentTenant) -> list[TaskListOut]:
    return [_list_out(v) for v in await tasks.list_lists(session, ctx)]


@router.post("/task-lists/defaults", status_code=status.HTTP_204_NO_CONTENT)
async def ensure_default_lists(session: DbSession, ctx: CurrentTenant) -> None:
    await tasks.ensure_default_lists(session, ctx)


@router.post("/task-lists", status_code=status.HTTP_201_CREATED)
async def create_task_list(
    body: CreateTaskListRequest, session: DbSession, ctx: CurrentTenant
) -> TaskListOut:
    created = await tasks.create_list(
        session,
        ctx,
        name=body.name,
        category=body.category,
        for_child_membership_id=body.for_child_membership_id,
        member_ids=body.member_ids,
        color=body.color,
        icon=body.icon,
    )
    view = next(v for v in await tasks.list_lists(session, ctx) if v.task_list.id == created.id)
    return _list_out(view)


@router.delete("/task-lists/{list_id}", status_code=status.HTTP_204_NO_CONTENT)
async def archive_task_list(list_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await tasks.archive_list(session, ctx, list_id)


# --- Tasks --------------------------------------------------------------------------


@router.get("/tasks")
async def list_tasks(
    session: DbSession,
    ctx: CurrentTenant,
    list_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    status_filter: Annotated[list[str] | None, Query(alias="status")] = None,
    include_closed: bool = False,
) -> list[TaskOut]:
    views = await tasks.list_tasks(
        session,
        ctx,
        list_id=list_id,
        assignee_id=assignee_id,
        statuses=status_filter,
        include_closed=include_closed,
    )
    origins = await _origins(session, views)
    return [_task_out(v, origins.get(v.task.id)) for v in views]


@router.post("/tasks", status_code=status.HTTP_201_CREATED)
async def create_task(body: CreateTaskRequest, session: DbSession, ctx: CurrentTenant) -> TaskOut:
    task = await tasks.create_task(session, ctx, **body.model_dump())
    return await _single(session, ctx, task.id)


@router.patch("/tasks/{task_id}")
async def update_task(
    task_id: uuid.UUID, body: UpdateTaskRequest, session: DbSession, ctx: CurrentTenant
) -> TaskOut:
    # exclude_unset distinguishes "clear this field" (null) from "leave it alone".
    await tasks.update_task(session, ctx, task_id, body.model_dump(exclude_unset=True))
    return await _single(session, ctx, task_id)


@router.post("/tasks/{task_id}/status")
async def change_task_status(
    task_id: uuid.UUID, body: TaskStatusRequest, session: DbSession, ctx: CurrentTenant
) -> TaskOut:
    await tasks.change_status(session, ctx, task_id, body.status, body.note)
    return await _single(session, ctx, task_id)


@router.post("/tasks/{task_id}/review")
async def review_task(
    task_id: uuid.UUID, body: TaskReviewRequest, session: DbSession, ctx: CurrentTenant
) -> TaskOut:
    await tasks.review(session, ctx, task_id, approve=body.approve, note=body.note)
    return await _single(session, ctx, task_id)


@router.post("/tasks/{task_id}/notes", status_code=status.HTTP_204_NO_CONTENT)
async def add_task_note(
    task_id: uuid.UUID, body: TaskNoteRequest, session: DbSession, ctx: CurrentTenant
) -> None:
    await tasks.add_note(session, ctx, task_id, body.note)


@router.get("/tasks/{task_id}/history")
async def task_history(
    task_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> list[TaskEventOut]:
    rows = await tasks.task_history(session, ctx, task_id)
    return [
        TaskEventOut(
            id=e.id,
            event_type=e.event_type,
            from_status=e.from_status,
            to_status=e.to_status,
            note=e.note,
            membership_id=e.membership_id,
            member_name=name,
            created_at=e.created_at,
        )
        for e, name in rows
    ]


# --- Approvals ----------------------------------------------------------------------


@router.get("/approvals", tags=["approvals"])
async def list_approvals(session: DbSession, ctx: CurrentTenant) -> list[ApprovalOut]:
    return [ApprovalOut.model_validate(a) for a in await approvals.list_approvals(session, ctx)]


@router.post("/approvals/{approval_id}/decision", tags=["approvals"])
async def decide_approval(
    approval_id: uuid.UUID, body: ApprovalDecisionRequest, session: DbSession, ctx: CurrentTenant
) -> ApprovalOut:
    approval = await approvals.decide(session, ctx, approval_id, approve=body.approve)
    return ApprovalOut.model_validate(approval)
