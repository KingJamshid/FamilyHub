"""Each family's own Jarvis WhatsApp number (ADR 0008, per family).

A family's owner or an admin sets it up on the Connections page; Jarvis runs a linked-
device bridge for it. The bridge's shared secret is sealed to the tenant. One number per
family; each bridge listens on its own local port.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, updated_at_column, uuid_pk


class WhatsAppBridge(Base):
    __tablename__ = "whatsapp_bridges"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        UniqueConstraint("port"),
        # Two families on one number would receive each other's messages.
        UniqueConstraint("number"),
        ForeignKeyConstraint(
            ["tenant_id", "set_by_membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[str] = mapped_column(String(20), nullable=False)  # E.164, e.g. +447700900000
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    set_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
