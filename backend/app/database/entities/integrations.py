"""Integration connections, tool executions and action confirmations (BUILD_SPEC §11-12, §68.10)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, updated_at_column, uuid_pk


def _membership_fk(column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        ["tenant_memberships.tenant_id", "tenant_memberships.id"],
        ondelete="CASCADE",
    )


class IntegrationConnection(Base):
    """A connected account or feed. Credentials live only in `secret_ciphertext`."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("owner_membership_id"),
        _membership_fk("created_by_membership_id"),
        CheckConstraint(
            "kind IN ('ical', 'microsoft', 'caldav', 'imap', 'google')", name="kind_valid"
        ),
        CheckConstraint("visibility IN ('private', 'family_shared')", name="visibility_valid"),
        CheckConstraint("status IN ('pending', 'active', 'error', 'revoked')", name="status_valid"),
        CheckConstraint(
            "(visibility = 'family_shared') = (owner_membership_id IS NULL)",
            name="personal_has_owner",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    # NULL for family-wide connections (e.g. the school calendar).
    owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    visibility: Mapped[str] = mapped_column(String(20), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Non-secret settings only (e.g. account email, scopes granted).
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="active")
    last_error: Mapped[str | None] = mapped_column(String(200))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class ToolExecution(Base):
    """Append-only record of every tool call the agent attempted (§10: authorised, audited)."""

    __tablename__ = "tool_executions"
    __table_args__ = (
        _membership_fk("membership_id"),
        CheckConstraint(
            "status IN ('success', 'error', 'denied', 'invalid', 'confirmation_required',"
            " 'approval_required')",
            name="status_valid",
        ),
        Index("ix_tool_executions_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    tool_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Hash only: arguments can contain personal content and are not stored here.
    arguments_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(25), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(60))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = created_at_column()


class ToolConfirmation(Base):
    """A pending high-risk action awaiting the member's own explicit confirmation (§12).

    Bound to member, tenant, tool, exact arguments (hash), conversation and expiry. Only an
    authenticated request from the same member can confirm it; the model never can.
    """

    __tablename__ = "tool_confirmations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("membership_id"),
        CheckConstraint(
            "status IN ('pending', 'executed', 'cancelled', 'failed')", name="status_valid"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    arguments_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    result_summary: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
