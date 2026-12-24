"""Importing this package registers every ORM entity on `Base.metadata`."""

from app.database.entities.identity import (
    AuthSession,
    LoginAttempt,
    RefreshToken,
    User,
    UserCredential,
)
from app.database.entities.onboarding import AccessCode, Invitation
from app.database.entities.operations import AuditEvent, Job, JobQueueEntry
from app.database.entities.tenancy import (
    GuardianRelationship,
    Permission,
    Role,
    RolePermission,
    RoleTemplate,
    RoleTemplatePermission,
    Tenant,
    TenantMembership,
    TenantType,
)
from app.database.entities.vaults import StoredObject, Vault, VaultMember

__all__ = [
    "AccessCode",
    "AuditEvent",
    "AuthSession",
    "GuardianRelationship",
    "Invitation",
    "Job",
    "JobQueueEntry",
    "LoginAttempt",
    "Permission",
    "RefreshToken",
    "Role",
    "RolePermission",
    "RoleTemplate",
    "RoleTemplatePermission",
    "StoredObject",
    "Tenant",
    "TenantMembership",
    "TenantType",
    "User",
    "UserCredential",
    "Vault",
    "VaultMember",
]
