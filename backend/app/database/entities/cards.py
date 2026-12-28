"""Summary cards for the family's documents (app/files/cards.py).

Jarvis reads a key document once (an insurance policy, an MOT, a rental agreement) and
drafts a card: what it is, who it's with, the reference number, the important dates and
a short summary. A parent checks it; only confirmed dates drive reminders and the week.
Tenant data with FORCE RLS.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at_column, updated_at_column, uuid_pk

CARD_STATUSES = ("suggested", "confirmed", "dismissed")
DATE_LABELS = ("renews", "expires", "due", "ends")


class DocumentCard(Base):
    __tablename__ = "document_cards"
    __table_args__ = (
        UniqueConstraint("stored_object_id"),
        CheckConstraint("status IN ('suggested', 'confirmed', 'dismissed')", name="status_valid"),
        CheckConstraint(
            "end_label IN ('renews', 'expires', 'due', 'ends')", name="end_label_valid"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    stored_object_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="suggested")
    kind: Mapped[str] = mapped_column(String(40), nullable=False, server_default="other")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    reference: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    end_label: Mapped[str] = mapped_column(String(10), nullable=False, server_default="renews")
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Other key details: [{"label": "Excess", "value": "£250"}, ...]
    details: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    # The confirmed card before the document changed, to show what's different.
    previous: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    reminder_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    confirmed_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
