"""Reminders and the morning briefing (the web app's view of app/reminders)."""

import uuid
from datetime import datetime, time
from typing import Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import RequestModel
from app.reminders import service as reminders

router = APIRouter(tags=["reminders"])

Repeat = Literal["none", "daily", "weekdays", "weekly", "monthly"]


class ReminderOut(BaseModel):
    id: uuid.UUID
    kind: str
    text: str | None
    remind_at: datetime
    repeat: str
    for_name: str
    set_by_name: str
    mine: bool  # for the caller (not someone they're reminding)


class CreateReminder(RequestModel):
    text: str = Field(min_length=1, max_length=300)
    remind_at: datetime
    repeat: Repeat = "none"
    for_membership_id: uuid.UUID | None = None


class Briefing(RequestModel):
    enabled: bool
    at: time = time(7, 0)


def _repeat(rule: str | None) -> str:
    return next((k for k, v in reminders.REPEATS.items() if v == rule), "none")


def _out(view: reminders.ReminderView) -> ReminderOut:
    r = view.reminder
    return ReminderOut(
        id=r.id,
        kind=r.kind,
        text=r.text,
        remind_at=r.remind_at,
        repeat=_repeat(r.recurrence_rule),
        for_name=view.for_name,
        set_by_name=view.set_by_name,
        mine=view.for_name == "you",
    )


@router.get("/reminders")
async def list_reminders(session: DbSession, ctx: CurrentTenant) -> list[ReminderOut]:
    return [_out(v) for v in await reminders.list_reminders(session, ctx)]


@router.post("/reminders", status_code=status.HTTP_201_CREATED)
async def create_reminder(
    body: CreateReminder, session: DbSession, ctx: CurrentTenant
) -> ReminderOut:
    reminders.ensure_not_child_reminding_others(ctx, body.for_membership_id)
    reminder = await reminders.create_reminder(
        session,
        ctx,
        text=body.text,
        remind_at=body.remind_at,
        repeat=body.repeat,
        recipient_membership_id=body.for_membership_id,
    )
    [view] = [
        v for v in await reminders.list_reminders(session, ctx) if v.reminder.id == reminder.id
    ]
    return _out(view)


@router.delete("/reminders/{reminder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_reminder(reminder_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await reminders.cancel_reminder(session, ctx, reminder_id)


@router.get("/briefing")
async def get_briefing(session: DbSession, ctx: CurrentTenant) -> Briefing:
    current = await reminders.get_briefing(session, ctx)
    if current is None:
        return Briefing(enabled=False)
    tz = reminders.zone(await reminders.tenant_timezone(session, ctx))
    local = current.remind_at.astimezone(tz)
    return Briefing(enabled=True, at=time(local.hour, local.minute))


@router.put("/briefing")
async def set_briefing(body: Briefing, session: DbSession, ctx: CurrentTenant) -> Briefing:
    await reminders.set_briefing(session, ctx, enabled=body.enabled, at=body.at)
    return body
