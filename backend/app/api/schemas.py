"""Request/response models. ORM entities are never returned directly.

Every request model forbids unknown fields, so a `tenant_id` (or any other field the
server derives itself) supplied by a client is rejected with 422.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Auth ---------------------------------------------------------------------------


class RegisterRequest(RequestModel):
    email: EmailStr
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    display_name: str = Field(min_length=1, max_length=100)


class LoginRequest(RequestModel):
    identifier: str = Field(min_length=1, max_length=320, description="Email or username")
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class SwitchTenantRequest(RequestModel):
    membership_id: uuid.UUID


class UserOut(ResponseModel):
    id: uuid.UUID
    email: str | None
    username: str | None
    display_name: str
    timezone: str
    locale: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int


class MembershipOut(ResponseModel):
    membership_id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_name: str
    tenant_type: str
    role_key: str
    role_name: str


class MeResponse(BaseModel):
    user: UserOut
    memberships: list[MembershipOut]
    active_tenant_id: uuid.UUID | None


# --- Tenants ------------------------------------------------------------------------


class CreateTenantRequest(RequestModel):
    name: str = Field(min_length=1, max_length=120)
    tenant_type: str = Field(pattern=r"^(family|individual|couple|business)$")
    timezone: str | None = Field(default=None, max_length=64)
    locale: str | None = Field(default=None, max_length=16)


class UpdateTenantRequest(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)
    locale: str | None = Field(default=None, max_length=16)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    assistant_name: str | None = Field(default=None, min_length=1, max_length=60)


class TenantOut(ResponseModel):
    id: uuid.UUID
    name: str
    slug: str
    tenant_type: str
    timezone: str
    locale: str
    currency: str
    assistant_name: str


class TenantCreatedResponse(BaseModel):
    tenant: TenantOut
    membership_id: uuid.UUID


class MemberOut(ResponseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    email: str | None
    role_id: uuid.UUID
    role_key: str
    role_name: str
    is_owner: bool
    is_child: bool
    status: str
    is_me: bool = False


class ChangeRoleRequest(RequestModel):
    role_id: uuid.UUID


# --- Roles and permissions ----------------------------------------------------------


class PermissionOut(ResponseModel):
    key: str
    category: str
    description: str


class RoleOut(BaseModel):
    id: uuid.UUID
    key: str
    display_name: str
    description: str
    is_system: bool
    is_owner: bool
    is_child: bool
    permissions: list[str]


class CreateRoleRequest(RequestModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    display_name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    permissions: list[str] = Field(default_factory=list[str], max_length=100)


class UpdateRolePermissionsRequest(RequestModel):
    permissions: list[str] = Field(max_length=100)


# --- Guardians ----------------------------------------------------------------------


class GuardianOut(ResponseModel):
    id: uuid.UUID
    guardian_membership_id: uuid.UUID
    child_membership_id: uuid.UUID
    created_at: datetime


class CreateGuardianRequest(RequestModel):
    guardian_membership_id: uuid.UUID
    child_membership_id: uuid.UUID


# --- Vaults -------------------------------------------------------------------------


class VaultOut(BaseModel):
    id: uuid.UUID
    name: str
    vault_type: str
    visibility: str
    is_mine: bool
    can_write: bool
    created_at: datetime


class StoredObjectOut(ResponseModel):
    id: uuid.UUID
    vault_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    classification: str
    created_at: datetime


# --- Audit --------------------------------------------------------------------------


class AuditEventOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    membership_id: uuid.UUID | None
    event_type: str
    resource_type: str | None
    resource_id: str | None
    result: str
    metadata: dict[str, Any]
    created_at: datetime


# --- Onboarding ---------------------------------------------------------------------


class CreateInvitationRequest(RequestModel):
    email: EmailStr
    role_id: uuid.UUID


class InvitationOut(ResponseModel):
    id: uuid.UUID
    email: str
    role_id: uuid.UUID
    expires_at: datetime
    created_at: datetime


class InvitationCreatedResponse(BaseModel):
    invitation: InvitationOut
    # Shown once to the inviter to share; only a hash is stored.
    invite_url: str


class InvitationTokenRequest(RequestModel):
    token: str = Field(min_length=20, max_length=200)


class InvitationPreviewOut(ResponseModel):
    tenant_name: str
    tenant_type: str
    role_name: str
    is_child_role: bool
    invited_by: str
    email: str


class AcceptedInvitationResponse(BaseModel):
    membership_id: uuid.UUID
    tenant_id: uuid.UUID


class CreateChildRequest(RequestModel):
    display_name: str = Field(min_length=1, max_length=100)
    username: str | None = Field(default=None, min_length=3, max_length=32)
    pin: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class ChildOut(ResponseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    username: str


class PairingCodeOut(BaseModel):
    code: str
    pair_url: str
    expires_at: datetime


class PairDeviceRequest(RequestModel):
    code: str = Field(pattern=r"^\s*\d{6}\s*$")
    device_name: str = Field(min_length=1, max_length=80)
    pin: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class SetPinRequest(RequestModel):
    pin: str = Field(pattern=r"^\d{4,8}$")


class DeviceOut(ResponseModel):
    session_id: uuid.UUID
    device_name: str
    created_at: datetime
    last_seen_at: datetime
