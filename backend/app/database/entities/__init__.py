"""Importing this package registers every ORM entity on `Base.metadata`."""

from app.database.entities.ai import TenantAiKey, TenantOAuthApp
from app.database.entities.cards import DocumentCard
from app.database.entities.files import FileShare, FileShareFile
from app.database.entities.identity import (
    AuthSession,
    LoginAttempt,
    RefreshToken,
    User,
    UserCredential,
)
from app.database.entities.inbox import InboxItem, InboxMessage, InboxSource
from app.database.entities.integrations import (
    IntegrationConnection,
    ToolConfirmation,
    ToolExecution,
)
from app.database.entities.knowledge import (
    Conversation,
    ConversationMessage,
    DocumentChunk,
    Fact,
    Memory,
    UsageRecord,
)
from app.database.entities.mcp import AccessToken, McpServer, McpTool
from app.database.entities.messaging import (
    ChannelIdentity,
    ChannelLinkAttempt,
    Delivery,
    InboundReceipt,
    PushSubscription,
)
from app.database.entities.onboarding import AccessCode, Invitation
from app.database.entities.operations import AuditEvent, Job, JobQueueEntry
from app.database.entities.planning import WeekPlan
from app.database.entities.screens import Screen, ScreenPairing
from app.database.entities.tasks import (
    Approval,
    Reminder,
    Task,
    TaskAssignee,
    TaskEvent,
    TaskList,
    TaskListMember,
)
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
from app.database.entities.whatsapp import WhatsAppBridge

__all__ = [
    "AccessCode",
    "AccessToken",
    "Approval",
    "AuditEvent",
    "AuthSession",
    "ChannelIdentity",
    "ChannelLinkAttempt",
    "Conversation",
    "ConversationMessage",
    "Delivery",
    "DocumentCard",
    "DocumentChunk",
    "Fact",
    "FileShare",
    "FileShareFile",
    "GuardianRelationship",
    "InboundReceipt",
    "InboxItem",
    "InboxMessage",
    "InboxSource",
    "IntegrationConnection",
    "Invitation",
    "Job",
    "JobQueueEntry",
    "LoginAttempt",
    "McpServer",
    "McpTool",
    "Memory",
    "Permission",
    "PushSubscription",
    "RefreshToken",
    "Reminder",
    "Role",
    "RolePermission",
    "RoleTemplate",
    "RoleTemplatePermission",
    "Screen",
    "ScreenPairing",
    "StoredObject",
    "Task",
    "TaskAssignee",
    "TaskEvent",
    "TaskList",
    "TaskListMember",
    "Tenant",
    "TenantAiKey",
    "TenantMembership",
    "TenantOAuthApp",
    "TenantType",
    "ToolConfirmation",
    "ToolExecution",
    "UsageRecord",
    "User",
    "UserCredential",
    "Vault",
    "VaultMember",
    "WeekPlan",
    "WhatsAppBridge",
]
