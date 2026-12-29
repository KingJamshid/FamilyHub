// Shapes returned by the Jarvis API (backend/app/api/schemas.py).

export interface ApiErrorBody {
  error: { code: string; message: string; details?: unknown };
}

export interface User {
  id: string;
  email: string | null;
  username: string | null;
  display_name: string;
  timezone: string;
  locale: string;
  /** Light or dark: the person's own choice ("system" follows the device). */
  appearance: "system" | "light" | "dark";
}

export interface Membership {
  membership_id: string;
  tenant_id: string;
  tenant_name: string;
  tenant_type: TenantType;
  role_key: string;
  role_name: string;
}

export interface Me {
  user: User;
  memberships: Membership[];
  active_tenant_id: string | null;
}

export type TenantType = "family" | "individual" | "couple" | "business";

export interface Tenant {
  id: string;
  name: string;
  slug: string;
  tenant_type: TenantType;
  timezone: string;
  locale: string;
  currency: string;
  assistant_name: string;
}

export interface Member {
  membership_id: string;
  user_id: string;
  display_name: string;
  email: string | null;
  role_id: string;
  role_key: string;
  role_name: string;
  is_owner: boolean;
  is_child: boolean;
  status: string;
  is_me: boolean;
}

export interface Role {
  id: string;
  key: string;
  display_name: string;
  description: string;
  is_system: boolean;
  is_owner: boolean;
  is_child: boolean;
  permissions: string[];
}

export interface Vault {
  id: string;
  name: string;
  vault_type: "personal" | "tenant" | "shared" | "folder";
  visibility: string;
  is_mine: boolean;
  can_write: boolean;
  owner_name: string | null;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface MyMembership {
  membership_id: string;
  tenant_id: string;
  tenant_type: TenantType;
  role_key: string;
  is_owner: boolean;
  is_child: boolean;
  /** A screen in the house ("Kitchen"): opens on the board, and has no tasks of its own. */
  is_screen: boolean;
  permissions: string[];
  guardian_of: string[];
}

export interface Invitation {
  id: string;
  email: string;
  role_id: string;
  expires_at: string;
  created_at: string;
}

export interface InvitationPreview {
  tenant_name: string;
  tenant_type: TenantType;
  role_name: string;
  is_child_role: boolean;
  invited_by: string;
  email: string;
}

export interface Child {
  membership_id: string;
  user_id: string;
  display_name: string;
  username: string;
}

export interface PairingCode {
  code: string;
  pair_url: string;
  expires_at: string;
}

export interface Device {
  session_id: string;
  device_name: string;
  created_at: string;
  last_seen_at: string;
}

export interface Guardian {
  id: string;
  guardian_membership_id: string;
  child_membership_id: string;
  created_at: string;
}

export interface TaskList {
  id: string;
  name: string;
  category: "personal" | "family" | "shared" | "team" | "project";
  visibility: string;
  owner_membership_id: string | null;
  owner_name: string | null;
  can_write: boolean;
  color: string | null;
  icon: string | null;
}

export type TaskStatus =
  | "inbox"
  | "not_started"
  | "in_progress"
  | "waiting"
  | "needs_review"
  | "completed"
  | "cancelled"
  | "archived";

export interface Task {
  id: string;
  task_list_id: string;
  list_name: string;
  title: string;
  description: string;
  status: TaskStatus;
  priority: "low" | "normal" | "high" | "urgent";
  created_by_membership_id: string;
  assignee_membership_id: string | null;
  assignee_name: string | null;
  /** Everyone it's for, main person first. */
  assignees: { membership_id: string; name: string }[];
  due_at: string | null;
  starts_at: string | null;
  completed_at: string | null;
  recurrence_rule: string | null;
  requires_review: boolean;
  reviewed_at: string | null;
  source: string;
  parent_task_id: string | null;
  /** The Inbox suggestion it came from, if any. */
  inbox_item_id: string | null;
  inbox_source: "email" | "whatsapp" | null;
  can_edit: boolean;
  can_change_status: boolean;
  can_review: boolean;
}

export interface TaskEvent {
  id: string;
  event_type: string;
  from_status: string | null;
  to_status: string | null;
  note: string | null;
  membership_id: string;
  member_name: string;
  created_at: string;
}

export interface Approval {
  id: string;
  requested_by_membership_id: string;
  action_type: string;
  summary: string;
  status: "pending" | "approved" | "rejected" | "consumed";
  decided_by_membership_id: string | null;
  decided_at: string | null;
  expires_at: string;
  created_at: string;
}

export interface StoredObject {
  id: string;
  vault_id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  classification: string;
  created_at: string;
}

export interface Conversation {
  id: string;
  title: string;
  channel: string;
  created_at: string;
  updated_at: string;
}

export interface ChatSource {
  kind: "memory" | "fact" | "document" | "tool" | "calendar";
  id: string;
  label: string;
  scope: string;
}

export interface ChatMessageRecord {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: "complete" | "streaming" | "cancelled" | "error";
  model: string | null;
  routing_reason: string | null;
  sources: ChatSource[];
  created_at: string;
}

export interface MemoryItem {
  id: string;
  content: string;
  memory_type: string;
  scope: "personal" | "family";
  owner_name: string | null;
  importance: number;
  confidence: number;
  source: string;
  status: string;
  is_authoritative: boolean;
  has_embedding: boolean;
  can_edit: boolean;
  source_conversation_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface FactItem {
  id: string;
  subject: string;
  attribute: string;
  value: string;
  value_date: string | null;
  scope: "personal" | "family";
  can_edit: boolean;
  updated_at: string;
}

export interface Connection {
  id: string;
  kind: "ical" | "microsoft" | "caldav" | "imap" | "google";
  display_name: string;
  status: "pending" | "active" | "error" | "revoked";
  last_error: string | null;
  last_synced_at: string | null;
  details: { host?: string; account?: string; calendars?: string[] };
  can_manage: boolean;
}

export interface AccountChoice {
  id: string;
  name: string;
  kind: Connection["kind"];
}

/** The family's email account and calendar account (one of each). */
export interface FamilyAccounts {
  email: AccountChoice | null;
  calendar: AccountChoice | null;
  calendar_options: AccountChoice[];
  calendars: { key: string; name: string; included: boolean }[];
  can_manage: boolean;
}

export interface IntegrationAvailability {
  microsoft: boolean;
  google: boolean;
  web_search: boolean;
  encryption: boolean;
}

export interface PendingConfirmation {
  id: string;
  tool: string;
  summary: string;
  conversation_id: string | null;
  expires_at: string;
}

export interface ConfirmationOutcome {
  status: string;
  tool: string;
  message: string;
}

export interface MessagingConfig {
  // This family's own Jarvis number (set up on the Connections page), if any.
  whatsapp: { number: string | null; running: boolean };
  push_public_key: string | null;
  email: boolean;
  paid_messages_allowed: boolean;
}

export interface ChannelIdentity {
  id: string;
  channel: "whatsapp" | "telegram";
  status: "pending" | "awaiting_approval" | "active";
  address: string | null; // masked, e.g. "+44 •••• 0222"
  verified_at: string | null;
  link_expires_at: string | null;
}

export interface LinkStarted {
  identity: ChannelIdentity;
  code: string;
  message: string;
  number: string | null;
  link_url: string | null;
}

export interface TestDelivery {
  status: "sent" | "failed" | "no_free_channel";
  channel: string | null;
  attempts: string[];
}

export type Repeat = "none" | "daily" | "weekdays" | "weekly" | "monthly";

export interface ReminderItem {
  id: string;
  kind: "reminder" | "task" | "briefing";
  text: string | null;
  remind_at: string;
  repeat: Repeat;
  for_name: string;
  set_by_name: string;
  mine: boolean;
}

export interface BriefingSetting {
  enabled: boolean;
  at: string; // "HH:MM:SS"
}

export interface McpToolItem {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  read_only: boolean;
  missing: boolean;
}

export interface McpServerItem {
  id: string;
  name: string;
  kind: "platform" | "remote";
  url: string | null;
  status: "active" | "error";
  last_error: string | null;
  refreshed_at: string | null;
  tools: McpToolItem[];
}

export interface ChatResponse {
  conversation_id: string;
  message: ChatMessageRecord;
}

export type CloudPolicy = "off" | "general" | "all";

export interface AiSettings {
  cloud_allowed: boolean; // the server's switch
  providers: {
    id: string;
    label: string;
    console: string;
    models: { id: string; label: string }[];
  }[];
  provider: string | null;
  key_set: boolean;
  key_hint: string | null;
  model: string | null;
  cloud_ai: CloudPolicy;
  can_change: boolean;
}

export interface AccessTokenItem {
  id: string;
  name: string;
  hint: string;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
}

export interface CreatedAccessToken extends AccessTokenItem {
  token: string;
}

export interface VoiceSettings {
  available: boolean;
  voices: { id: string; label: string }[];
  voice: string | null;
  speed: number;
  min_speed: number;
  max_speed: number;
  can_change: boolean;
}

export interface WritableCalendar {
  key: string;
  name: string;
  account: string;
  is_default: boolean;
}

export interface WeekPlanEvent {
  title: string;
  start: string;
  end: string;
  all_day: boolean;
  location: string;
}

/** The family's week: who's where (from the calendar), lifts and dinners. */
export interface WeekPlan {
  week_start: string;
  days: string[];
  people: string[];
  cells: { person: string; day: string; events: WeekPlanEvent[] }[];
  lifts: {
    day: string;
    kind: "drop-off" | "pick-up";
    person: string;
    driver: string;
    time: string;
    place: string;
    note: string;
  }[];
  meals: { day: string; dinner: string; cook: string; note: string }[];
  notes: string;
  calendar_connected: boolean;
  problems: string[];
  can_change: boolean;
  family_group: string | null;
}

/** A document's key details, drafted by Jarvis and checked by a parent. */
export interface DocumentCard {
  id: string;
  stored_object_id: string;
  filename: string;
  status: "suggested" | "confirmed" | "dismissed";
  kind:
    | "insurance"
    | "mot"
    | "service"
    | "warranty"
    | "rental"
    | "tenancy"
    | "membership"
    | "subscription"
    | "licence"
    | "passport"
    | "school"
    | "medical"
    | "finance"
    | "utility"
    | "other";
  title: string;
  provider: string;
  reference: string;
  start_date: string | null;
  end_date: string | null;
  end_label: "renews" | "expires" | "due" | "ends";
  summary: string;
  details: { label: string; value: string }[];
  previous: Record<string, unknown> | null;
  has_reminder: boolean;
  confirmed_at: string | null;
}

/** The family's file share (Settings > Connections). */
export interface FileShareStatus {
  share: {
    path: string;
    enabled: boolean;
    file_count: number;
    skipped_count: number;
    last_synced_at: string | null;
    last_error: string | null;
    vault_id: string;
  } | null;
  can_manage: boolean;
}

/** What the family is like, for Inbox relevance. */
export interface FamilyProfile {
  people: { name: string; about: string }[];
  notes: string;
}

export interface InboxSource {
  connection_id: string;
  name: string;
  enabled: boolean;
  scanned_at: string | null;
  connected_by: string;
  mine: boolean; // only the parent who connected it switches scanning on or off
  last_error: string | null;
}

export interface InboxItem {
  id: string;
  source: "email" | "whatsapp";
  kind: "task" | "event" | "payment" | "form" | "reply" | "info";
  title: string;
  details: string;
  due_on: string | null;
  starts_at: string | null;
  ends_at: string | null;
  all_day: boolean;
  location: string;
  concerns: string;
  sender: string;
  subject: string;
  received_at: string | null;
  link: string | null;
  status: "suggested" | "accepted" | "dismissed";
  result: string | null;
}

export interface SignInApp {
  provider: "microsoft" | "google";
  ready: boolean;
  source: "family" | "server" | null;
  client_id: string | null;
  redirect_uri: string;
  can_change: boolean;
}

export interface InboxEmail {
  subject: string;
  sender: string;
  to: string;
  received_at: string | null;
  body: string;
  has_attachments: boolean;
  link: string | null;
}

export interface WhatsAppSetup {
  number: string | null;
  enabled: boolean;
  state: string;
  qr: string | null;
  error: string | null;
  can_change: boolean;
}
