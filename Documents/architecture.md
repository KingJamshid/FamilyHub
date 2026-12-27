# Jarvis architecture

This document records how [BUILD_SPEC.md](BUILD_SPEC.md) is being implemented. Where the
spec contradicts itself, the resolutions are listed at the end. Sections 67 and 68 of the spec take
precedence over earlier sections.

## Runtime topology (local development)

```
Browser ──► Vite dev server :5173 ──(proxy /api, /health, /ready)──► FastAPI :8000
                                                                       │
                                                     ┌─────────────────┼──────────────┐
                                                     ▼                                ▼
                                          PostgreSQL :5432 (native)           Ollama :11434
                                          localhost only                      (Phase 3, optional)
```

Everything listens on loopback only. PostgreSQL and Ollama are never exposed publicly.

## Database roles

| Role           | Used by                 | Attributes                                         |
| -------------- | ----------------------- | -------------------------------------------------- |
| `postgres`     | one-off bootstrap only  | superuser; never used by the application           |
| `jarvis_owner` | Alembic migrations      | owns the schema; NOSUPERUSER, NOBYPASSRLS          |
| `jarvis_app`   | API and workers         | NOSUPERUSER, NOBYPASSRLS, no DDL, explicit grants  |

Migrations grant table privileges to `jarvis_app` explicitly. There are no default privileges.
Tenant-owned tables use `FORCE ROW LEVEL SECURITY`, so policies apply even to the owner role.
The startup diagnostics refuse to report the database role as healthy if `jarvis_app` can
bypass RLS.

## Backend layering

```
api/routes      HTTP adapters only: parse, call a service, shape the response
   │            (dependencies.py: one transaction per request, user, tenant context)
   │
services        business rules and permission checks; every function takes an
   │            immutable TenantContext. SQL lives here and goes through the central
   │            policy clauses in tenancy/policies.py (there is no separate repository
   │            layer yet; add one when a module's queries grow)
   │
database        entities, engine, per-transaction RLS context (database/session.py)
```

Key modules:

| Module | Responsibility |
| --- | --- |
| `auth/` | Passwords (Argon2id), tokens, sign-in/refresh/logout, tenant switch |
| `tenancy/context.py` | `UserContext` / `TenantContext`, resolved and re-validated per request |
| `tenancy/catalogue.py` | Permission keys and role templates (seeded by migration) |
| `tenancy/policies.py` | The single SQL definition of who can read/write a vault |
| `tenancy/service.py` | Provisioning, members, roles, guardians, escalation rules |
| `vault/` | Vaults, uploads/downloads, tenant-prefixed object storage |
| `audit/` | Append-only audit trail; denials recorded out-of-band |
| `scheduler/jobs.py` | Job envelope; re-validates the initiator before running |
| `tenancy/onboarding.py` | Invitations, guardian-created child accounts, device pairing, PINs ([ADR 0005](adr/0005-child-onboarding-and-device-pairing.md)) |
| `tasks/` | Task lists, tasks, review workflow, DST-safe recurrence |
| `approvals/` | Guardian approvals bound to one exact action (used by Phase 4 tools) |
| `models/` | Provider-neutral LLM/embedding interfaces, Ollama provider, fakes, model router |
| `memory/` | Memories and facts (scoped), permission-filtered retrieval |
| `agent/prompts.py` | Prompt assembly with trust boundaries (policy, context, untrusted content) |
| `conversations/` | Conversation storage and the chat turn shared by every channel |
| `api/websocket.py` | Streaming chat; first-message auth, origin check, per-message re-validation |
| `vault/ingestion.py`, `scheduler/worker.py` | Background document indexing |
| `tools/` | Tool definitions, registry and executor: permissions, confirmations, child approvals, audit ([ADR 0007](adr/0007-tool-framework-and-confirmations.md)) |
| `integrations/` | Encrypted credentials (`secrets.py`), iCal feeds, Microsoft sign-in and Graph client, connection management |
| `api/routes/confirmations.py` | Pending actions and the member's Confirm/Cancel |
| `reminders/` | Reminders, repeats and the morning briefing; each is a job that runs as whoever set it and delivers on a free channel |
| `messaging/` | Channel interface and paid-message block, number linking, inbound handling, web push, email, free delivery ([ADR 0008](adr/0008-whatsapp-connection-and-free-delivery.md)) |

- There are no module-level engines or sessions. The engine and storage are created in the app
  lifespan and stored on `app.state`.
- Each request uses one transaction, committed before the response is sent
  (FastAPI `Depends(scope="function")`).
- Errors are structured (`{"error": {"code", "message"}}`). Internals are logged, never returned.
  A resource the caller cannot access returns 404, the same as one that does not exist.
  403 is used only for actions on resources the caller can already see.
- Logs are JSON via structlog. A `request_id` is bound per request, and secret-looking keys are
  redacted.

## Tenant isolation design (implemented in Phase 1)

1. Verify the access token (user and session only) and load the session row, which holds the
   server-side active tenant (see [ADR 0003](adr/0003-authentication-and-sessions.md)).
2. Per request, open one transaction and `set_config('app.user_id', ..., true)`.
3. Re-validate the active membership in the database on every request.
4. Set `app.tenant_id` and `app.membership_id`, then build a frozen `TenantContext`.
5. RLS policies compare `tenant_id` with `app_current_tenant()`. If no context is set, the
   function returns NULL and no rows match (fail closed). Personal vaults also have
   user-level policies (owner, explicit guardian, or explicit share).
6. Settings are transaction-local (`is_local => true`), so PostgreSQL discards them at
   COMMIT/ROLLBACK. A test reuses a single pooled connection to prove nothing leaks.
7. Composite foreign keys `(tenant_id, parent_id)` stop a row from referencing another tenant's
   parent row.
8. Request models forbid unknown fields, and none of them accepts `tenant_id`.
9. Task lists, tasks, history and approvals follow the same pattern as vaults: RLS hides
   personal and child lists in the database itself, and the central policy clauses add
   permission rules on top.
10. AI context is built only from permission-filtered queries (memories, facts, document
    chunks), so the model never sees data the person couldn't see themselves. Tests
    assert on the exact prompt a fake model receives.
11. Guard tests fail CI if any table is unclassified, if a tenant table lacks forced RLS or a
   policy, if the app role gains dangerous privileges, or if any API route isn't covered by
   the automated cross-tenant sweep.

See [ADR 0002](adr/0002-tenant-isolation.md).

## Testing layers

| Layer | What it proves | Where |
| --- | --- | --- |
| Unit | Settings, logging redaction, recurrence maths | `backend/tests/*.py` |
| Integration (real PostgreSQL) | RLS guards, auth attacks, escalation rules, per-actor access matrices, cross-tenant sweep of every route, §68.15 acceptance scenarios | `backend/tests/integration/` |
| Frontend unit | API client (token refresh), routing and guards | `frontend/src/**/*.test.ts(x)` |
| Browser (Playwright) | The real app in Chromium: parent/child chore journey, chat and memory, connections page, no blank pages | `frontend/e2e/` (CI job `e2e`) |

## Spec conflict resolutions

| Conflict | Resolution |
| --- | --- |
| §6 roles vs §68.4 roles | §68.4: `owner`, `parent_guardian`, `adult_member`, `child_member`, `guest`, plus business templates |
| Tenant type `organisation` vs `business` | `family`, `individual`, `couple`, `business` (extensible lookup) |
| §50/§51 phases vs §68.14 | §68.14 phases 0–5 |
| §7 vault access levels vs §68.4 visibility | Both: vault membership `read/write/admin`, plus a per-resource `visibility` |
| §4/§39 Docker Compose | Native Windows services instead (developer decision; see [ADR 0001](adr/0001-native-windows-development.md)) |
| §30 DPAPI vs §68.7 central secrets | `KeyProvider` abstraction: env var in dev, KMS/secret manager in production (Phase 4) |
| "Jev" fast model | Generic configurable "fast model" slot in the router |
| Integrations not in the spec; MCP usage | Built-in core integrations incl. iCal and IMAP; MCP as plug-ins and for Home Assistant (BUILD_SPEC §72, [ADR 0006](adr/0006-integrations-and-mcp.md)) |
| Telegram as primary channel (§20, §66) | WhatsApp is primary, Telegram optional; channel-agnostic design with a hard no-paid-messages rule (BUILD_SPEC §70, [ADR 0004](adr/0004-whatsapp-primary-messaging-channel.md)) |
| §63/§64 Copilot instructions | Superseded by §68.17/§68.18 |
