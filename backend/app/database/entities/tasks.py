"""Task lists, tasks, task history, reminders and approvals (BUILD_SPEC §68.4-68.6)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, updated_at_column, uuid_pk

TASK_STATUSES = (
    "inbox",
    "not_started",
    "in_progress",
    "waiting",
    "needs_review",
    "completed",
    "cancelled",
    "archived",
)
PRIORITIES = ("low", "normal", "high", "urgent")
LIST_CATEGORIES = ("personal", "family", "shared", "team", "project")
TASK_SOURCES = ("user", "parent_assignment", "agent", "integration", "recurring_rule")


def _membership_fk(column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        ["tenant_memberships.tenant_id", "tenant_memberships.id"],
        ondelete="CASCADE",
    )


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class TaskList(Base):
    __tablename__ = "task_lists"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("owner_membership_id"),
        _membership_fk("created_by_membership_id"),
        CheckConstraint(f"category IN ({_in(LIST_CATEGORIES)})", name="category_valid"),
        CheckConstraint(
            "visibility IN ('private', 'guardians', 'shared_with_users', 'family_shared',"
            " 'tenant_admin')",
            name="visibility_valid",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(20), nullable=False)
    # Personal lists have an owner; tenant-wide lists don't.
    owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    visibility: Mapped[str] = mapped_column(String(30), nullable=False)
    color: Mapped[str | None] = mapped_column(String(20))
    icon: Mapped[str | None] = mapped_column(String(40))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class TaskListMember(Base):
    __tablename__ = "task_list_members"
    __table_args__ = (
        PrimaryKeyConstraint("task_list_id", "membership_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_list_id"],
            ["task_lists.tenant_id", "task_lists.id"],
            ondelete="CASCADE",
        ),
        _membership_fk("membership_id"),
        CheckConstraint("access_level IN ('read', 'write', 'admin')", name="access_valid"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    task_list_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    access_level: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_list_id"],
            ["task_lists.tenant_id", "task_lists.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_task_id"], ["tasks.tenant_id", "tasks.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "previous_occurrence_id"],
            ["tasks.tenant_id", "tasks.id"],
            ondelete="SET NULL",
        ),
        _membership_fk("created_by_membership_id"),
        _membership_fk("assignee_membership_id"),
        _membership_fk("reviewed_by_membership_id"),
        CheckConstraint(f"status IN ({_in(TASK_STATUSES)})", name="status_valid"),
        CheckConstraint(f"priority IN ({_in(PRIORITIES)})", name="priority_valid"),
        CheckConstraint(f"source IN ({_in(TASK_SOURCES)})", name="source_valid"),
        Index("ix_tasks_tenant_assignee_status", "tenant_id", "assignee_membership_id", "status"),
        Index("ix_tasks_list", "task_list_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    task_list_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assignee_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="not_started")
    priority: Mapped[str] = mapped_column(String(10), nullable=False, server_default="normal")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recurrence_rule: Mapped[str | None] = mapped_column(String(200))
    requires_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    reviewed_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    previous_occurrence_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source: Mapped[str] = mapped_column(String(20), nullable=False, server_default="user")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class TaskAssignee(Base):
    """Everyone a task is for. One shared task: it shows in each person's list and any of
    them can mark it done. The first is also `Task.assignee_membership_id` (the main
    person: reminders, a child's review)."""

    __tablename__ = "task_assignees"
    __table_args__ = (
        PrimaryKeyConstraint("task_id", "membership_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], ondelete="CASCADE"
        ),
        _membership_fk("membership_id"),
        Index("ix_task_assignees_member", "tenant_id", "membership_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = created_at_column()


class TaskEvent(Base):
    """Append-only task history: status changes, assignments, reviews and notes."""

    __tablename__ = "task_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], ondelete="CASCADE"
        ),
        _membership_fk("membership_id"),
        CheckConstraint(
            "event_type IN ('created', 'edited', 'status_changed', 'assigned', 'note', 'reviewed')",
            name="event_type_valid",
        ),
        Index("ix_task_events_task", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


REMINDER_KINDS = ("reminder", "task", "briefing")
REMINDER_STATUSES = ("scheduled", "sent", "missed", "cancelled")


class Reminder(Base):
    """A scheduled message: a free-standing reminder, a task's due-date reminder, or the
    morning briefing. Delivered by a job running as its creator (app/reminders)."""

    __tablename__ = "reminders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], ondelete="CASCADE"
        ),
        _membership_fk("membership_id"),
        _membership_fk("created_by_membership_id"),
        Index("ix_reminders_due", "remind_at"),
        CheckConstraint(f"kind IN ({_in(REMINDER_KINDS)})", name="kind_valid"),
        CheckConstraint(f"status IN ({_in(REMINDER_STATUSES)})", name="status_valid"),
        CheckConstraint("task_id IS NOT NULL OR text IS NOT NULL", name="has_subject"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Who receives it, and who set it (a parent can remind a child).
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="task")
    text: Mapped[str | None] = mapped_column(Text)
    # RFC 5545 rule (day or longer), e.g. FREQ=WEEKLY;BYDAY=MO; NULL for one-off.
    recurrence_rule: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="scheduled")
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_delivery_status: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = created_at_column()


class Approval(Base):
    """A guardian's decision on one exact action requested by a child (BUILD_SPEC §68.4)."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("requested_by_membership_id"),
        _membership_fk("decided_by_membership_id"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'consumed')", name="status_valid"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    requested_by_membership_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    action_type: Mapped[str] = mapped_column(String(80), nullable=False)
    action_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # SHA-256 of the canonical payload: any change to the action invalidates approval.
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    decided_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
