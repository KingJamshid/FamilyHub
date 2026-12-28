# Jarvis

A private, multi-tenant AI assistant platform: a "family brain" first, designed from day one
to serve independent families, individuals and businesses with strict tenant isolation.

All project documentation lives in this `Documents/` folder:

- [PREREQUISITES.md](PREREQUISITES.md): everything you need to install, with verification steps
- [BUILD_SPEC.md](BUILD_SPEC.md): the authoritative product and technical specification
- [architecture.md](architecture.md): how the spec is being implemented
- [adr/](adr/): architecture decision records

Messaging: **WhatsApp is the primary channel** (BUILD_SPEC §70), with Telegram optional.

**Status:** Phases 1-4 complete, and Phase 5 except Home Assistant (documents, voice,
optional cloud AI, Jarvis as an MCP server). Home Assistant is deferred.

### What works today

- **Accounts:**
  - Register, sign in and out, with silent session refresh.
  - Create a family, couple, individual or business, belong to several, and switch from
    the header.
- **Bringing the family in:**
  - Invite an adult with a link that works once, only for their email.
  - Add a child, then set up their device with a 6-digit code or QR code. The child picks
    a PIN.
  - Parents can see and sign out a child's devices, and reset their PIN.
- **Tasks:**
  - Personal lists (private), family lists (shared), and children's lists, which are visible
    to the child and their guardians but not to siblings.
  - Assign chores, with due dates and repeats (daily/weekly/monthly, correct across clock
    changes).
  - The child ticks a chore off, and the parent approves it or sends it back. Notes and
    history are kept.
- **For parents:**
  - **Tasks > People** shows what each child (or adult) has to do, across every list, and
    adds a task for them.
  - The **Dashboard** shows what's waiting to be checked and the children's requests
    needing approval.
- **Child-friendly home screen:** big "Done" buttons and nothing that isn't theirs.
- **Vaults:** upload, download and delete files in your own vault and the shared one.
  Text, Markdown, CSV, PDF, Word, Excel and web pages (HTML) become searchable by Jarvis,
  by meaning and by keyword (keyword search works even without an embedding model).
- **Chat with Jarvis** using a local AI model (Ollama). Replies stream in, can be stopped,
  and show which memories or documents were used.
- **Memory:** say "Remember that..." (or "Remember for the family that...") in chat, or use
  **Knowledge > Memory**. Memories are private, child-with-guardians, or family-wide. Exact
  household facts (renewal dates, registrations) are stored separately so they're never
  paraphrased. Jarvis only ever sees what the person asking is allowed to see.
- **Jarvis can use tools** in chat, each shown under the reply:
  - Google web search (with SafeSearch for children) and reading web pages.
  - The family's calendar: iPhone/iCloud (read and change, or a read-only link), Google
    Calendar or Outlook. One per family; everyone can ask about it, parents can change it.
  - The family's email: Outlook.com/Microsoft 365, or Gmail, iCloud Mail and other IMAP
    accounts. One per family; everyone can ask about it, parents can draft and send
    ([ADR 0011](adr/0011-family-accounts.md)).
  - **Sending email and changing or deleting events always wait for you to press Confirm**
    in the chat. A child's request also needs a parent's approval.
  - Set up in **Settings → Connections**. See [PREREQUISITES.md](PREREQUISITES.md#phase-4-integrations-all-optional).
- **Tasks in chat:** "what's left to do this week?", "what does Lila still have to do?",
  "add sign Ayda's trip form by Friday", "tick that off". Jarvis only sees the tasks the
  person asking can see.
- **Planning the week:** the **This week** page shows who's where each day (from the
  family calendar), with drop-offs, pick-ups and dinners.
  - **Plan this week with Jarvis** opens a chat. Jarvis looks at the calendar and asks
    who's doing each lift and what's for dinner each night.
  - Change it in chat any time ("Anna does Thursday pick-up instead").
  - Post the week's picture to the family WhatsApp group from the page or in chat.
  - Lifts and dinners stay in Jarvis; nothing is added to the calendar.
- **Reminders:** "remind me at 5 to pick up Dan", repeating reminders ("every weekday"), and
  parents can remind children. Set them in chat or on the dashboard. There's also an
  optional **morning briefing** (today's calendar and tasks, in Settings). They reach you for
  free: WhatsApp (when free), then notifications on your devices (web push), then email.
  Jarvis never sends anything that costs money.
- **Chat with Jarvis on WhatsApp.** Each family has its own Jarvis number (a spare SIM),
  set up and linked in Settings → Connections
  ([setup](PREREQUISITES.md#whatsapp-primary-messaging-channel)). Then link your own number
  in Settings: send the code from your phone and approve the number. Reply YES or NO when
  Jarvis asks before doing something.
- **Extra tools through MCP servers:** owners switch individual tools on in **Settings → Advanced**.
  Jarvis asks before using any tool that isn't marked read-only.
- **File share and document cards:** Jarvis mirrors a network folder (e.g. on a
  Synology) into a searchable vault. For each policy or agreement, it drafts a card (provider,
  policy number, renewal date) for a parent to check; checked dates get a reminder and
  show on This week ([setup](PREREQUISITES.md#file-share-a-network-folder-jarvis-keeps-up-to-date)).
- **Family inbox:** Jarvis reads the family mailbox, messages forwarded to it on WhatsApp
  and the family WhatsApp group, and suggests what needs doing (forms, payments, dates).
  It only suggests what applies to the family ("About the family": year groups, clubs).
  Either parent accepts each one as a task or a calendar entry, or dismisses it ([setup](PREREQUISITES.md#family-inbox-emails-become-a-checklist)).
- **Use Jarvis from other AI apps:** create a personal access token in Settings, and apps
  like Claude Desktop can use Jarvis's tools as you over MCP
  ([setup](PREREQUISITES.md#use-jarvis-from-other-ai-apps-mcp)).
- **Voice:** talk to Jarvis with the 🎤 button in Chat, or send a WhatsApp voice note.
  Jarvis can also read its replies aloud. Speech is processed on this PC, never in the cloud.
- **Optional cloud AI (Claude or OpenAI):** off by default. Each family or business adds
  its own API key in Settings, picks a model, and allows it for general questions only
  (family data stays local) or for everything.
- Every action is audited (`GET /api/v1/audit` for owners).

## Stack

| Layer    | Technology                                                      |
| -------- | --------------------------------------------------------------- |
| API      | Python 3.13, FastAPI, SQLAlchemy 2 (async), Alembic, Pydantic   |
| Database | PostgreSQL 17 (native Windows service), pgvector from Phase 3   |
| Frontend | React 19, TypeScript, Vite, React Router, TanStack Query, Tailwind |
| Local AI | Ollama (Phase 3), behind a provider abstraction                  |
| Tooling  | uv, Ruff, Pyright (strict), pytest, ESLint, Prettier, Vitest    |

Local development runs natively on Windows. Docker is not required.

## Getting started (Windows, PowerShell)

### 1. Install prerequisites

Full details, versions, known Windows issues and verification commands are in
[PREREQUISITES.md](PREREQUISITES.md). The short version:

```powershell
winget install Git.Git
winget install Python.Python.3.13
winget install OpenJS.NodeJS.LTS
winget install astral-sh.uv
winget install PostgreSQL.PostgreSQL.17   # remember the 'postgres' password you set
```

Ollama (`winget install Ollama.Ollama`) is optional until Phase 3.

Open a new terminal afterwards so `PATH` changes apply.

### 2. Clone and set up

```powershell
git clone https://github.com/KingJamshid/FamilyHub.git
cd FamilyHub
.\scripts\setup.ps1
```

`setup.ps1`:

- checks the prerequisites,
- installs the backend (`uv sync`) and frontend (`npm ci`) dependencies,
- creates `backend/.env` from `backend/.env.example` with freshly generated passwords and a JWT secret,
- creates the PostgreSQL roles `jarvis_owner` and `jarvis_app` and the databases `jarvis` and `jarvis_test` (it prompts once for the `postgres` superuser password),
- runs migrations on both databases.

If script execution is blocked, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

### 3. Run

```powershell
.\scripts\dev.ps1
```

- Frontend: http://localhost:5173
- API: http://localhost:8000 (`/health`, `/ready`, interactive docs at `/docs` in development)

On startup the API logs its diagnostics:

```
[OK] Configuration (development)
[OK] PostgreSQL
[OK] Database role (no SUPERUSER, no BYPASSRLS)
[OK] Database migrations
[SKIP] Ollama (not reachable (optional))
```

### 4. Test

```powershell
.\scripts\test.ps1                 # everything
.\scripts\test.ps1 -BackendOnly
.\scripts\reset-db.ps1 -Target test -Yes   # drop and recreate jarvis_test
.\scripts\serve.ps1                         # run for real (the API also serves the built app)
.\scripts\install-startup.ps1               # start Jarvis when you sign in to Windows

# Browser tests (real Chromium), run while .\scripts\dev.ps1 is running.
# One-off setup: cd frontend; npx playwright install chromium
cd frontend; npm run e2e
```

## Manual commands

```powershell
# Backend (from backend/)
uv run uvicorn app.main:create_app --factory --reload --port 8000
uv run alembic upgrade head
uv run pytest
uv run ruff check . ; uv run ruff format . ; uv run pyright

# Frontend (from frontend/)
npm run dev
npm test
npm run lint ; npm run typecheck ; npm run build
```

## Repository layout

```
backend/          FastAPI application, Alembic migrations, tests
frontend/         React + TypeScript web client
infrastructure/   PostgreSQL bootstrap SQL
scripts/          PowerShell developer scripts
Documents/        All documentation: spec, prerequisites, architecture, ADRs
```

## Security ground rules

- Tenant isolation is the primary security boundary. It is enforced in the application *and* by
  PostgreSQL row-level security. The API's database role cannot bypass RLS.
- The server derives the tenant context from the authenticated membership. It never takes a tenant ID from the browser or the LLM.
- Never commit `backend/.env`, API keys, OAuth secrets or tokens. CI runs a secret scan.
