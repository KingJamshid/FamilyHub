# ADR 0011: Accounts belong to the family: one email, one calendar

- **Status:** Accepted (2026-12-27). Implemented in `app/integrations/family.py`, migration 0019.

## Context

Members used to connect their own accounts ("Just me"), and owners could add family-wide
calendar links. In practice this created duplicates. For example, the same Tavakoli
calendar was connected both as a read-only link and as iCloud, and it was unclear which one
Jarvis would write to. Jarvis exists to organise the family, and the family already has
a shared mailbox. Anything personal can be forwarded to it.

## Decision

- **Every connection is a family connection** (`visibility = 'family_shared'`, no owner).
  Personal connections are gone. Migration 0019 converted existing ones.
- **One email account and one calendar account per family.** Outlook is both. A family
  with Outlook and also iCloud, Google or a calendar link chooses which one is the family
  calendar. Choices live in `tenants.settings["family_accounts"]`:
  - the email account;
  - the calendar account;
  - for iCloud or Google, which of the account's calendars count.

  With nothing chosen, the only candidate is used. For the calendar, iCloud comes before
  Google, then Outlook, then a link.
- **Who can do what:**

  | | Owners and admins | Other parents | Children |
  | --- | --- | --- | --- |
  | Connect or remove accounts, choose calendars (`admin.integrations`) | Yes | No | Never |
  | Read the family calendar | Yes | Yes | Yes |
  | Read and search the family email | Yes | Yes | Yes (`email.read`, added to the child role) |
  | Add or change events | Yes, with a confirmation | Yes, with a confirmation | No |
  | Draft or send email | Yes, sending needs a confirmation | Yes, sending needs a confirmation | No |
  | Switch Inbox scanning on and off, and scan | Yes | Yes | No |
- **Connections page:** an Email card, a Calendar card, a WhatsApp card and the MCP card.
  Each card connects and shows the family's one account of that kind. Anything left over
  (for example two accounts from before this change) is listed under "Other connections"
  so it can be removed.

## Consequences

- No more "which calendar did it write to" across people. There is one calendar, plus
  a default for new events.
- Family-only answers in the WhatsApp group use the same family calendar.
- A child can read anything in the family mailbox. Mail that children shouldn't see
  doesn't belong in the family mailbox.
- Downgrading migration 0019 doesn't restore personal accounts, because that information
  isn't kept.
