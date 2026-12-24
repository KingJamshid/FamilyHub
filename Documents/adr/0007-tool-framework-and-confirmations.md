# ADR 0007: One tool framework, with confirmations owned by the server

- **Status:** Accepted (2026-12-24). Implemented in Phase 4a. Full rules are in BUILD_SPEC §21-22 and §54.

## Context

From Phase 4, Jarvis acts on things: it searches the web, reads calendars and email, and
can send email or change events. The model chooses which tool to call, and the model can be
manipulated by text it reads (a web page, an email, a calendar entry). Permissions, child
rules and "are you sure?" checks must therefore never depend on the model's behaviour.

## Decision

- **Every tool is a `ToolDefinition`** (`backend/app/tools/base.py`). Each definition declares:
  - a strict argument model (unknown fields are rejected)
  - the permissions it needs, its risk level and the tenant types it applies to
  - an `available` check (for example, "a Microsoft account is connected")
  - `requires_confirmation` and `child_requires_approval`

  A high-risk tool without `requires_confirmation` fails at import.
- **The model only sees tools the member could use right now** (`ToolRegistry.available_for`).
  The executor still re-checks everything on every call, because a model can name a tool
  it wasn't offered.
- **Confirmations are server-side records** (`tool_confirmations`):
  - Each record stores the exact arguments and their hash, and expires after 15 minutes.
  - Only the member who asked can see or decide it (RLS).
  - It can be used once.
  - Permissions are re-checked when the member presses Confirm.

  The model has no way to confirm. A `confirmed: true` argument is rejected as invalid.
- **Children:** a tool marked `child_requires_approval` needs a guardian's approval for that
  exact action (the Phase 2 approvals system) before it runs or can be confirmed.
- **Everything is recorded:**
  - Every call, including refused and invalid ones, goes in `tool_executions` (append-only, arguments hashed) and the audit log.
  - Results go back to the model inside `<untrusted_content>`.
  - Results are capped at 6000 characters.
  - At most 3 tool rounds and 3 calls per round.
- **Credentials** are sealed with Fernet and bound to their tenant and connection, so a
  ciphertext copied to another row or tenant won't decrypt.
- **Outbound fetches** (web pages, calendar feeds) are restricted to public addresses on
  ports 80 and 443, and every redirect is re-checked.

## Risk levels in use

| Tool | Risk | Confirmation |
| --- | --- | --- |
| web.search, web.fetch, calendar.list, email.search, email.read | Low | No |
| calendar.create, email.draft | Medium | No (reversible, the member's own account) |
| calendar.update, calendar.delete, email.send | High | Always; children also need a guardian |

## Consequences

- New integrations (IMAP, Google Calendar, CalDAV, MCP tools in Phase 4b) plug into the same
  executor and inherit the same checks.
- The chat UI lists pending confirmations from the server (`GET /api/v1/confirmations`), so
  they survive a page reload and can't be faked by a streamed message.
- Residual risk: DNS rebinding between the address check and the connection. Mitigated by the
  short request window and response caps. Pinning the resolved address is a later hardening step.
