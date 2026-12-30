import type {
  AccessTokenItem,
  AiSettings,
  CloudPolicy,
  CreatedAccessToken,
  Approval,
  BriefingSetting,
  ChannelIdentity,
  ChatMessageRecord,
  ChatResponse,
  InboxEmail,
  InboxItem,
  InboxSource,
  SignInApp,
  ConfirmationOutcome,
  Connection,
  Conversation,
  FactItem,
  FamilyAccounts,
  FamilyProfile,
  DocumentCard,
  FileShareStatus,
  WeekPlan,
  MemoryItem,
  MessagingConfig,
  Child,
  Device,
  Guardian,
  Invitation,
  IntegrationAvailability,
  InvitationPreview,
  LinkStarted,
  McpServerItem,
  McpToolItem,
  Me,
  Member,
  MyMembership,
  PairingCode,
  PendingConfirmation,
  ReminderItem,
  Repeat,
  Role,
  StoredObject,
  Task,
  TaskEvent,
  TaskList,
  TaskStatus,
  Tenant,
  TenantType,
  TestDelivery,
  TokenResponse,
  User,
  Vault,
  VoiceSettings,
  WhatsAppSetup,
  WritableCalendar,
} from "../types/api";
import {
  ApiError,
  apiDownload,
  apiPostForBlob,
  apiPostForm,
  apiRequest,
  apiUpload,
  setAccessToken,
} from "./api";
import { ScreenSignedOut } from "./screen";

const enc = encodeURIComponent;

// --- Auth -------------------------------------------------------------------------------

export async function login(identifier: string, password: string): Promise<void> {
  const tokens = await apiRequest<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: { identifier, password },
    noRetry: true,
  });
  setAccessToken(tokens.access_token);
}

export function register(email: string, password: string, displayName: string): Promise<User> {
  return apiRequest<User>("/api/v1/auth/register", {
    method: "POST",
    // The browser's time zone, so times are local from the start.
    body: {
      email,
      password,
      display_name: displayName,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    },
    noRetry: true,
  });
}

export async function logout(): Promise<void> {
  try {
    await apiRequest<undefined>("/api/v1/auth/logout", { method: "POST", noRetry: true });
  } finally {
    setAccessToken(null);
  }
}

export async function pairDevice(code: string, deviceName: string, pin?: string): Promise<void> {
  const tokens = await apiRequest<TokenResponse>("/api/v1/auth/pair", {
    method: "POST",
    body: pin ? { code, device_name: deviceName, pin } : { code, device_name: deviceName },
    noRetry: true,
  });
  setAccessToken(tokens.access_token);
}

export const getMe = () => apiRequest<Me>("/api/v1/auth/me");

export const switchTenant = (membershipId: string) =>
  apiRequest<undefined>("/api/v1/auth/switch-tenant", {
    method: "POST",
    body: { membership_id: membershipId },
  });

// --- Tenants and members ------------------------------------------------------------

export const createTenant = (name: string, tenantType: TenantType) =>
  apiRequest<{ tenant: Tenant; membership_id: string }>("/api/v1/tenants", {
    method: "POST",
    // The browser's time zone, so reminders and repeats follow local time.
    body: {
      name,
      tenant_type: tenantType,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    },
  });

export const getCurrentTenant = () => apiRequest<Tenant>("/api/v1/tenants/current");
export const getMyMembership = () => apiRequest<MyMembership>("/api/v1/tenants/current/me");
export const listMembers = () => apiRequest<Member[]>("/api/v1/tenants/current/members");
export const listRoles = () => apiRequest<Role[]>("/api/v1/roles");
export const listGuardians = () => apiRequest<Guardian[]>("/api/v1/guardians");

export const changeMemberRole = (membershipId: string, roleId: string) =>
  apiRequest<undefined>(`/api/v1/tenants/current/members/${enc(membershipId)}`, {
    method: "PATCH",
    body: { role_id: roleId },
  });

// --- Invitations and children -------------------------------------------------------

export const createInvitation = (email: string, roleId: string) =>
  apiRequest<{ invitation: Invitation; invite_url: string }>("/api/v1/invitations", {
    method: "POST",
    body: { email, role_id: roleId },
  });
export const listInvitations = () => apiRequest<Invitation[]>("/api/v1/invitations");
export const revokeInvitation = (id: string) =>
  apiRequest<undefined>(`/api/v1/invitations/${enc(id)}`, { method: "DELETE" });
export const previewInvitation = (token: string) =>
  apiRequest<InvitationPreview>("/api/v1/invitations/preview", {
    method: "POST",
    body: { token },
  });
export const acceptInvitation = (token: string) =>
  apiRequest<{ membership_id: string; tenant_id: string }>("/api/v1/invitations/accept", {
    method: "POST",
    body: { token },
  });

export const createChild = (displayName: string, pin?: string) =>
  apiRequest<Child>("/api/v1/children", {
    method: "POST",
    body: pin ? { display_name: displayName, pin } : { display_name: displayName },
  });
export const issuePairingCode = (childId: string) =>
  apiRequest<PairingCode>(`/api/v1/children/${enc(childId)}/pairing-codes`, { method: "POST" });
export const listDevices = (childId: string) =>
  apiRequest<Device[]>(`/api/v1/children/${enc(childId)}/devices`);
export const revokeDevice = (childId: string, sessionId: string) =>
  apiRequest<undefined>(`/api/v1/children/${enc(childId)}/devices/${enc(sessionId)}`, {
    method: "DELETE",
  });
export const setChildPin = (childId: string, pin: string) =>
  apiRequest<undefined>(`/api/v1/children/${enc(childId)}/pin`, {
    method: "PUT",
    body: { pin },
  });

// --- Tasks --------------------------------------------------------------------------

export const listTaskLists = () => apiRequest<TaskList[]>("/api/v1/task-lists");
export const ensureDefaultLists = () =>
  apiRequest<undefined>("/api/v1/task-lists/defaults", { method: "POST" });
export const createTaskList = (name: string, category: TaskList["category"]) =>
  apiRequest<TaskList>("/api/v1/task-lists", { method: "POST", body: { name, category } });

export interface TaskQuery {
  listId?: string;
  assigneeId?: string;
  status?: TaskStatus[];
  includeClosed?: boolean;
}

export function listTasks(query: TaskQuery = {}): Promise<Task[]> {
  const params = new URLSearchParams();
  if (query.listId) params.set("list_id", query.listId);
  if (query.assigneeId) params.set("assignee_id", query.assigneeId);
  for (const s of query.status ?? []) params.append("status", s);
  if (query.includeClosed) params.set("include_closed", "true");
  const qs = params.toString();
  return apiRequest<Task[]>(`/api/v1/tasks${qs ? `?${qs}` : ""}`);
}

export interface NewTask {
  list_id?: string;
  title: string;
  description?: string;
  assignee_membership_id?: string;
  /** Several people: one shared task any of them can mark done. */
  assignee_membership_ids?: string[];
  due_at?: string;
  recurrence_rule?: string;
  requires_review?: boolean;
}

export const createTask = (task: NewTask) =>
  apiRequest<Task>("/api/v1/tasks", { method: "POST", body: task });

/** Only the fields given change; null clears one (e.g. no due date). */
export interface TaskChanges {
  title?: string;
  description?: string;
  /** Replaces everyone it's for. */
  assignee_membership_ids?: string[];
  due_at?: string | null;
  recurrence_rule?: string | null;
}
export const updateTask = (taskId: string, changes: TaskChanges) =>
  apiRequest<Task>(`/api/v1/tasks/${enc(taskId)}`, { method: "PATCH", body: changes });
export const setTaskStatus = (taskId: string, status: TaskStatus, note?: string) =>
  apiRequest<Task>(`/api/v1/tasks/${enc(taskId)}/status`, {
    method: "POST",
    body: note ? { status, note } : { status },
  });
export const reviewTask = (taskId: string, approve: boolean) =>
  apiRequest<Task>(`/api/v1/tasks/${enc(taskId)}/review`, { method: "POST", body: { approve } });
export const addTaskNote = (taskId: string, note: string) =>
  apiRequest<undefined>(`/api/v1/tasks/${enc(taskId)}/notes`, { method: "POST", body: { note } });
export const taskHistory = (taskId: string) =>
  apiRequest<TaskEvent[]>(`/api/v1/tasks/${enc(taskId)}/history`);

// --- Approvals ----------------------------------------------------------------------

export const listApprovals = () => apiRequest<Approval[]>("/api/v1/approvals");
export const decideApproval = (id: string, approve: boolean) =>
  apiRequest<Approval>(`/api/v1/approvals/${enc(id)}/decision`, {
    method: "POST",
    body: { approve },
  });

// --- Vaults -------------------------------------------------------------------------

export const listVaults = () => apiRequest<Vault[]>("/api/v1/vaults");
export const listObjects = (vaultId: string) =>
  apiRequest<StoredObject[]>(`/api/v1/vaults/${enc(vaultId)}/objects`);
export const uploadObject = (vaultId: string, file: File) =>
  apiUpload<StoredObject>(`/api/v1/vaults/${enc(vaultId)}/objects`, file);
export const downloadObject = (objectId: string) =>
  apiDownload(`/api/v1/objects/${enc(objectId)}/content`);
export const deleteObject = (objectId: string) =>
  apiRequest<undefined>(`/api/v1/objects/${enc(objectId)}`, { method: "DELETE" });

// --- Conversations and memory --------------------------------------------------------

export const listConversations = () => apiRequest<Conversation[]>("/api/v1/conversations");
export const listMessages = (conversationId: string) =>
  apiRequest<ChatMessageRecord[]>(`/api/v1/conversations/${enc(conversationId)}/messages`);
export const deleteConversation = (conversationId: string) =>
  apiRequest<undefined>(`/api/v1/conversations/${enc(conversationId)}`, { method: "DELETE" });

export function listMemories(query?: string, scope?: string): Promise<MemoryItem[]> {
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (scope) params.set("scope", scope);
  const qs = params.toString();
  return apiRequest<MemoryItem[]>(`/api/v1/memories${qs ? `?${qs}` : ""}`);
}
export const createMemory = (content: string, scope: "personal" | "family") =>
  apiRequest<MemoryItem>("/api/v1/memories", { method: "POST", body: { content, scope } });
export const updateMemory = (
  id: string,
  changes: Partial<Pick<MemoryItem, "content" | "scope" | "is_authoritative">>,
) => apiRequest<MemoryItem>(`/api/v1/memories/${enc(id)}`, { method: "PATCH", body: changes });
export const deleteMemory = (id: string) =>
  apiRequest<undefined>(`/api/v1/memories/${enc(id)}`, { method: "DELETE" });

export const listFacts = (query?: string) =>
  apiRequest<FactItem[]>(`/api/v1/facts${query ? `?q=${enc(query)}` : ""}`);
export const createFact = (fact: {
  subject: string;
  attribute: string;
  value: string;
  scope: "personal" | "family";
}) => apiRequest<FactItem>("/api/v1/facts", { method: "POST", body: fact });
export const deleteFact = (id: string) =>
  apiRequest<undefined>(`/api/v1/facts/${enc(id)}`, { method: "DELETE" });

// --- Integrations and tool confirmations ---------------------------------------------

export const setMyTimezone = (timezone: string) =>
  apiRequest<User>("/api/v1/auth/me/timezone", { method: "PUT", body: { timezone } });
/** The family's time zone; `everyone` sets each member's own too. */
export const setFamilyTimezone = (timezone: string, everyone: boolean) =>
  apiRequest<Tenant>("/api/v1/tenants/current/timezone", {
    method: "PUT",
    body: { timezone, everyone },
  });

export const setAppearance = (appearance: User["appearance"]) =>
  apiRequest<User>("/api/v1/auth/me/appearance", { method: "PUT", body: { appearance } });
export const listConnections = () => apiRequest<Connection[]>("/api/v1/integrations");
export const integrationAvailability = () =>
  apiRequest<IntegrationAvailability>("/api/v1/integrations/available");
export const addCalendarLink = (name: string, url: string) =>
  apiRequest<Connection>("/api/v1/integrations/ical", { method: "POST", body: { name, url } });
export const familyAccounts = () => apiRequest<FamilyAccounts>("/api/v1/integrations/family");
export const setFamilyAccounts = (body: { calendar?: string; calendars?: string[] }) =>
  apiRequest<FamilyAccounts>("/api/v1/integrations/family", { method: "PUT", body });
export const addCalDav = (account: {
  username: string;
  password: string;
  url?: string;
  name?: string;
}) => apiRequest<Connection>("/api/v1/integrations/caldav", { method: "POST", body: account });
export const addImap = (account: {
  address: string;
  password: string;
  imap_host?: string;
  smtp_host?: string;
}) => apiRequest<Connection>("/api/v1/integrations/imap", { method: "POST", body: account });
export const removeConnection = (id: string) =>
  apiRequest<undefined>(`/api/v1/integrations/${enc(id)}`, { method: "DELETE" });
export const startGoogle = () =>
  apiRequest<{ authorize_url: string }>("/api/v1/integrations/google/start");
export const startMicrosoft = () =>
  apiRequest<{ authorize_url: string }>("/api/v1/integrations/microsoft/start");
export const calendarText = (days = 7) =>
  apiRequest<{ text: string }>(`/api/v1/calendar/events?days=${days}`);

export const listConfirmations = (conversationId: string) =>
  apiRequest<PendingConfirmation[]>(`/api/v1/confirmations?conversation_id=${enc(conversationId)}`);
export const decideConfirmation = (id: string, confirm: boolean) =>
  apiRequest<ConfirmationOutcome>(`/api/v1/confirmations/${enc(id)}`, {
    method: "POST",
    body: { confirm },
  });

// --- Messaging and notifications ----------------------------------------------------

export const messagingConfig = () => apiRequest<MessagingConfig>("/api/v1/messaging/config");
export const listChannels = () => apiRequest<ChannelIdentity[]>("/api/v1/channels");
export const startWhatsAppLink = () =>
  apiRequest<LinkStarted>("/api/v1/channels/whatsapp/link", { method: "POST" });
export const approveChannel = (id: string) =>
  apiRequest<ChannelIdentity>(`/api/v1/channels/${enc(id)}/approve`, { method: "POST" });
export const unlinkChannel = (id: string) =>
  apiRequest<undefined>(`/api/v1/channels/${enc(id)}`, { method: "DELETE" });
export const subscribePush = (subscription: {
  endpoint: string;
  keys: { p256dh: string; auth: string };
  device_label?: string;
}) =>
  apiRequest<{ id: string }>("/api/v1/push/subscriptions", { method: "POST", body: subscription });
export const unsubscribePush = (id: string) =>
  apiRequest<undefined>(`/api/v1/push/subscriptions/${enc(id)}`, { method: "DELETE" });
export const sendTestNotification = () =>
  apiRequest<TestDelivery>("/api/v1/notifications/test", { method: "POST" });

// --- Reminders and the morning briefing ---------------------------------------------

export const listReminders = () => apiRequest<ReminderItem[]>("/api/v1/reminders");
export const createReminder = (reminder: {
  text: string;
  remind_at: string;
  repeat: Repeat;
  for_membership_id?: string;
}) => apiRequest<ReminderItem>("/api/v1/reminders", { method: "POST", body: reminder });
export const cancelReminder = (id: string) =>
  apiRequest<undefined>(`/api/v1/reminders/${enc(id)}`, { method: "DELETE" });
export const getBriefing = () => apiRequest<BriefingSetting>("/api/v1/briefing");
export const setBriefing = (setting: { enabled: boolean; at: string }) =>
  apiRequest<BriefingSetting>("/api/v1/briefing", { method: "PUT", body: setting });

// --- MCP servers ------------------------------------------------------------------------

export const listMcpServers = () => apiRequest<McpServerItem[]>("/api/v1/mcp/servers");
export const listMcpPlatform = () =>
  apiRequest<{ key: string; name: string }[]>("/api/v1/mcp/platform");
export const addMcpRemote = (server: { name: string; url: string; token?: string }) =>
  apiRequest<McpServerItem>("/api/v1/mcp/servers", { method: "POST", body: server });
export const addMcpPlatform = (key: string) =>
  apiRequest<McpServerItem>("/api/v1/mcp/servers/platform", { method: "POST", body: { key } });
export const refreshMcpServer = (id: string) =>
  apiRequest<McpServerItem>(`/api/v1/mcp/servers/${enc(id)}/refresh`, { method: "POST" });
export const setMcpTool = (serverId: string, toolId: string, enabled: boolean, readOnly: boolean) =>
  apiRequest<McpToolItem>(`/api/v1/mcp/servers/${enc(serverId)}/tools/${enc(toolId)}`, {
    method: "PUT",
    body: { enabled, read_only: readOnly },
  });
export const removeMcpServer = (id: string) =>
  apiRequest<undefined>(`/api/v1/mcp/servers/${enc(id)}`, { method: "DELETE" });

// --- Voice ------------------------------------------------------------------------------

export const voiceConfig = () =>
  apiRequest<{ listen: boolean; speak: boolean }>("/api/v1/voice/config");
export const sendVoice = (audio: Blob, conversationId: string | null) =>
  apiPostForm<ChatResponse & { transcript: string }>("/api/v1/chat/voice", (form) => {
    form.append("audio", audio, "recording.webm");
    if (conversationId) form.append("conversation_id", conversationId);
  });
export const speakMessage = (messageId: string) =>
  apiPostForBlob("/api/v1/speech", { message_id: messageId });

// --- AI settings ----------------------------------------------------------------------

export const getAiSettings = () => apiRequest<AiSettings>("/api/v1/ai/settings");
export const setAiSettings = (cloudAi: CloudPolicy) =>
  apiRequest<AiSettings>("/api/v1/ai/settings", { method: "PUT", body: { cloud_ai: cloudAi } });
// The family's own cloud AI key (one provider at a time). Omit apiKey to keep the key.
export const setAiKey = (provider: string, model: string, apiKey?: string) =>
  apiRequest<AiSettings>("/api/v1/ai/key", {
    method: "PUT",
    body: apiKey ? { provider, model, api_key: apiKey } : { provider, model },
  });
export const removeAiKey = () => apiRequest<undefined>("/api/v1/ai/key", { method: "DELETE" });

// Personal access tokens, for using Jarvis's tools from another AI app (MCP).
export const listAccessTokens = () => apiRequest<AccessTokenItem[]>("/api/v1/access-tokens");
export const createAccessToken = (name: string, days: number | null) =>
  apiRequest<CreatedAccessToken>("/api/v1/access-tokens", { method: "POST", body: { name, days } });
export const revokeAccessToken = (id: string) =>
  apiRequest<undefined>(`/api/v1/access-tokens/${enc(id)}`, { method: "DELETE" });

// The family's spoken-reply voice and speed.
export const getVoiceSettings = () => apiRequest<VoiceSettings>("/api/v1/voice/settings");
export const setVoiceSettings = (voice: string, speed: number) =>
  apiRequest<VoiceSettings>("/api/v1/voice/settings", { method: "PUT", body: { voice, speed } });
export const previewVoice = (voice: string, speed: number) =>
  apiPostForBlob("/api/v1/voice/preview", { voice, speed });

// The calendars Jarvis can add your events to, and which one it uses by default.
export const writableCalendars = () => apiRequest<WritableCalendar[]>("/api/v1/calendar/writable");
export const setDefaultCalendar = (key: string) =>
  apiRequest<WritableCalendar[]>("/api/v1/calendar/default", { method: "PUT", body: { key } });

// The family inbox: suggestions found in the family mailbox, for parents to review.
// The family's week plan (lifts and dinners; changed in chat).
const weekQuery = (weekOf?: string) => (weekOf ? `?week_of=${enc(weekOf)}` : "");
export const weekPlan = (weekOf?: string) =>
  apiRequest<WeekPlan>(`/api/v1/plan/week${weekQuery(weekOf)}`);
export const weekPlanPicture = (weekOf?: string) =>
  apiDownload(`/api/v1/plan/week.png${weekQuery(weekOf)}`);
export const shareWeekPlan = (weekOf?: string) =>
  apiRequest<{ posted_to: string }>("/api/v1/plan/week/share", {
    method: "POST",
    body: { week_of: weekOf ?? null },
  });
// Summary cards for the family's documents (Knowledge > Documents).
export const documentCards = () =>
  apiRequest<{ cards: DocumentCard[]; can_change: boolean }>("/api/v1/documents/cards");
export const saveDocumentCard = (
  id: string,
  body: Omit<
    DocumentCard,
    "id" | "stored_object_id" | "filename" | "status" | "previous" | "has_reminder" | "confirmed_at"
  > & {
    confirm: boolean;
  },
) => apiRequest<DocumentCard>(`/api/v1/documents/cards/${enc(id)}`, { method: "PUT", body });
export const dismissDocumentCard = (id: string) =>
  apiRequest<DocumentCard>(`/api/v1/documents/cards/${enc(id)}/dismiss`, { method: "POST" });
export const rereadDocumentCard = (id: string) =>
  apiRequest<undefined>(`/api/v1/documents/cards/${enc(id)}/reread`, { method: "POST" });

// The family's file share, mirrored into the "File share" vault.
export const fileShare = () => apiRequest<FileShareStatus>("/api/v1/files/share");
export const setFileShare = (path: string) =>
  apiRequest<FileShareStatus>("/api/v1/files/share", { method: "PUT", body: { path } });
export const syncFileShare = () =>
  apiRequest<FileShareStatus>("/api/v1/files/share/sync", { method: "POST" });
export const removeFileShare = () =>
  apiRequest<undefined>("/api/v1/files/share", { method: "DELETE" });
export const linkDomains = () => apiRequest<{ domains: string[] }>("/api/v1/inbox/links");
export const setLinkDomains = (domains: string[]) =>
  apiRequest<{ domains: string[] }>("/api/v1/inbox/links", { method: "PUT", body: { domains } });
export const familyProfile = () => apiRequest<FamilyProfile>("/api/v1/inbox/profile");
export const setFamilyProfile = (body: FamilyProfile) =>
  apiRequest<FamilyProfile>("/api/v1/inbox/profile", { method: "PUT", body });
export const inboxSources = () => apiRequest<InboxSource[]>("/api/v1/inbox/sources");
export const setInboxSource = (connectionId: string, enabled: boolean) =>
  apiRequest<InboxSource[]>(`/api/v1/inbox/sources/${enc(connectionId)}`, {
    method: "PUT",
    body: { enabled },
  });
export const scanInbox = (connectionId: string) =>
  apiRequest<{ read: number; suggested: number }>(
    `/api/v1/inbox/sources/${enc(connectionId)}/scan`,
    { method: "POST" },
  );
export const inboxItems = (status: InboxItem["status"] = "suggested") =>
  apiRequest<InboxItem[]>(`/api/v1/inbox/items?status=${status}`);
export const acceptInboxItem = (id: string, as: "task" | "event", assigneeMembershipId?: string) =>
  apiRequest<InboxItem>(`/api/v1/inbox/items/${enc(id)}/accept`, {
    method: "POST",
    body: { as, ...(assigneeMembershipId ? { assignee_membership_id: assigneeMembershipId } : {}) },
  });
export const dismissInboxItem = (id: string) =>
  apiRequest<InboxItem>(`/api/v1/inbox/items/${enc(id)}/dismiss`, { method: "POST" });
export const restoreInboxItem = (id: string) =>
  apiRequest<InboxItem>(`/api/v1/inbox/items/${enc(id)}/restore`, { method: "POST" });

// The family's own Microsoft/Google app registrations (owners and admins).
export const signInApps = () => apiRequest<SignInApp[]>("/api/v1/integrations/apps");
export const setSignInApp = (provider: SignInApp["provider"], clientId: string, secret?: string) =>
  apiRequest<SignInApp>(`/api/v1/integrations/apps/${provider}`, {
    method: "PUT",
    body: secret ? { client_id: clientId, client_secret: secret } : { client_id: clientId },
  });
export const removeSignInApp = (provider: SignInApp["provider"]) =>
  apiRequest<undefined>(`/api/v1/integrations/apps/${provider}`, { method: "DELETE" });
export const inboxEmail = (id: string) =>
  apiRequest<InboxEmail>(`/api/v1/inbox/items/${enc(id)}/email`);

// The family's own Jarvis WhatsApp number (Connections page).
export const whatsappSetup = () => apiRequest<WhatsAppSetup>("/api/v1/whatsapp/setup");
export const saveWhatsappSetup = (number: string, enabled: boolean) =>
  apiRequest<WhatsAppSetup>("/api/v1/whatsapp/setup", {
    method: "PUT",
    body: { number, enabled },
  });
export const relinkWhatsapp = () =>
  apiRequest<WhatsAppSetup>("/api/v1/whatsapp/setup/relink", { method: "POST" });
export const removeWhatsappSetup = () =>
  apiRequest<undefined>("/api/v1/whatsapp/setup", { method: "DELETE" });

/** A screen in the house (the kitchen wall), signed in as the family. */
export interface HouseScreen {
  id: string;
  name: string;
  added_by: string;
  created_at: string;
  last_seen_at: string | null;
}
export const listScreens = () => apiRequest<HouseScreen[]>("/api/v1/screens");
export const addScreen = (code: string, name: string) =>
  apiRequest<HouseScreen>("/api/v1/screens", { method: "POST", body: { code, name } });
export const removeScreen = (id: string) =>
  apiRequest<undefined>(`/api/v1/screens/${enc(id)}`, { method: "DELETE" });

/** The screen collects its sign-in once a grown-up has approved its code. A code that
 * has expired (or was already used) throws ScreenSignedOut: show a new one. */
export async function claimScreen(secret: string): Promise<"waiting" | "ready"> {
  let claimed: { status: "waiting" | "ready"; access_token: string | null };
  try {
    claimed = await apiRequest("/api/v1/screens/pairings/claim", {
      method: "POST",
      body: { secret },
      noRetry: true,
    });
  } catch (err) {
    if (err instanceof ApiError && (err.status === 404 || err.status === 410)) {
      throw new ScreenSignedOut();
    }
    throw err;
  }
  if (claimed.status === "ready" && claimed.access_token) setAccessToken(claimed.access_token);
  return claimed.status;
}

/** The kitchen board: this week and next, and the family's shared jobs. */
export interface BoardJob {
  id: string;
  title: string;
  done: boolean;
  people: string[];
  due_at: string | null;
  can_tick: boolean;
}
export interface Board {
  family_name: string;
  timezone: string;
  week: WeekPlan;
  next_week: WeekPlan;
  jobs: BoardJob[];
}
export const board = () => apiRequest<Board>("/api/v1/board");
