"""Phase 6: screens in the house (a tablet on the kitchen wall).

screens: tenant data with FORCE RLS. A screen's key carries its family's id, so it is
looked up under that family's own RLS context (as access tokens carry their owner): no
RLS bypass is needed.

screen_pairings: a screen asking to be added, read before anyone is signed in, so not
tenant-scoped: it holds only keyed hashes of the code it shows and the secret it keeps,
and, once a parent approves it, which family and screen it became.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-29 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "jarvis_app"
_TENANT = "tenant_id = app_current_tenant()"


def upgrade() -> None:
    op.create_table(
        "screens",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("created_by_membership_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "created_by_membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            name=op.f("fk_screens_tenant_id_created_by_membership_id_tenant_memberships"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_screens_tenant_id_tenants"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_screens")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_screens_tenant_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_screens_token_hash")),
    )
    op.execute("ALTER TABLE screens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE screens FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON screens FOR ALL TO {APP_ROLE}"
        f" USING ({_TENANT}) WITH CHECK ({_TENANT})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON screens TO {APP_ROLE}")

    op.create_table(
        "screen_pairings",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("secret_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=True),
        sa.Column("screen_id", sa.UUID(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_screen_pairings_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_screen_pairings")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_screen_pairings_code_hash")),
        sa.UniqueConstraint("secret_hash", name=op.f("uq_screen_pairings_secret_hash")),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON screen_pairings TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("screen_pairings")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON screens")
    op.drop_table("screens")
