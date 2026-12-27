"""Conversations, memory, facts, document chunks and usage (BUILD_SPEC §8, §13-15, §68.9).

PostgreSQL is the system of record; channels (web, WhatsApp, voice) are transport only.
Memories, facts and chunks carry tenant ownership and visibility so retrieval can filter
them in SQL before anything reaches a model.
"""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, updated_at_column, uuid_pk

EMBEDDING_DIMENSIONS = 768
MEMORY_TYPES = (
    "fact",
    "preference",
    "routine",
    "relationship",
    "event",
    "goal",
    "decision",
    "instruction",
    "context",
)
VISIBILITY_CHECK = "visibility IN ('private', 'guardians', 'family_shared')"
CLASSIFICATION_CHECK = "classification IN ('public', 'tenant', 'personal', 'sensitive', 'secret')"


def _membership_fk(column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        ["tenant_memberships.tenant_id", "tenant_memberships.id"],
        ondelete="CASCADE",
    )


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("owner_membership_id"),
        CheckConstraint(
            "channel IN ('web', 'whatsapp', 'whatsapp_group', 'voice', 'telegram')",
            name="channel_valid",
        ),
        Index("ix_conversations_owner", "tenant_id", "owner_membership_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    # Conversations are private to their owner (§68.9): never family-shared by default.
    owner_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="New chat")
    channel: Mapped[str] = mapped_column(String(20), nullable=False, server_default="web")
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("role IN ('user', 'assistant')", name="role_valid"),
        CheckConstraint(
            "status IN ('complete', 'streaming', 'cancelled', 'error')", name="status_valid"
        ),
        Index("ix_conversation_messages_conversation", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="complete")
    model: Mapped[str | None] = mapped_column(String(120))
    # What the router chose and why (shown in the UI, §19).
    routing_reason: Mapped[str | None] = mapped_column(String(200))
    # Which memories/facts/documents were provided as context (citations).
    sources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    created_at: Mapped[datetime] = created_at_column()


class Memory(Base):
    __tablename__ = "memories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("owner_membership_id"),
        _membership_fk("created_by_membership_id"),
        CheckConstraint(VISIBILITY_CHECK, name="visibility_valid"),
        CheckConstraint(CLASSIFICATION_CHECK, name="classification_valid"),
        CheckConstraint(
            "memory_type IN ('fact', 'preference', 'routine', 'relationship', 'event', 'goal',"
            " 'decision', 'instruction', 'context')",
            name="type_valid",
        ),
        CheckConstraint("source IN ('explicit', 'inferred', 'system')", name="source_valid"),
        CheckConstraint(
            "status IN ('active', 'pending_confirmation', 'archived')", name="status_valid"
        ),
        CheckConstraint("importance BETWEEN 1 AND 5", name="importance_range"),
        CheckConstraint(
            "(visibility = 'family_shared') = (owner_membership_id IS NULL)",
            name="personal_has_owner",
        ),
        Index(
            "ix_memories_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_memories_tenant_owner", "tenant_id", "owner_membership_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    # NULL for family-shared memories.
    owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    visibility: Mapped[str] = mapped_column(String(20), nullable=False)
    memory_type: Mapped[str] = mapped_column(String(20), nullable=False, server_default="context")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    importance: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default="1.0")
    source: Mapped[str] = mapped_column(String(10), nullable=False, server_default="explicit")
    status: Mapped[str] = mapped_column(String(25), nullable=False, server_default="active")
    classification: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="personal"
    )
    is_authoritative: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    source_conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str | None] = mapped_column(String(120))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class Fact(Base):
    """Structured, exactly-retrievable knowledge ("Nissan Leaf · insurance renewal · 14 March").

    Facts that can be represented as fields are stored as fields, not embeddings (§8).
    """

    __tablename__ = "facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        _membership_fk("owner_membership_id"),
        _membership_fk("created_by_membership_id"),
        CheckConstraint(VISIBILITY_CHECK, name="visibility_valid"),
        CheckConstraint(CLASSIFICATION_CHECK, name="classification_valid"),
        CheckConstraint(
            "(visibility = 'family_shared') = (owner_membership_id IS NULL)",
            name="personal_has_owner",
        ),
        Index("ix_facts_tenant_subject", "tenant_id", "subject"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    owner_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    visibility: Mapped[str] = mapped_column(String(20), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    attribute: Mapped[str] = mapped_column(String(200), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    value_date: Mapped[datetime | None] = mapped_column(Date)
    classification: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="personal"
    )
    created_by_membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class DocumentChunk(Base):
    """A searchable slice of a vault document. Deleted with its document (§68.12)."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "stored_object_id"],
            ["stored_objects.tenant_id", "stored_objects.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("stored_object_id", "chunk_index"),
        Index(
            "ix_document_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_document_chunks_search", "search", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    stored_object_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Full-text index of the content (English stemming), maintained by PostgreSQL. Lets
    # documents be found by keyword, including when no embedding model is configured.
    search: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True), nullable=False
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = created_at_column()


class UsageRecord(Base):
    """Per-tenant usage attribution (§68.13). Billing is not implemented."""

    __tablename__ = "usage_records"
    __table_args__ = (
        _membership_fk("membership_id"),
        CheckConstraint("kind IN ('llm', 'embedding')", name="kind_valid"),
        Index("ix_usage_records_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    membership_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    is_local: Mapped[bool] = mapped_column(Boolean, nullable=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cost_estimate: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    created_at: Mapped[datetime] = created_at_column()
