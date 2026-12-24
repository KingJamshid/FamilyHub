# ADR 0006: Built-in core integrations, MCP for plug-ins and Home Assistant

- **Status:** Accepted (2026-12-24). Full rules are in BUILD_SPEC §72.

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
