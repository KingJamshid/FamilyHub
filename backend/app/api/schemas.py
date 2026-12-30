"""Request/response models. ORM entities are never returned directly.

Every request model forbids unknown fields, so a `tenant_id` (or any other field the
server derives itself) supplied by a client is rejected with 422.
"""

import uuid
from datetime import date, datetime
from typing import Any, Literal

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
    # The browser's time zone (e.g. Europe/London), so times are local from the start.
    timezone: str | None = Field(default=None, max_length=64)


class LoginRequest(RequestModel):
    identifier: str = Field(min_length=1, max_length=320, description="Email or username")
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class SwitchTenantRequest(RequestModel):
    membership_id: uuid.UUID


Appearance = Literal["system", "light", "dark"]


class UserOut(ResponseModel):
    id: uuid.UUID
    email: str | None
    username: str | None
    display_name: str
    timezone: str
    locale: str
    # Light or dark, each person's own ("system": follow the phone or computer).
    appearance: Appearance = "system"


class SetAppearanceRequest(RequestModel):
    appearance: Appearance


class SetTimezoneRequest(RequestModel):
    timezone: str = Field(min_length=1, max_length=64)


class SetFamilyTimezoneRequest(RequestModel):
    timezone: str = Field(min_length=1, max_length=64)
    # Also everyone in the family (their own time zone, used for their reminders).
    everyone: bool = True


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
    owner_name: str | None = None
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


# --- My membership ------------------------------------------------------------------


class MyMembershipOut(BaseModel):
    """The caller's own role in the active tenant (for tailoring the UI only)."""

    membership_id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_type: str
    role_key: str
    is_owner: bool
    is_child: bool
    # A screen in the house: the app opens on the kitchen board and has no "Mine".
    is_screen: bool = False
    permissions: list[str]
    guardian_of: list[uuid.UUID]


# --- Tasks --------------------------------------------------------------------------


class CreateTaskListRequest(RequestModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(pattern=r"^(personal|family|shared|team|project)$")
    for_child_membership_id: uuid.UUID | None = None
    member_ids: list[uuid.UUID] = Field(default_factory=list[uuid.UUID], max_length=50)
    color: str | None = Field(default=None, max_length=20)
    icon: str | None = Field(default=None, max_length=40)


class TaskListOut(BaseModel):
    id: uuid.UUID
    name: str
    category: str
    visibility: str
    owner_membership_id: uuid.UUID | None
    owner_name: str | None
    can_write: bool
    color: str | None
    icon: str | None


class CreateTaskRequest(RequestModel):
    list_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    assignee_membership_id: uuid.UUID | None = None
    # Several people (one shared task); the single field above is the same as one.
    assignee_membership_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    priority: str = Field(default="normal", pattern=r"^(low|normal|high|urgent)$")
    due_at: datetime | None = None
    starts_at: datetime | None = None
    recurrence_rule: str | None = Field(default=None, max_length=200)
    requires_review: bool | None = None
    parent_task_id: uuid.UUID | None = None
    remind_minutes_before: int | None = Field(default=None, ge=0, le=60 * 24 * 14)


class UpdateTaskRequest(RequestModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    assignee_membership_id: uuid.UUID | None = None
    # Replaces everyone it's for ([] for no one).
    assignee_membership_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    priority: str | None = Field(default=None, pattern=r"^(low|normal|high|urgent)$")
    due_at: datetime | None = None
    starts_at: datetime | None = None
    recurrence_rule: str | None = Field(default=None, max_length=200)
    requires_review: bool | None = None


class TaskStatusRequest(RequestModel):
    status: str = Field(
        pattern=r"^(inbox|not_started|in_progress|waiting|completed|cancelled|archived)$"
    )
    note: str | None = Field(default=None, max_length=2000)


class TaskReviewRequest(RequestModel):
    approve: bool
    note: str | None = Field(default=None, max_length=2000)


class TaskNoteRequest(RequestModel):
    note: str = Field(min_length=1, max_length=2000)


class TaskPersonOut(BaseModel):
    membership_id: uuid.UUID
    name: str


class TaskOut(BaseModel):
    id: uuid.UUID
    task_list_id: uuid.UUID
    list_name: str
    title: str
    description: str
    status: str
    priority: str
    created_by_membership_id: uuid.UUID
    assignee_membership_id: uuid.UUID | None
    assignee_name: str | None
    # Everyone it's for, main person first.
    assignees: list["TaskPersonOut"] = []
    due_at: datetime | None
    starts_at: datetime | None
    completed_at: datetime | None
    recurrence_rule: str | None
    requires_review: bool
    reviewed_at: datetime | None
    source: str
    parent_task_id: uuid.UUID | None
    # The Inbox suggestion it was accepted from, and where that came from ("email" or
    # "whatsapp"), so the task can show the email behind it.
    inbox_item_id: uuid.UUID | None = None
    inbox_source: str | None = None
    can_edit: bool
    can_change_status: bool
    can_review: bool


class TaskEventOut(BaseModel):
    id: uuid.UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    note: str | None
    membership_id: uuid.UUID
    member_name: str
    created_at: datetime


# --- Approvals ----------------------------------------------------------------------


class ApprovalOut(ResponseModel):
    id: uuid.UUID
    requested_by_membership_id: uuid.UUID
    action_type: str
    summary: str
    status: str
    decided_by_membership_id: uuid.UUID | None
    decided_at: datetime | None
    expires_at: datetime
    created_at: datetime


class ApprovalDecisionRequest(RequestModel):
    approve: bool


# --- Conversations and memory -------------------------------------------------------


class ConversationOut(ResponseModel):
    id: uuid.UUID
    title: str
    channel: str
    created_at: datetime
    updated_at: datetime


class RenameConversationRequest(RequestModel):
    title: str = Field(min_length=1, max_length=200)


class ChatSourceOut(BaseModel):
    kind: str
    id: str
    label: str
    scope: str


class MessageOut(ResponseModel):
    id: uuid.UUID
    role: str
    content: str
    status: str
    model: str | None
    routing_reason: str | None
    sources: list[ChatSourceOut]
    created_at: datetime


class ChatRequest(RequestModel):
    conversation_id: uuid.UUID | None = None
    content: str = Field(min_length=1, max_length=8000)


class ChatResponse(BaseModel):
    conversation_id: uuid.UUID
    message: MessageOut


class MemoryOut(BaseModel):
    id: uuid.UUID
    content: str
    memory_type: str
    scope: str
    owner_name: str | None
    importance: int
    confidence: float
    source: str
    status: str
    is_authoritative: bool
    has_embedding: bool
    can_edit: bool
    source_conversation_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class CreateMemoryRequest(RequestModel):
    content: str = Field(min_length=3, max_length=2000)
    scope: str = Field(default="personal", pattern=r"^(personal|family)$")
    memory_type: str = Field(default="context", max_length=20)
    importance: int = Field(default=3, ge=1, le=5)


class UpdateMemoryRequest(RequestModel):
    content: str | None = Field(default=None, min_length=3, max_length=2000)
    scope: str | None = Field(default=None, pattern=r"^(personal|family)$")
    memory_type: str | None = Field(default=None, max_length=20)
    importance: int | None = Field(default=None, ge=1, le=5)
    is_authoritative: bool | None = None


class FactOut(BaseModel):
    id: uuid.UUID
    subject: str
    attribute: str
    value: str
    value_date: date | None
    scope: str
    can_edit: bool
    updated_at: datetime


class CreateFactRequest(RequestModel):
    subject: str = Field(min_length=1, max_length=200)
    attribute: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=2000)
    value_date: date | None = None
    scope: str = Field(default="family", pattern=r"^(personal|family)$")


class UpdateFactRequest(RequestModel):
    subject: str | None = Field(default=None, min_length=1, max_length=200)
    attribute: str | None = Field(default=None, min_length=1, max_length=200)
    value: str | None = Field(default=None, min_length=1, max_length=2000)
    value_date: date | None = None
