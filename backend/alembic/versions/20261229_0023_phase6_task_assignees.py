"""Phase 6: a task can be for several people (task_assignees). Tenant data with FORCE RLS.

A task is visible to each of its people, and to a guardian of any of them, as it already
was to its one assignee. Existing tasks keep their assignee as their only person.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-29 10:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | Sequence[str] | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "jarvis_app"
_TENANT = "tenant_id = app_current_tenant()"


def _guardian_of(table: str, column: str) -> str:
    return f"""EXISTS (
        SELECT 1 FROM guardian_relationships g
        WHERE g.tenant_id = {table}.tenant_id
          AND g.guardian_membership_id = app_current_membership()
          AND g.child_membership_id = {table}.{column})"""


_OLD_TASK_VISIBLE = f"""
    {_TENANT} AND (
        EXISTS (SELECT 1 FROM task_lists l
                WHERE l.tenant_id = tasks.tenant_id AND l.id = tasks.task_list_id)
        OR assignee_membership_id = app_current_membership()
        OR {_guardian_of("tasks", "assignee_membership_id")}
    )
"""

# task_assignees' own policy is tenant-wide (no reference back to tasks, which would
# recurse): it holds only who a task is for, never what it is.
_NEW_TASK_VISIBLE = f"""
    {_TENANT} AND (
        EXISTS (SELECT 1 FROM task_lists l
                WHERE l.tenant_id = tasks.tenant_id AND l.id = tasks.task_list_id)
        OR assignee_membership_id = app_current_membership()
        OR {_guardian_of("tasks", "assignee_membership_id")}
        OR EXISTS (SELECT 1 FROM task_assignees a
                   WHERE a.tenant_id = tasks.tenant_id AND a.task_id = tasks.id
                     AND (a.membership_id = app_current_membership()
                          OR {_guardian_of("a", "membership_id")}))
    )
"""


def _task_policies(visible: str) -> None:
    op.execute("DROP POLICY IF EXISTS tasks_select ON tasks")
    op.execute("DROP POLICY IF EXISTS tasks_update ON tasks")
    op.execute(f"CREATE POLICY tasks_select ON tasks FOR SELECT TO {APP_ROLE} USING ({visible})")
    op.execute(
        f"CREATE POLICY tasks_update ON tasks FOR UPDATE TO {APP_ROLE}"
        f" USING ({visible}) WITH CHECK ({_TENANT})"
    )


def upgrade() -> None:
    op.create_table(
        "task_assignees",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("task_id", sa.UUID(), nullable=False),
        sa.Column("membership_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name=op.f("fk_task_assignees_tenant_id_tasks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            name=op.f("fk_task_assignees_tenant_id_tenant_memberships"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("task_id", "membership_id", name=op.f("pk_task_assignees")),
    )
    op.create_index(
        "ix_task_assignees_member", "task_assignees", ["tenant_id", "membership_id"], unique=False
    )
    # Existing tasks: their assignee is their one person. FORCE RLS hides rows from the
    # table owner too, so lift it on tasks while copying.
    op.execute("ALTER TABLE tasks NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "INSERT INTO task_assignees (tenant_id, task_id, membership_id, position)"
        " SELECT tenant_id, id, assignee_membership_id, 0 FROM tasks"
        " WHERE assignee_membership_id IS NOT NULL"
    )
    op.execute("ALTER TABLE tasks FORCE ROW LEVEL SECURITY")

    op.execute("ALTER TABLE task_assignees ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE task_assignees FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON task_assignees FOR ALL TO {APP_ROLE}"
        f" USING ({_TENANT}) WITH CHECK ({_TENANT})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON task_assignees TO {APP_ROLE}")
    _task_policies(_NEW_TASK_VISIBLE)


def downgrade() -> None:
    _task_policies(_OLD_TASK_VISIBLE)
    op.drop_index("ix_task_assignees_member", table_name="task_assignees")
    op.drop_table("task_assignees")
