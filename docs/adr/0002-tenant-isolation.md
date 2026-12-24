# ADR 0002: Tenant isolation with application checks and PostgreSQL RLS

- **Status:** Accepted (2026-12-24). Implementation is in Phase 1.

## Context

Strict tenant isolation is the top requirement (§67.3, §68.2, §68.8). Application checks alone are
one bug away from a cross-tenant leak.

## Decision

Use defence in depth:

1. **Server-derived context.** The tenant comes from the authenticated session and a membership
   that is re-validated in the database on every request. Tenant switching issues a new access
   token only after the server has verified the membership.
2. **Application layer.** Services require a frozen `TenantContext`. Repositories always filter by
   tenant and by intra-tenant visibility, using one central `AccessPolicy`.
3. **Database layer.** Every tenant-owned table has `ENABLE` + `FORCE ROW LEVEL SECURITY` with
   policies keyed on the transaction-local `app.tenant_id` (and `app.user_id` where relevant).
   The API connects as `jarvis_app`, which is `NOSUPERUSER NOBYPASSRLS`.
4. **Schema.** Composite foreign keys `(tenant_id, id)` prevent cross-tenant references.
5. **Fail closed.** If no context is set, no rows are returned and inserts are rejected.
6. **Guard tests.** An introspection test fails CI if any table with a `tenant_id` column lacks
   forced RLS and a policy.

## Consequences

- Pre-authentication lookups (login by email, refresh by token hash) run before any context exists.
  They go through narrow `SECURITY DEFINER` functions instead of opening up table policies.
- Tenant provisioning generates the tenant ID in the application and sets the context to it before
  inserting, so the provisioning path is RLS-checked as well.
- Personal vaults also get user-level RLS policies, so a privacy bug in the application cannot
  expose one member's private data to another.
