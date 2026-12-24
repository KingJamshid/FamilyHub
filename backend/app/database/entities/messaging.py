"""Messaging channels, web push and proactive deliveries (BUILD_SPEC §70, ADR 0008).

* channel_identities / push_subscriptions belong to a *user* (like auth_sessions), not a
  tenant: one WhatsApp number or browser serves every tenant the user belongs to. The
  tenant comes from the identity's own server-side session, never from the message.
* deliveries is tenant data (FORCE RLS): who was sent what kind of message, on which
  channel, and at what cost (always 0 unless paid messages are explicitly allowed).
* inbound_receipts and channel_link_attempts are reviewed RLS exemptions holding only
  provider ids and hashed addresses, so webhooks can be de-duplicated and throttled
  before anyone is identified.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, uuid_pk

CHANNELS = ("whatsapp", "telegram")


class ChannelIdentity(Base):
    """A phone number (or chat id) linked to a user after a two-step verification."""

    __tablename__ = "channel_identities"
    __table_args__ = (
        CheckConstraint("channel IN ('whatsapp', 'telegram')", name="channel_valid"),
        CheckConstraint(
            "status IN ('pending', 'awaiting_approval', 'active', 'revoked')", name="status_valid"
        ),
        CheckConstraint(
            "status IN ('pending', 'revoked') OR address IS NOT NULL", name="linked_has_address"
        ),
        # One live link per address: a number can't be attached to two people.
        Index(
            "uq_channel_identities_live_address",
            "channel",
            "address",
            unique=True,
            postgresql_where=text("status IN ('awaiting_approval', 'active')"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    # E.164 for WhatsApp. NULL until the user messages the link code from their phone.
    address: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    # SHA-256 of the one-time link code; cleared once used.
    link_code_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The channel's own session: holds its active tenant, revocable like any device.
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("auth_sessions.id", ondelete="SET NULL")
    )
    # Start of the free reply window on platforms that have one (WhatsApp Cloud API).
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PushSubscription(Base):
    """A browser's Web Push endpoint for one user (one per device/browser)."""

    __tablename__ = "push_subscriptions"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(String(200), nullable=False)
    auth: Mapped[str] = mapped_column(String(100), nullable=False)
    device_label: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = created_at_column()
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class Delivery(Base):
    """One proactive message (reminder, briefing, test): the usage record of §68.13."""

    __tablename__ = "deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "recipient_membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("status IN ('sent', 'failed', 'no_free_channel')", name="status_valid"),
        Index("ix_deliveries_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    # Who caused it (e.g. created the reminder) and who it went to.
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    recipient_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    # Channels tried and why they were skipped, e.g. ["whatsapp: would be charged"].
    attempts: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    paid: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    cost_estimate: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, server_default="0"
    )
    created_at: Mapped[datetime] = created_at_column()


class InboundReceipt(Base):
    """Provider message ids already processed (webhooks are retried). Ids only."""

    __tablename__ = "inbound_receipts"
    __table_args__ = (PrimaryKeyConstraint("channel", "provider_message_id"),)

    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_message_id: Mapped[str] = mapped_column(String(200), nullable=False)
    received_at: Mapped[datetime] = created_at_column()


class ChannelLinkAttempt(Base):
    """Failed link-code attempts per hashed address, for throttling guessing."""

    __tablename__ = "channel_link_attempts"
    __table_args__ = (
        Index("ix_channel_link_attempts_lookup", "channel", "address_hash", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    address_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = created_at_column()
