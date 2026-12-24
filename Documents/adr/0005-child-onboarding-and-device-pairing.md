# ADR 0005: Child onboarding by guardian-created accounts and device pairing

- **Status:** Accepted (2026-12-24). Implemented in Phase 2. Full rules are in BUILD_SPEC §71.

## Context

Children must have their own sign-in (§68.4), which a guardian controls (§68.11). Most
children have no email address. We considered two flows:

- the parent invites, and the child sees the invitation in their account;
- the child joins with a family code, and the parent accepts.

## Decision

- **Younger children:** the guardian creates the account, then issues a short-lived,
  single-use **6-digit pairing code / QR** that signs the child's device in. The child
  picks a PIN, or the guardian sets one. After that they can sign in with username + PIN.
  Only guardians reset PINs. Guardians can list and revoke a child's devices.
- **Children with an existing account:** the guardian invites them, and they accept.
  The membership is still a child membership.
- **No child-initiated join requests.** Otherwise a child account and its data would
  exist before a guardian acted, and strangers could request to join a family.

## Consequences

- One table, `access_codes`, holds keyed hashes of pairing codes and invitation tokens,
  plus identifiers only. It is a reviewed RLS exemption (like `job_queue`), because it
  must be looked up before any tenant context exists.
- Guardian actions on a child's identity records (creating the account, setting a PIN,
  listing or revoking devices) run under the child's RLS identity, but only after the
  application has verified a stored guardian relationship.
- Invitations return a share link to the inviter. Automatic email or WhatsApp delivery
  arrives in Phase 4.
