"""Global catalogue: tenant types, permissions and role templates.

This module is the single source of truth. Migrations call `sync_catalogue` to upsert it,
and a test asserts the database matches. Changing the catalogue therefore needs a new
migration that calls `sync_catalogue` again.

Role templates are *defaults*: when a tenant is provisioned the applicable templates are
copied into tenant-owned roles, which the tenant can then configure.

Important: no permission grants access to another member's private data. Administrative
permissions (users.manage, tenant.manage, admin.audit) are deliberately separate from
personal-data access, which comes only from ownership, explicit sharing or a stored
guardian relationship.
"""

from dataclasses import dataclass
from typing import Final

from sqlalchemy import text
from sqlalchemy.engine import Connection


class P:
    """Permission keys used in code."""

    TENANT_READ: Final = "tenant.read"
    TENANT_MANAGE: Final = "tenant.manage"
    USERS_READ: Final = "users.read"
    USERS_MANAGE: Final = "users.manage"
    ROLES_MANAGE: Final = "roles.manage"
    GUARDIANS_MANAGE: Final = "guardians.manage"
    CHILDREN_MANAGE: Final = "children.manage"
    TASKS_PERSONAL_WRITE: Final = "tasks.personal.write"
    TASKS_FAMILY_READ: Final = "tasks.family.read"
    TASKS_FAMILY_WRITE: Final = "tasks.family.write"
    TASKS_ASSIGN: Final = "tasks.assign"
    VAULT_PERSONAL_READ: Final = "vault.personal.read"
    VAULT_PERSONAL_WRITE: Final = "vault.personal.write"
    VAULT_FAMILY_READ: Final = "vault.family.read"
    VAULT_FAMILY_WRITE: Final = "vault.family.write"
    VAULT_SHARED_MANAGE: Final = "vault.shared.manage"
    MEMORY_PERSONAL_READ: Final = "memory.personal.read"
    MEMORY_PERSONAL_WRITE: Final = "memory.personal.write"
    MEMORY_FAMILY_READ: Final = "memory.family.read"
    MEMORY_FAMILY_WRITE: Final = "memory.family.write"
    EMAIL_READ: Final = "email.read"
    EMAIL_DRAFT: Final = "email.draft"
    EMAIL_SEND: Final = "email.send"
    EMAIL_DELETE: Final = "email.delete"
    CALENDAR_READ: Final = "calendar.read"
    CALENDAR_WRITE: Final = "calendar.write"
    CALENDAR_DELETE: Final = "calendar.delete"
    MESSAGING_READ: Final = "messaging.read"
    MESSAGING_SEND: Final = "messaging.send"
    WEB_SEARCH: Final = "web.search"
    WEB_BROWSE: Final = "web.browse"
    HOMEASSISTANT_READ: Final = "homeassistant.read"
    HOMEASSISTANT_CONTROL: Final = "homeassistant.control"
    AGENT_AUTONOMOUS: Final = "agent.autonomous"
    AGENT_HIGH_RISK: Final = "agent.high_risk"
    ADMIN_AUDIT: Final = "admin.audit"
    ADMIN_INTEGRATIONS: Final = "admin.integrations"
    MCP_USE: Final = "mcp.use"


TENANT_TYPES: Final[dict[str, str]] = {
    "family": "Family / household",
    "individual": "Individual",
    "couple": "Couple",
    "business": "Business / organisation",
}

PERSONAL_TENANT_TYPES: Final = ("family", "individual", "couple")
ALL_TENANT_TYPES: Final = (*PERSONAL_TENANT_TYPES, "business")

PERMISSIONS: Final[dict[str, tuple[str, str]]] = {
    # key: (category, description)
    P.TENANT_READ: ("tenant", "View tenant details"),
    P.TENANT_MANAGE: ("tenant", "Change tenant settings and AI policy"),
    P.USERS_READ: ("users", "View the member list"),
    P.USERS_MANAGE: ("users", "Change member roles and remove members"),
    P.ROLES_MANAGE: ("users", "Create and configure roles"),
    P.GUARDIANS_MANAGE: ("users", "Create and remove guardian relationships"),
    P.CHILDREN_MANAGE: ("users", "Create child accounts and invite children"),
    P.TASKS_PERSONAL_WRITE: ("tasks", "Create and manage your own task lists and tasks"),
    P.TASKS_FAMILY_READ: ("tasks", "See tenant-shared task lists"),
    P.TASKS_FAMILY_WRITE: ("tasks", "Create and edit tasks in tenant-shared lists"),
    P.TASKS_ASSIGN: ("tasks", "Assign tasks to other members"),
    P.VAULT_PERSONAL_READ: ("vault", "Read your own personal vault"),
    P.VAULT_PERSONAL_WRITE: ("vault", "Write to your own personal vault"),
    P.VAULT_FAMILY_READ: ("vault", "Read tenant-wide shared vaults"),
    P.VAULT_FAMILY_WRITE: ("vault", "Write to tenant-wide shared vaults"),
    P.VAULT_SHARED_MANAGE: ("vault", "Create shared vaults and manage their members"),
    P.MEMORY_PERSONAL_READ: ("memory", "Read your own memories"),
    P.MEMORY_PERSONAL_WRITE: ("memory", "Create and edit your own memories"),
    P.MEMORY_FAMILY_READ: ("memory", "Read tenant-shared memories"),
    P.MEMORY_FAMILY_WRITE: ("memory", "Create and edit tenant-shared memories"),
    P.EMAIL_READ: ("email", "Read and search your email"),
    P.EMAIL_DRAFT: ("email", "Draft emails"),
    P.EMAIL_SEND: ("email", "Send emails (confirmation required)"),
    P.EMAIL_DELETE: ("email", "Delete emails (confirmation required)"),
    P.CALENDAR_READ: ("calendar", "Read calendars"),
    P.CALENDAR_WRITE: ("calendar", "Create and update calendar events"),
    P.CALENDAR_DELETE: ("calendar", "Delete calendar events (confirmation required)"),
    P.MESSAGING_READ: ("messaging", "Chat with Jarvis over WhatsApp and other messaging apps"),
    P.MESSAGING_SEND: ("messaging", "Receive messages and reminders from Jarvis"),
    P.WEB_SEARCH: ("web", "Search the web"),
    P.WEB_BROWSE: ("web", "Fetch web pages"),
    P.HOMEASSISTANT_READ: ("homeassistant", "Read home device states"),
    P.HOMEASSISTANT_CONTROL: ("homeassistant", "Control home devices"),
    P.AGENT_AUTONOMOUS: ("agent", "Allow the assistant to run scheduled/autonomous tasks"),
    P.AGENT_HIGH_RISK: ("agent", "Request high-risk agent actions (confirmation required)"),
    P.ADMIN_AUDIT: ("admin", "View the tenant audit log"),
    P.ADMIN_INTEGRATIONS: ("admin", "Configure tenant integrations"),
    P.MCP_USE: ("agent", "Use tools from MCP servers the owner has enabled"),
}

_ADULT_PERSONAL: Final = (
    P.TENANT_READ,
    P.USERS_READ,
    P.VAULT_PERSONAL_READ,
    P.VAULT_PERSONAL_WRITE,
    P.VAULT_FAMILY_READ,
    P.VAULT_FAMILY_WRITE,
    P.MEMORY_PERSONAL_READ,
    P.MEMORY_PERSONAL_WRITE,
    P.MEMORY_FAMILY_READ,
    P.MEMORY_FAMILY_WRITE,
    P.EMAIL_READ,
    P.EMAIL_DRAFT,
    P.EMAIL_SEND,
    P.EMAIL_DELETE,
    P.CALENDAR_READ,
    P.CALENDAR_WRITE,
    P.CALENDAR_DELETE,
    P.MESSAGING_READ,
    P.MESSAGING_SEND,
    P.WEB_SEARCH,
    P.WEB_BROWSE,
    P.HOMEASSISTANT_READ,
    P.HOMEASSISTANT_CONTROL,
    P.TASKS_PERSONAL_WRITE,
    P.TASKS_FAMILY_READ,
    P.TASKS_FAMILY_WRITE,
    P.TASKS_ASSIGN,
    P.MCP_USE,
)


@dataclass(frozen=True)
class RoleTemplateDef:
    key: str
    display_name: str
    description: str
    tenant_types: tuple[str, ...]
    permissions: tuple[str, ...]
    is_owner: bool = False
    is_child: bool = False
    sort_order: int = 0


ROLE_TEMPLATES: Final[tuple[RoleTemplateDef, ...]] = (
    # --- Personal tenants (family / individual / couple) ---
    RoleTemplateDef(
        key="owner",
        display_name="Owner",
        description="Tenant owner with full administrative control.",
        tenant_types=PERSONAL_TENANT_TYPES,
        permissions=tuple(PERMISSIONS),
        is_owner=True,
        sort_order=10,
    ),
    RoleTemplateDef(
        key="parent_guardian",
        display_name="Parent / guardian",
        description="Adult who can be linked as guardian of child members.",
        tenant_types=("family",),
        permissions=(
            *_ADULT_PERSONAL,
            P.AGENT_AUTONOMOUS,
            P.VAULT_SHARED_MANAGE,
            P.CHILDREN_MANAGE,
        ),
        sort_order=20,
    ),
    RoleTemplateDef(
        key="adult_member",
        display_name="Adult member",
        description="Adult member without administrative powers.",
        tenant_types=PERSONAL_TENANT_TYPES,
        permissions=_ADULT_PERSONAL,
        sort_order=30,
    ),
    RoleTemplateDef(
        key="child_member",
        display_name="Child",
        description="Child account with restricted, age-appropriate permissions.",
        tenant_types=("family",),
        permissions=(
            P.TENANT_READ,
            P.USERS_READ,
            P.VAULT_PERSONAL_READ,
            P.VAULT_PERSONAL_WRITE,
            P.VAULT_FAMILY_READ,
            P.MEMORY_PERSONAL_READ,
            P.MEMORY_PERSONAL_WRITE,
            P.MEMORY_FAMILY_READ,
            P.CALENDAR_READ,
            # The family's email, read-only (ADR 0010 amendment): no drafting or sending.
            P.EMAIL_READ,
            P.WEB_SEARCH,
            P.TASKS_PERSONAL_WRITE,
            P.TASKS_FAMILY_READ,
        ),
        is_child=True,
        sort_order=40,
    ),
    RoleTemplateDef(
        key="guest",
        display_name="Guest",
        description="Limited access to specifically shared resources.",
        tenant_types=PERSONAL_TENANT_TYPES,
        permissions=(P.TENANT_READ,),
        sort_order=50,
    ),
    # --- Business tenants ---
    RoleTemplateDef(
        key="business_owner",
        display_name="Business owner",
        description="Business owner with full administrative control.",
        tenant_types=("business",),
        permissions=tuple(PERMISSIONS),
        is_owner=True,
        sort_order=10,
    ),
    RoleTemplateDef(
        key="business_admin",
        display_name="Administrator",
        description="Administers members, roles, integrations and audit.",
        tenant_types=("business",),
        permissions=(
            P.TENANT_READ,
            P.TENANT_MANAGE,
            P.USERS_READ,
            P.USERS_MANAGE,
            P.ROLES_MANAGE,
            P.VAULT_PERSONAL_READ,
            P.VAULT_PERSONAL_WRITE,
            P.VAULT_FAMILY_READ,
            P.VAULT_FAMILY_WRITE,
            P.VAULT_SHARED_MANAGE,
            P.ADMIN_AUDIT,
            P.ADMIN_INTEGRATIONS,
            P.TASKS_PERSONAL_WRITE,
            P.TASKS_FAMILY_READ,
        ),
        sort_order=20,
    ),
    RoleTemplateDef(
        key="manager",
        display_name="Manager",
        description="Manages team work and shared knowledge.",
        tenant_types=("business",),
        permissions=(*_ADULT_PERSONAL, P.VAULT_SHARED_MANAGE),
        sort_order=30,
    ),
    RoleTemplateDef(
        key="employee",
        display_name="Employee",
        description="Standard business member.",
        tenant_types=("business",),
        permissions=_ADULT_PERSONAL,
        sort_order=40,
    ),
    RoleTemplateDef(
        key="external_guest",
        display_name="External guest",
        description="Limited access to specifically shared resources.",
        tenant_types=("business",),
        permissions=(P.TENANT_READ,),
        sort_order=50,
    ),
)


PHASE2_PERMISSIONS: Final = (
    P.CHILDREN_MANAGE,
    P.TASKS_PERSONAL_WRITE,
    P.TASKS_FAMILY_READ,
    P.TASKS_FAMILY_WRITE,
    P.TASKS_ASSIGN,
)


def owner_template_key(tenant_type: str) -> str:
    return "business_owner" if tenant_type == "business" else "owner"


def sync_catalogue(conn: Connection) -> None:
    """Idempotently upsert the catalogue. Runs as the migration (owner) role."""
    for key, name in TENANT_TYPES.items():
        conn.execute(
            text(
                "INSERT INTO tenant_types (key, display_name) VALUES (:k, :n) "
                "ON CONFLICT (key) DO UPDATE SET display_name = EXCLUDED.display_name"
            ),
            {"k": key, "n": name},
        )
    for key, (category, description) in PERMISSIONS.items():
        conn.execute(
            text(
                "INSERT INTO permissions (key, category, description) VALUES (:k, :c, :d) "
                "ON CONFLICT (key) DO UPDATE SET category = EXCLUDED.category, "
                "description = EXCLUDED.description"
            ),
            {"k": key, "c": category, "d": description},
        )
    conn.execute(text("DELETE FROM role_template_permissions"))
    for t in ROLE_TEMPLATES:
        conn.execute(
            text(
                "INSERT INTO role_templates (key, display_name, description, tenant_types,"
                " is_owner, is_child, sort_order) VALUES (:k, :n, :d, :tt, :o, :c, :s) "
                "ON CONFLICT (key) DO UPDATE SET display_name = EXCLUDED.display_name, "
                "description = EXCLUDED.description, tenant_types = EXCLUDED.tenant_types, "
                "is_owner = EXCLUDED.is_owner, is_child = EXCLUDED.is_child, "
                "sort_order = EXCLUDED.sort_order"
            ),
            {
                "k": t.key,
                "n": t.display_name,
                "d": t.description,
                "tt": list(t.tenant_types),
                "o": t.is_owner,
                "c": t.is_child,
                "s": t.sort_order,
            },
        )
        for permission in t.permissions:
            conn.execute(
                text(
                    "INSERT INTO role_template_permissions (role_key, permission_key) "
                    "VALUES (:r, :p)"
                ),
                {"r": t.key, "p": permission},
            )


# Granted to existing tenants' system roles by migration 0008.
PHASE4B_MCP_PERMISSIONS: Final = (P.MCP_USE,)
