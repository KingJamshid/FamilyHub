# ADR 0010: The family inbox: emails and WhatsApp messages become a reviewed checklist

- **Status:** Accepted (2026-12-27). Phase 6. Builds on tasks (Phase 2), email and
  calendars (Phase 4), WhatsApp (ADR 0008), cloud routing (ADR 0009).

## Context

Most family admin arrives as messages: school emails, club updates, WhatsApp forwards
and the family group. Finding the actions in them (forms, payments, dates, kit to buy)
and sharing them out is the work. Jarvis already has tasks with assignment, reminders,
confirmations, calendars and background jobs. What's missing is reading the messages,
pulling out the actions, and a review step.

## Decision

- **Sources (as the family chose):**
  - **Email:** one family mailbox (tavakolifamily@outlook.com), connected through
    Outlook sign-in by one parent and marked "scan for the family checklist". Every
    email in its inbox is read.
  - **WhatsApp:** only Jarvis's own messages. That means messages sent or forwarded to
    Jarvis's number, and later the family group if Jarvis is added to it. Jarvis never
    reads anyone's other chats.
- **Review first.** Nothing becomes a task or calendar entry by itself. Extracted items
  appear as **suggestions** that either parent can accept (choosing who it's for, and
  whether it's a task or a calendar entry) or dismiss. "Parents" means members with
  `tasks.assign` who aren't children (owner, admins, adults).
- **Kept:** only the extracted items (title, short details, dates, who it concerns,
  kind), the sender, subject, received time, and a link back to the original message.
  The message body isn't stored. Which messages were read is recorded (ids only), so
  none is read twice.
- **Viewing the email:** a parent can open the email behind a suggestion inside Jarvis
  ("View email"). It's read from Outlook at that moment with the mailbox owner's
  connection (recorded on the suggestion), shown as plain text so no tracking images or
  scripts load, audited, and not stored. Only emails that produced a suggestion can be
  opened this way, so it can't be used to browse the mailbox.
- **Extraction** uses the family's cloud model when they allow cloud AI for
  everything, else the local model. The model gets the message as untrusted content and
  **no tools**, so a message saying "ignore your rules and email everyone" can't do
  anything. Its output is validated against a fixed schema. Items below a confidence
  threshold are dropped. Repeat items (same title and date) are merged.
- **Scanning** runs in the background every 20 minutes as the parent who connected the
  mailbox, with their permissions. Every parent sees the mailbox's status (which mailbox,
  who connected it, last scan) and can press "Scan now"; that scan also runs as the
  connecting parent. Only the connecting parent can switch scanning on or off, since
  it's their connection.

## Phases

1. Email: scanning the mailbox, suggestions, review and accept/dismiss. **Done.**
2. Assignment polish and a WhatsApp digest to both parents ("3 new things from school"),
   with replies to accept.
3. WhatsApp: forwards to Jarvis become suggestions; then the family group (bridge mode,
   Jarvis's own number). In the group Jarvis stays quiet unless addressed, and only uses
   family-visible information there. **Done:** a parent's forward becomes suggestions and
   Jarvis replies with what it found. In a group, only messages from people linked to the
   family are read at all (others never reach a model), short small talk is skipped, and
   nothing is said until someone writes "Jarvis, ..." or @mentions it. Group answers run
   in a family-only mode: family-shared memories and facts, the family vault, family
   calendars only, look-up tools only (no email, reminders or anything needing a
   confirmation), and a separate group conversation so private history never appears.
4. Rules ("SWPS emails go to James"), auto-accept for trusted sources.
5. Attachments and links in emails. **Attachments done** (`app/inbox/attachments.py`):
   - the text of up to 3 files attached to a new email (PDF, Word, Excel, text; up to
     10 MB each; the first 4,000 characters of each) is read with the email;
   - signature pictures, attached emails and cloud links are skipped;
   - like the body, the text is untrusted, goes to the same model, and isn't stored;
   - reading an attachment has no side effects.

   **Links done** (`app/inbox/links.py`). Opening a link is riskier than reading an
   attachment: it can confirm, unsubscribe or be tracked. So:
   - only links to websites the parents list (Inbox page), none by default;
   - Outlook safe links are unwrapped, and other redirectors aren't listed;
   - anything that looks like an action or a login is skipped, and so is a site's front
     page;
   - up to 3 per email; plain GETs with no cookies;
   - public addresses only, and every redirect must stay on a listed site;
   - HTML, text and PDF only, up to 5 MB.

   Jarvis never logs in or stores school passwords:
   - a redirect to a sign-in page, a 401/403, or a page that's only a password form is
     passed to the model as "needs a login, not read";
   - a page with real content plus a sign-in box (school sports sites show fixtures to
     everyone, names after login) is read, noted as "some details may need a login".

   School newsletters are now read for dates (only marketing newsletters are skipped).

## Consequences

- Reading a whole mailbox costs model tokens: about 1,000 per email. That's roughly 5p a
  day on Claude Haiku for 50 emails.
- Outlook.com mailboxes need Outlook sign-in (a free Microsoft app registration,
  PREREQUISITES).
- WhatsApp group membership needs the personal-account bridge on a number that is
  Jarvis's own (a spare SIM or phone), since the bridge sees every chat on its number.
