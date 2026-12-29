"""Phase 6: a screen in the house is its own member of the family.

Approving a screen's code adds a hidden member ("Kitchen"): its own user (no password),
a parent's role and guardian links to the children, so its chats, memories and sign-in
are its own. `tenant_memberships.is_screen` keeps it out of the family's people (the
week, task assignment, the board); `screens.membership_id` links the two.

Screens added before this were signed in as the grown-up who added them: those sessions
end and the screens are removed (they show a new code).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-29 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | Sequence[str] | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenant_memberships",
        sa.Column("is_screen", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("screens", sa.Column("membership_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_screens_tenant_id_membership_id_tenant_memberships"),
        "screens",
        "tenant_memberships",
        ["tenant_id", "membership_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )
    # Old screens (signed in as a grown-up): end those sessions and remove the screens.
    # FORCE RLS hides screens from the owner, so lift it while tidying.
    op.execute("ALTER TABLE screens NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE auth_sessions SET revoked_at = now()"
        " WHERE revoked_at IS NULL AND id IN"
        " (SELECT session_id FROM screens WHERE session_id IS NOT NULL)"
    )
    op.execute("DELETE FROM screens")
    op.execute("ALTER TABLE screens FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_screens_tenant_id_membership_id_tenant_memberships"), "screens", type_="foreignkey"
    )
    op.drop_column("screens", "membership_id")
    op.drop_column("tenant_memberships", "is_screen")
