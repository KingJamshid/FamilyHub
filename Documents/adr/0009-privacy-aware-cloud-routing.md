# ADR 0009: Cloud AI only by double opt-in, and never with family data unless chosen

- **Status:** Accepted (2026-12-27). Implemented in Phase 5.3. BUILD_SPEC §17-18, §44.

## Context

Local models keep everything on the family's computer, but they're slower and less
capable than a cloud model. Some questions ("what's the capital of Peru?") involve no
family data at all, while others ("when is Lila rowing?") are entirely family data.

## Decision

- **Two switches, both needed:**
  - The operator configures a cloud model: `ALLOW_CLOUD_MODELS=true` plus an API key.
  - Each family's owner or admin (`tenant.manage`) chooses a policy: `off` (the default),
    `general` or `all`. Children can't change it. Changes are audited.
- **`general` means no family data, decided per turn by Jarvis, not by the model.** A
  turn may go to the cloud only if all three hold:
  - retrieval found no memories, facts or document passages for it;
  - no earlier answer in that conversation came from the local model, because that answer
    may have used family data the cloud would then see in the history;
  - only internet tools are offered. Calendar, email, reminders and MCP tools are
    withheld, so the cloud model can't fetch family data either.
- **`all`:** the cloud model sees what the local model would see. This is the owner's
  explicit choice.
- Every answer records its model and the reason it was routed there, shown in the UI.
- Cloud answers record tokens and an estimated cost in the usage records.
- **Not routed to the cloud, ever:** voice (speech-to-text and speech) and embeddings,
  which index every document.
- **Claude specifics:** the default model is `claude-opus-5`, and server-side refusal
  fallbacks are on. The provider replays its own tool turns exactly (`tool_use` ids, and
  thinking blocks Claude needs back unchanged), and renders any other history as text.

## Consequences

- In `general` mode, a conversation that touches family data stays local for the rest of
  that conversation. A new chat can use the cloud again.
- The family name and the speaker's first name (in the assistant's persona) are sent with
  cloud turns in `general` mode. Fine for this use; a stricter mode would strip them.
- A cloud outage is reported like a local one. Jarvis doesn't silently fall back across
  that boundary, so a local failure never sends data to the cloud.
