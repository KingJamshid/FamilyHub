"""Vaults (personal / tenant-wide / shared information containers) and stored objects."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, uuid_pk

VISIBILITIES = ("private", "guardians", "shared_with_users", "family_shared", "tenant_admin")
CLASSIFICATIONS = ("public", "tenant", "personal", "sensitive", "secret")


class Vault(Base):
    __tablename__ = "vaults"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
        ),
        # "folder": the family's file share, mirrored and read-only in Jarvis (app/files).
        CheckConstraint(
            "vault_type IN ('personal', 'tenant', 'shared', 'folder')", name="type_valid"
        ),
        CheckConstraint(
            "visibility IN ('private', 'guardians', 'shared_with_users', 'family_shared',"
            " 'tenant_admin')",
            name="visibility_valid",
        ),
        CheckConstraint(
            "(vault_type = 'personal') = (owner_membership_id IS NOT NULL)",
            name="personal_has_owner",
        ),
        # Exactly one personal vault per member and one tenant-wide vault per tenant.
        Index(
            "uq_vaults_personal_owner",
            "tenant_id",
            "owner_membership_id",
            unique=True,
            postgresql_where=text("vault_type = 'personal'"),
        ),
        Index(
            "uq_vaults_tenant_default",
            "tenant_id",
            unique=True,
            postgresql_where=text("vault_type = 'tenant'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    vault_type: Mapped[str] = mapped_column(String(20), nullable=False)
    owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    visibility: Mapped[str] = mapped_column(String(30), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_column()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VaultMember(Base):
    __tablename__ = "vault_members"
    __table_args__ = (
        PrimaryKeyConstraint("vault_id", "membership_id"),
        ForeignKeyConstraint(
            ["tenant_id", "vault_id"], ["vaults.tenant_id", "vaults.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("access_level IN ('read', 'write', 'admin')", name="access_valid"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    vault_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    access_level: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class StoredObject(Base):
    """Metadata for an uploaded file. Bytes live in object storage under a tenant prefix."""

    __tablename__ = "stored_objects"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "vault_id"], ["vaults.tenant_id", "vaults.id"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "classification IN ('public', 'tenant', 'personal', 'sensitive', 'secret')",
            name="classification_valid",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    vault_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    storage_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    classification: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="personal"
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_column()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
