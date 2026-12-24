"""Phase 2: invitations, child accounts and device pairing.

* `invitations` (tenant-owned, FORCE RLS).
* `access_codes`: keyed hashes of single-use codes (invitation tokens, device pairing
  codes) with identifiers only. A reviewed RLS exemption, because codes are presented
  before any tenant context exists.
* PIN credentials and device names on sessions; `auth_lookup_login` also returns the PIN
  hash so children can sign in with username + PIN.
* Phase 2 permissions (children.manage, tasks.*), backfilled into existing tenants'
  system roles.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.tenancy.catalogue import PHASE2_PERMISSIONS, sync_catalogue

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "jarvis_app"

_LOOKUP_LOGIN_V2 = """
CREATE FUNCTION auth_lookup_login(p_identifier text)
RETURNS TABLE (user_id uuid, status text, password_hash text, pin_hash text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public, pg_temp
AS $fn$
    SELECT u.id, u.status, pw.secret_hash, pin.secret_hash
    FROM users u
    LEFT JOIN user_credentials pw
           ON pw.user_id = u.id AND pw.credential_type = 'password'
    LEFT JOIN user_credentials pin
           ON pin.user_id = u.id AND pin.credential_type = 'pin'
    WHERE u.email = p_identifier::citext OR u.username = p_identifier::citext
    LIMIT 1
$fn$
"""

_LOOKUP_LOGIN_V1 = """
CREATE FUNCTION auth_lookup_login(p_identifier text)
RETURNS TABLE (user_id uuid, status text, secret_hash text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public, pg_temp
AS $fn$
    SELECT u.id, u.status, c.secret_hash
    FROM users u
    LEFT JOIN user_credentials c
           ON c.user_id = u.id AND c.credential_type = 'password'
    WHERE u.email = p_identifier::citext OR u.username = p_identifier::citext
    LIMIT 1
$fn$
"""


def _replace_lookup_login(definition: str) -> None:
    op.execute("DROP FUNCTION auth_lookup_login(text)")
    op.execute(definition)
    op.execute("REVOKE ALL ON FUNCTION auth_lookup_login(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION auth_lookup_login(text) TO {APP_ROLE}")


def upgrade() -> None:
    op.create_table(
        "access_codes",
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("subject_id", sa.UUID(), nullable=False),
        sa.Column("subject_user_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('invitation', 'device_pairing')", name=op.f("ck_access_codes_kind_valid")
        ),
        sa.PrimaryKeyConstraint("code_hash", name=op.f("pk_access_codes")),
    )
    op.create_table(
        "invitations",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("invited_by_membership_id", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_membership_id", sa.UUID(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "invited_by_membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            name=op.f("fk_invitations_tenant_id_invited_by_membership_id_tenant_memberships"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            name=op.f("fk_invitations_tenant_id_role_id_roles"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_invitations_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_invitations_tenant_id_id")),
    )
    op.add_column("auth_sessions", sa.Column("device_name", sa.String(length=80), nullable=True))

    # PIN credentials for children.
    op.drop_constraint(op.f("ck_user_credentials_type_valid"), "user_credentials", type_="check")
    op.create_check_constraint(
        op.f("ck_user_credentials_type_valid"),
        "user_credentials",
        "credential_type IN ('password', 'pin')",
    )
    _replace_lookup_login(_LOOKUP_LOGIN_V2)

    # Security: invitations are tenant-owned; access_codes is a reviewed exemption.
    op.execute("ALTER TABLE invitations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invitations FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON invitations FOR ALL TO {APP_ROLE}"
        " USING (tenant_id = app_current_tenant())"
        " WITH CHECK (tenant_id = app_current_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON invitations TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON access_codes TO {APP_ROLE}")

    # Catalogue, then backfill the new permissions into existing tenants' system roles.
    # The owner role is bound by FORCE RLS, so lift it for this data fix only (inside the
    # migration transaction; it is restored before commit).
    sync_catalogue(op.get_bind())
    op.execute("ALTER TABLE roles NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE role_permissions NO FORCE ROW LEVEL SECURITY")
    op.get_bind().execute(
        sa.text(
            "INSERT INTO role_permissions (tenant_id, role_id, permission_key)"
            " SELECT r.tenant_id, r.id, rtp.permission_key"
            " FROM roles r JOIN role_template_permissions rtp ON rtp.role_key = r.key"
            " WHERE r.is_system AND rtp.permission_key = ANY(:keys)"
            " ON CONFLICT DO NOTHING"
        ),
        {"keys": list(PHASE2_PERMISSIONS)},
    )
    op.execute("ALTER TABLE roles FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE role_permissions FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("ALTER TABLE role_permissions NO FORCE ROW LEVEL SECURITY")
    op.get_bind().execute(
        sa.text("DELETE FROM role_permissions WHERE permission_key = ANY(:keys)"),
        {"keys": list(PHASE2_PERMISSIONS)},
    )
    op.execute("ALTER TABLE role_permissions FORCE ROW LEVEL SECURITY")

    _replace_lookup_login(_LOOKUP_LOGIN_V1)
    op.execute("DELETE FROM user_credentials WHERE credential_type = 'pin'")
    op.drop_constraint(op.f("ck_user_credentials_type_valid"), "user_credentials", type_="check")
    op.create_check_constraint(
        op.f("ck_user_credentials_type_valid"), "user_credentials", "credential_type IN ('password')"
    )
    op.drop_column("auth_sessions", "device_name")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON invitations")
    op.drop_table("invitations")
    op.drop_table("access_codes")
