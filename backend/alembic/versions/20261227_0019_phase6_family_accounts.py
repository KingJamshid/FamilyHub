"""Phase 6: every account belongs to the family (app/integrations/family.py).

Personal connections become family connections (owner NULL), and children's system role
gains email.read: children can read the family's email and calendar.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.tenancy.catalogue import P, sync_catalogue

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("integration_connections", "roles", "role_permissions")


def upgrade() -> None:
    # FORCE RLS binds the owner too, so lift it for this data fix inside the migration's
    # transaction (as in 0008).
    sync_catalogue(op.get_bind())
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE integration_connections SET visibility = 'family_shared',"
        " owner_membership_id = NULL WHERE visibility = 'private'"
    )
    op.get_bind().execute(
        sa.text(
            "INSERT INTO role_permissions (tenant_id, role_id, permission_key)"
            " SELECT r.tenant_id, r.id, rtp.permission_key"
            " FROM roles r JOIN role_template_permissions rtp ON rtp.role_key = r.key"
            " WHERE r.is_system AND rtp.permission_key = :key"
            " ON CONFLICT DO NOTHING"
        ),
        {"key": P.EMAIL_READ},
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    # Which accounts were personal isn't recorded, so they stay family accounts.
    pass
