# ADR 0006: Built-in core integrations, MCP for plug-ins and Home Assistant

- **Status:** Accepted (2026-12-24). MCP client implemented in Phase 4b.4. Full rules are in BUILD_SPEC §72.

## Context

We considered connecting Jarvis to email, calendars and WhatsApp through MCP servers.
MCP is a standard way to give an AI a set of tools. It isn't a requirement: Jarvis is
itself the application, with its own tool registry.

## Decision

- **Built-in** for core sources: email (Microsoft Graph, IMAP/SMTP), calendars (iCal
  subscriptions, Microsoft, Google), WhatsApp, web search, reminders.
- **MCP client as a plug-in mechanism** (Phase 4b). Owner-added servers, with tools
  disabled until enabled, then subject to the same permissions, approvals, audit and
  untrusted-content handling.
- **Home Assistant via its official MCP server** (Phase 5), with Jarvis's own device
  risk classes, a children's allowlist and audit. Its event API is used for alerts.
- **Jarvis as an MCP server** is deferred until per-user OAuth exists.

## Why built-in for the core

| Need | Built-in | Typical MCP server |
| --- | --- | --- |
| Per-family accounts and isolation | Jarvis-managed encrypted credentials | Usually single-account; one process per family or trust in a third party |
| Exact risk per action (draft versus send) | Defined by Jarvis | Self-described by the server |
| Inbound messages (WhatsApp) | A channel | Not supported (MCP is tool calls) |
| Background sync and proactive work | Direct | Built around in-conversation tool calls |
| Testing and audit | Our code | Third-party code with mailbox access |

## Consequences

- Phase 4 includes our own email and calendar adapters, including iCal and IMAP.
- The tool interface uses MCP-compatible definitions, so MCP tools slot in later.
- Home Assistant needs no custom device API wrapper, only the safety layer and event
  listener.

## Implementation notes (Phase 4b.4)

- **Platform servers** (local programs, or URLs the operator trusts) are listed only in
  `MCP_SERVERS_FILE`. A family owner can switch one on but can't define one, because a local
  program runs with the server's own rights.
- **Remote servers** are `https://` URLs that a family owner adds. They are held to the
  public-address rule when added and again before every call, redirects are not followed,
  and tokens are sealed per tenant and server.
- **Tools:** each discovered tool starts off. When on, it needs `mcp.use` (never given to
  children), its arguments are validated against the server's JSON Schema, and it runs
  only after the member confirms, unless the owner marked it read-only. A server's own
  read-only hint is shown, not trusted.
- **Isolation:** tools are looked up per request from the tenant's own rows (FORCE RLS), so
  one family's tools are never offered to, or callable by, another.

## Implementation notes (Phase 5.4): Jarvis as an MCP server

- **Endpoint:** stateless streamable HTTP at `/mcp`, authenticated by a personal access
  token on every request before the MCP layer sees it. Session cookies and JWTs are not
  accepted there.
- **Tokens** belong to one membership (`jv_<user id>_<secret>`, 90 days by default). Only
  a SHA-256 hash and the last six characters are stored. The user id lets the lookup run
  under that user's own RLS context (a SELECT-only policy over their own memberships), so
  no RLS bypass or SECURITY DEFINER function is needed. The membership and tenant are
  re-validated on every call; revoking takes effect immediately. Children can't create
  tokens, and a child membership's token is refused.
- **Tools:** only those that never need a confirmation or a guardian's approval, since an
  MCP client can't press Confirm. Tools from the family's own MCP servers are not
  re-exported. Calls go through the normal executor (permissions, validation, timeouts,
  `tool_executions` records).
