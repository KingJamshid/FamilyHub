"""The family inbox (ADR 0010): actions found in emails and messages, for parents to review.

Only what was extracted is kept, plus the sender, subject, received time and a link to the
original. Message bodies are never stored.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, uuid_pk

KINDS = ("task", "event", "payment", "form", "reply", "info")
STATUSES = ("suggested", "accepted", "dismissed")


class InboxItem(Base):
    __tablename__ = "inbox_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint(f"kind IN {KINDS}", name="kind_valid"),
        CheckConstraint(f"status IN {STATUSES}", name="status_valid"),
        CheckConstraint("source IN ('email', 'whatsapp')", name="source_valid"),
        Index("ix_inbox_items_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    # Where it came from, for the person (never the body).
    sender: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    subject: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    link: Mapped[str | None] = mapped_column(String(1000))
    message_ref: Mapped[str] = mapped_column(String(400), nullable=False)
    # The mailbox it was read from, and its owner (whose connection reads the email again
    # when a parent views it). Other parents can't see that private connection themselves.
    mailbox_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    mailbox_owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # What to do.
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    details: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    due_on: Mapped[date | None] = mapped_column(Date)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    all_day: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    location: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    concerns: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # The review.
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="suggested")
    # Kept as a plain id (no foreign key) so removing a member never removes items.
    decided_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(String(300))  # e.g. "Task for Sam"
    created_at: Mapped[datetime] = created_at_column()


class InboxMessage(Base):
    """A message Jarvis has read for the inbox (ids only), so none is read twice."""

    __tablename__ = "inbox_messages"
    __table_args__ = (UniqueConstraint("tenant_id", "source", "message_ref"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    message_ref: Mapped[str] = mapped_column(String(400), nullable=False)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    items_found: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    processed_at: Mapped[datetime] = created_at_column()


class InboxSource(Base):
    """A mailbox scanned for the family inbox, visible to every parent in the family.

    The connection itself is private to the parent who connected it; this row is what the
    other parents see (which mailbox, who connected it, on or off, last scan) and what
    lets any parent start a scan, which runs as the connecting parent."""

    __tablename__ = "inbox_sources"
    __table_args__ = (UniqueConstraint("tenant_id", "connection_id"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = created_at_column()
