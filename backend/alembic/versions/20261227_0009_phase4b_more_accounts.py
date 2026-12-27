"""Phase 4b.5: more account kinds (CalDAV calendars, IMAP/SMTP email, Google Calendar).

Only the connection kind check changes; credentials stay encrypted in the same column.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy.sql.elements import conv

revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# conv(): the name is already final (skips the naming convention). Not op.f(), which
# only works inside a running migration and would break loading this file elsewhere.
_NAME = conv("ck_integration_connections_kind_valid")


def upgrade() -> None:
    op.drop_constraint(_NAME, "integration_connections", type_="check")
    op.create_check_constraint(
        _NAME, "integration_connections", "kind IN ('ical', 'microsoft', 'caldav', 'imap', 'google')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE integration_connections NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM integration_connections WHERE kind IN ('caldav', 'imap', 'google')")
    op.execute("ALTER TABLE integration_connections FORCE ROW LEVEL SECURITY")
    op.drop_constraint(_NAME, "integration_connections", type_="check")
    op.create_check_constraint(_NAME, "integration_connections", "kind IN ('ical', 'microsoft')")
