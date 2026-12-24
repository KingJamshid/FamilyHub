# Jarvis architecture

This document records how [BUILD_SPEC.md](../BUILD_SPEC.md) is being implemented. Where the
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
api/routes      HTTP/WebSocket adapters only: parse, call a service, shape the response
   │
services        business rules, permission checks (take an immutable TenantContext)
   │
repositories    all SQL; always tenant- and visibility-filtered
   │
database        engine, per-request transaction, RLS context
```

- There are no module-level engines or sessions. The engine is created in the app lifespan and
  stored on `app.state`.
- Errors are structured (`{"error": {"code", "message"}}`). Internals are logged, never returned.
  A resource the caller cannot access returns 404, the same as one that does not exist.
- Logs are JSON via structlog. A `request_id` is bound per request, and secret-looking keys are
  redacted.

## Tenant isolation design (implemented in Phase 1)

1. Authenticate the access token to get the user, session and active tenant.
2. Per request, open one transaction and `set_config('app.user_id', ..., true)`.
3. Re-validate the active membership in the database on every request.
4. `set_config('app.tenant_id', ..., true)`, then build a frozen `TenantContext`.
5. RLS policies compare `tenant_id` with `current_setting('app.tenant_id', true)`. If no context is
   set, the comparison is NULL and no rows are returned (fail closed).
6. Settings are transaction-local, and pooled connections are also reset on return, so context
   cannot leak between requests.
7. Composite foreign keys `(tenant_id, parent_id)` stop a row from referencing another tenant's
   parent row.
8. Request models forbid unknown fields, and none of them accepts `tenant_id`.

See [ADR 0002](adr/0002-tenant-isolation.md).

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
| §63/§64 Copilot instructions | Superseded by §68.17/§68.18 |
