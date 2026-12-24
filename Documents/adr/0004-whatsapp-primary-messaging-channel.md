# ADR 0004: WhatsApp as the primary messaging channel

- **Status:** Accepted (2026-12-24). Implementation is in Phase 4.
- **Supersedes:** Telegram as the primary channel (BUILD_SPEC §20, §66). The full rules are
  in BUILD_SPEC §70.

## Context

The spec made Telegram the first-class messaging interface. The family already uses
WhatsApp, so it removes the need to install a new app. The developer will buy a dedicated
pay-as-you-go SIM to give Jarvis its own WhatsApp number.

Two constraints came out of the discussion:

1. **No per-message charges.** On the official WhatsApp Business Platform, replies within
   24 hours of the user's last message are free. Messages Jarvis sends first, outside that
   window, use paid templates.
2. **How to connect to WhatsApp is undecided.** The options are the official Cloud API, or
   automating an ordinary account. They differ in terms-of-service risk, cost, proactive
   messaging, group chats and calls. The developer prefers to decide when the channel is
   built.

## Decision

- WhatsApp is the primary conversational channel. Telegram becomes optional and secondary.
- The connection method is **deferred** to a future ADR written when Phase 4 starts.
- The design is channel-agnostic, so either connection method fits:
  - a `MessagingChannel` interface feeding one conversation service;
  - **capability flags** per channel, including whether a proactive message can be sent
    free right now;
  - a delivery layer that picks a channel per message from capabilities, user preference
    and tenant policy.
- **The paid-message block is on by default.** `allow_paid_messages = false`, and the code
  refuses to send anything chargeable.
- **Free fallback for proactive messages:** WhatsApp when free, then web push from the
  installable web app, then email, then Telegram if connected.
- WhatsApp numbers are linked to users only after one-time-code verification. Tenant
  context stays server-side, exactly as for the web app.
- Calls (WhatsApp or ordinary phone calls) are a later investigation, outside the MVP.

## Consequences

- Reminders and briefings may arrive as web push or email rather than WhatsApp,
  depending on the connection method chosen and whether a conversation is open.
- Phase 4 gains web push (VAPID keys, a service worker) and email delivery as
  requirements.
- The `telegram.read` / `telegram.send` permissions in `app/tenancy/catalogue.py` will be
  renamed to `messaging.read` / `messaging.send`, with a migration, when messaging is
  implemented. Until then they are unused.
- The PAYG SIM must stay active. UK networks can recycle numbers that are unused for
  months, so top it up periodically. Losing the number would mean losing Jarvis's
  WhatsApp identity.
