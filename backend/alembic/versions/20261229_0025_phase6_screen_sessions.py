"""Phase 6: a screen in the house is signed in as the grown-up who added it.

It collects a normal session (so the whole app works on it) instead of a narrow screen
key: `screens.session_id` replaces `screens.token_hash`. Screens added before this sign
in again with a new code.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-29 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("uq_screens_token_hash", "screens", type_="unique")
    op.drop_column("screens", "token_hash")
    op.add_column("screens", sa.Column("session_id", sa.UUID(), nullable=True))


def downgrade() -> None:
    op.drop_column("screens", "session_id")
    op.add_column("screens", sa.Column("token_hash", sa.LargeBinary(), nullable=True))
    op.create_unique_constraint("uq_screens_token_hash", "screens", ["token_hash"])
