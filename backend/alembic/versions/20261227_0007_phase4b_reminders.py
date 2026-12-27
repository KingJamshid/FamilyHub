"""Phase 4b: reminders become free-standing (not only task due dates), repeat, and are
delivered by jobs.

* New columns: who set it, kind (reminder/task/briefing), text, repeat rule, status.
* Row security: a reminder is visible to the member it's for and the member who set it
  (plus, for task reminders, anyone who can see the task, as before).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0007'
down_revision: str | Sequence[str] | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "jarvis_app"
_TENANT = "tenant_id = app_current_tenant()"
_FOLLOWS_TASK = (
    "task_id IS NOT NULL AND EXISTS (SELECT 1 FROM tasks t"
    " WHERE t.tenant_id = reminders.tenant_id AND t.id = reminders.task_id)"
)
_VISIBLE = (
    f"{_TENANT} AND (membership_id = app_current_membership()"
    f" OR created_by_membership_id = app_current_membership() OR ({_FOLLOWS_TASK}))"
)
_OLD_VISIBLE = (
    f"{_TENANT} AND EXISTS (SELECT 1 FROM tasks t"
    " WHERE t.tenant_id = reminders.tenant_id AND t.id = reminders.task_id)"
)


def upgrade() -> None:
    op.add_column('reminders', sa.Column('created_by_membership_id', sa.UUID(), nullable=True))
    op.add_column('reminders', sa.Column('kind', sa.String(length=20), server_default='task', nullable=False))
    op.add_column('reminders', sa.Column('text', sa.Text(), nullable=True))
    op.add_column('reminders', sa.Column('recurrence_rule', sa.String(length=200), nullable=True))
    op.add_column('reminders', sa.Column('status', sa.String(length=12), server_default='scheduled', nullable=False))
    op.add_column('reminders', sa.Column('last_delivery_status', sa.String(length=20), nullable=True))
    # Existing (task) reminders were set by the member they're for. FORCE RLS binds the
    # owner too, so lift it for this one statement inside the migration's transaction.
    op.execute("ALTER TABLE reminders NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE reminders SET created_by_membership_id = membership_id")
    op.execute(
        "UPDATE reminders SET status = 'sent' WHERE sent_at IS NOT NULL"
    )
    op.execute("ALTER TABLE reminders FORCE ROW LEVEL SECURITY")
    op.alter_column('reminders', 'created_by_membership_id', nullable=False)
    op.alter_column('reminders', 'task_id', existing_type=sa.UUID(), nullable=True)
    op.create_foreign_key(op.f('fk_reminders_tenant_id_created_by_membership_id_tenant_memberships'), 'reminders', 'tenant_memberships', ['tenant_id', 'created_by_membership_id'], ['tenant_id', 'id'], ondelete='CASCADE')
    op.create_check_constraint(op.f('ck_reminders_kind_valid'), 'reminders', "kind IN ('reminder', 'task', 'briefing')")
    op.create_check_constraint(op.f('ck_reminders_status_valid'), 'reminders', "status IN ('scheduled', 'sent', 'missed', 'cancelled')")
    op.create_check_constraint(op.f('ck_reminders_has_subject'), 'reminders', "task_id IS NOT NULL OR text IS NOT NULL")

    op.execute("DROP POLICY reminders_all ON reminders")
    op.execute(f"CREATE POLICY reminders_select ON reminders FOR SELECT TO {APP_ROLE} USING ({_VISIBLE})")
    op.execute(f"CREATE POLICY reminders_insert ON reminders FOR INSERT TO {APP_ROLE} WITH CHECK ({_TENANT})")
    op.execute(f"CREATE POLICY reminders_update ON reminders FOR UPDATE TO {APP_ROLE} USING ({_VISIBLE}) WITH CHECK ({_TENANT})")
    op.execute(f"CREATE POLICY reminders_delete ON reminders FOR DELETE TO {APP_ROLE} USING ({_VISIBLE})")


def downgrade() -> None:
    for name in ("reminders_select", "reminders_insert", "reminders_update", "reminders_delete"):
        op.execute(f"DROP POLICY IF EXISTS {name} ON reminders")
    op.execute(f"CREATE POLICY reminders_all ON reminders FOR ALL TO {APP_ROLE} USING ({_OLD_VISIBLE}) WITH CHECK ({_TENANT})")
    op.drop_constraint(op.f('ck_reminders_has_subject'), 'reminders', type_='check')
    op.drop_constraint(op.f('ck_reminders_status_valid'), 'reminders', type_='check')
    op.drop_constraint(op.f('ck_reminders_kind_valid'), 'reminders', type_='check')
    op.drop_constraint(op.f('fk_reminders_tenant_id_created_by_membership_id_tenant_memberships'), 'reminders', type_='foreignkey')
    op.execute("ALTER TABLE reminders NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM reminders WHERE task_id IS NULL")
    op.execute("ALTER TABLE reminders FORCE ROW LEVEL SECURITY")
    op.alter_column('reminders', 'task_id', existing_type=sa.UUID(), nullable=False)
    op.drop_column('reminders', 'last_delivery_status')
    op.drop_column('reminders', 'status')
    op.drop_column('reminders', 'recurrence_rule')
    op.drop_column('reminders', 'text')
    op.drop_column('reminders', 'kind')
    op.drop_column('reminders', 'created_by_membership_id')
