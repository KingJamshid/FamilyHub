# ADR 0008: Two WhatsApp adapters, number linking and free delivery

- **Status:** Accepted (2026-12-24). Implemented in Phase 4b. Completes the decision deferred
  in [ADR 0004](0004-whatsapp-primary-messaging-channel.md) and BUILD_SPEC §70.2.
  **Amended 2026-12-27:** WhatsApp is now per family, linked device only (see "Per-family
  numbers" at the end). The Cloud API adapter and the server-wide settings were removed.

## Context

ADR 0004 made WhatsApp the main channel and left open how Jarvis connects to it. The two
options trade off differently:

| | Official Cloud API | Personal account (linked device) |
| --- | --- | --- |
| WhatsApp terms | Allowed | Against the terms; the number can be banned |
| Cost | Replies free for 24h after the person writes; messages Jarvis starts outside that window are paid | Free |
| Reminders on WhatsApp | Only inside the 24h window | Any time |
| Group chats | Limited | Yes |
| Setup | Meta developer app and a public HTTPS webhook | Scan a QR code; no public address |
| Stability | Stable, versioned API | Breaks when WhatsApp changes its protocol |

## Decision

- **Build both adapters behind the one `MessagingChannel` interface.** `WHATSAPP_MODE`
  (`off`, `cloud` or `personal`) picks one per install. Everything else is shared:
  - the conversation service
  - linking
  - permissions
  - confirmations
  - delivery
- **Each adapter declares its cost model:**
  - Cloud API: `FREE_IN_WINDOW` (24 hours).
  - Personal: `FREE`.

  `messaging.base.send` is the only way anything is sent. While `ALLOW_PAID_MESSAGES=false`
  (the default), it refuses any message the channel would charge for.
- **Linking is two-step and starts from the phone:**
  1. The member requests a link in the web app and gets an 8-character code. The code is
     stored hashed, works once and expires after 10 minutes.
  2. From their phone they send `LINK <code>` to Jarvis. Because they message first,
     Jarvis's replies are free even on the Cloud API. Sending a code to them would have
     been a paid message.
  3. The web app shows the masked number that sent the code, and the member approves it.

  The approval step means a guessed code still can't attach a stranger's number. Failed
  codes are throttled per sending number. A number can be live for only one person.
- **Each linked number gets its own `auth_session`.** The session holds that number's
  active tenant, just like a browser session. It is re-validated on every message
  (session, account and membership). `SWITCH` changes the number's tenant without touching
  the browser. Unlinking revokes the session, and revoking the session cuts the number off.
  The tenant is never taken from message content.
- **Unlinked numbers get a generic reply** and no tenant data. The model is never called for them.
- **Confirmations by text:** high-risk actions requested on WhatsApp end with "Reply YES to
  do it, or NO to cancel." `YES` or `NO` applies to the newest pending action from that
  member's WhatsApp conversation. It uses the same single-use, permission re-checked
  confirmation as the web app's buttons.
- **Proactive messages try free channels in order:** WhatsApp (when free right now), then
  web push, then email. The member can change the order in their user settings. Every send
  is written to `deliveries`, recording the channel, the channels skipped and why, and the
  cost, which is zero unless paid messages are allowed.
- **Children can't link a messaging app yet** (§70.5 needs guardian policy and platform age
  rules). They still get web push.

## Consequences

- Phase 4b has two adapters to maintain. The personal one depends on an unofficial library
  and may need updates when WhatsApp changes. It runs as a separate Node.js process that
  talks only to the Jarvis API.
- With the Cloud API, a reminder reaches someone on WhatsApp only if they messaged Jarvis in
  the last 24 hours. Otherwise it arrives as a web push notification or email.
- **New attack surface:**
  - Webhooks must be verified (Cloud API signature, or the bridge's shared secret).
  - Provider retries are de-duplicated by message ID (`inbound_receipts`).
  - Push endpoints come from browsers, so they must be public HTTPS addresses before Jarvis
    posts to them.

## Per-family numbers (amendment, 2026-12-27)

- **Each family has its own Jarvis number**, set up by its owner or an admin on the
  Connections page. Jarvis runs one linked-device bridge per family (its own Node.js
  process, local port, shared secret sealed to the tenant, and linked-phone session), starts
  them with the API, restarts one that stops, and shows the QR code to link the phone.
- **The family comes from the number.** A message on a family's bridge is handled only as
  that family: the sender must be a linked member of it, otherwise they get a generic reply.
  So the SWITCH command is gone; someone in two families messages each family's number.
  Proactive messages go out on the recipient family's own number.
- **Each bridge posts to its own address** (`/webhooks/whatsapp-bridge/<bridge id>`),
  signed with that family's secret, so one family's bridge can't speak for another.
- **One number per family, and per server:** two families on one number would receive each
  other's messages.
- **Why:** it keeps each family's messages on that family's own phone (with a shared
  number, whoever held the Jarvis phone could read every family's chats), and fits a
  family organiser. The family chose the linked device (free, can join the family group)
  over the Cloud API (official, but paid outside 24 hours, no groups, needs public HTTPS),
  and didn't want a server-wide fallback.
- `whatsapp_bridges` has RLS enabled but not forced, so a SECURITY DEFINER function can list
  every family's bridge at startup, like the channel lookups in migration 0006.
