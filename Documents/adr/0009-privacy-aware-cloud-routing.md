# ADR 0009: Cloud AI only by double opt-in, and never with family data unless chosen

- **Status:** Accepted (2026-12-27). Implemented in Phase 5.3. BUILD_SPEC §17-18, §44.

## Context

Local models keep everything on the family's computer, but they're slower and less
capable than a cloud model. Some questions ("what's the capital of Peru?") involve no
family data at all, while others ("when is Rosa rowing?") are entirely family data.

## Decision

- **Two switches, both needed:**
  - The operator allows cloud models on the server: `ALLOW_CLOUD_MODELS=true`.
  - Each family's or business's owner or admin (`tenant.manage`) adds the tenant's own
    API key for one provider (Claude or OpenAI), picks a model, and chooses a policy: `off` (the default), `general`
    or `all`. Children can't change it. Changes are audited.
- **Each tenant pays for its own usage.** The key is checked with the provider before it's
  saved, sealed to the tenant (like account passwords) in `tenant_ai_keys` (FORCE RLS),
  and never returned; only its last four characters are shown. One tenant's key is never
  used for another's turns. One provider at a time: a key for the other provider replaces
  the current one, and the policy carries over. Removing the key turns the policy back off.
  There is no server-wide key.
- **OpenAI specifics:** Chat Completions with streaming and function tools. Tool turns are
  replayed with ids generated per request, and every call gets a result ("Not run." if it
  was skipped). Refused, filtered or cut-off answers never run tools. Tokens are recorded,
  but no cost estimate (prices aren't kept for OpenAI models).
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
- **Claude specifics:** the default model is `claude-opus-5` (Sonnet 5 and Haiku 4.5 can be
  chosen, for speed and cost), and server-side refusal
  fallbacks are on. The provider replays its own tool turns exactly (`tool_use` ids, and
  thinking blocks Claude needs back unchanged), and renders any other history as text.

## Consequences

- In `general` mode, a conversation that touches family data stays local for the rest of
  that conversation. A new chat can use the cloud again.
- The family name and the speaker's first name (in the assistant's persona) are sent with
  cloud turns in `general` mode. Fine for this use; a stricter mode would strip them.
- A cloud outage is reported like a local one. Jarvis doesn't silently fall back across
  that boundary, so a local failure never sends data to the cloud.
- **Calendar in `all` mode:** for calendar questions (a date, a time word, a family name,
  or a follow-up to one), the cloud model gets every entry for the next 8 weeks, in a
  compact day-by-day form (about 1,000 tokens for a busy family, a quarter of the same
  data as JSON), plus Jarvis's search results for anything further ahead. It no longer
  depends on a keyword search or on deciding to call the calendar tool. Other questions
  don't carry the calendar. The local model keeps the targeted search, since reading a
  long agenda is slow on this PC.
