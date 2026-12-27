"""Phase 6: conversations in the family WhatsApp group (channel "whatsapp_group").

Kept apart from each person's private WhatsApp conversation with Jarvis, so a group
answer never draws on private history.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy.sql.elements import conv

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# conv(): the name is already final (skips the naming convention), as in 0009.
_NAME = conv("ck_conversations_channel_valid")


def upgrade() -> None:
    op.drop_constraint(_NAME, "conversations", type_="check")
    op.create_check_constraint(
        _NAME,
        "conversations",
        "channel IN ('web', 'whatsapp', 'whatsapp_group', 'voice', 'telegram')",
    )


def downgrade() -> None:
    # FORCE RLS binds the owner too: lift it for this data fix, inside the transaction.
    op.execute("ALTER TABLE conversations NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE conversations SET channel = 'whatsapp' WHERE channel = 'whatsapp_group'")
    op.execute("ALTER TABLE conversations FORCE ROW LEVEL SECURITY")
    op.drop_constraint(_NAME, "conversations", type_="check")
    op.create_check_constraint(
        _NAME, "conversations", "channel IN ('web', 'whatsapp', 'voice', 'telegram')"
    )
