# ADR 0003: Authentication, sessions and the active tenant

- **Status:** Accepted (2026-12-24). Implemented in Phase 1.

## Context

BUILD_SPEC §29 asks for email/password sign-in, secure hashing, access tokens or
sessions, and refresh-token rotation. §68.2 forbids the browser, the request payload or
the LLM from choosing the tenant context.

## Decision

- **Passwords** are hashed with Argon2id (`argon2-cffi` defaults). Hashing runs off the
  event loop, and is rehashed on login when the parameters change. Unknown accounts are
  verified against a dummy hash, so response timing doesn't reveal which emails exist.
- **Access token:** an HS256 JWT valid for 15 minutes, carrying only
  `sub` (user) and `sid` (session). The issuer, audience, type and algorithm are all pinned.
  The token is held in browser memory only.
- **Refresh token:** an opaque random value stored only as a SHA-256 hash.
  - It is single-use and rotates on every refresh.
  - Presenting a used token revokes the whole session (theft detection).
  - It is sent in an `HttpOnly; Secure; SameSite=Strict` cookie scoped to `/api/v1/auth`.
- **Session row:** `auth_sessions` has a 30-day maximum lifetime and records revocation
  (logout, reuse detection). Every request checks it, so revocation takes effect
  immediately.
- **Active tenant:** stored on the server-side session, not in the token.
  - `POST /auth/switch-tenant {membership_id}` sets it, after verifying that the membership
    belongs to the caller and is active.
  - Every request then re-validates that membership, so removing a member takes effect on
    their next request.
- **Throttling:** 5 failed sign-ins per identifier, or 30 per IP, within 15 minutes returns
  429. Identifiers are stored as a keyed hash.
- **Pre-authentication lookups** (sign-in by email/username, refresh by token hash) use
  two narrow `SECURITY DEFINER` functions. The identity tables otherwise stay under RLS.

## Consequences

- Each request costs a few small queries (session, membership, role permissions, guardian
  links). This is acceptable now and can be cached later with tenant- and user-scoped keys.
- Tenant switching applies to the whole session (all tabs), which is the simplest safe
  behaviour. Per-tab tenants would need a different design.
- Child sign-in (Phase 2) can add credential types (`user_credentials.credential_type`)
  and username-only accounts (`users.username`, with no `@` allowed) without schema
  upheaval.
