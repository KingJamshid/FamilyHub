# Prerequisites

Everything needed to develop and run Jarvis on Windows, which phase needs it, how to install it,
and how to check it's working. Docker is **not** used.

Run commands in PowerShell. After installing anything with `winget`, open a **new** terminal so
`PATH` changes apply.

## Summary

| Tool | Version | Needed from | Required? |
| --- | --- | --- | --- |
| [Git](#git) | any recent | Phase 0 | Yes |
| [Python](#python) | 3.13+ | Phase 0 | Yes |
| [uv](#uv) | 0.14+ | Phase 0 | Yes |
| [Node.js](#nodejs) | 20+ (24 LTS used) | Phase 0 | Yes |
| [Visual C++ runtime](#visual-c-runtime) | 14.44+ | Phase 0 (PostgreSQL install) | Yes |
| [PostgreSQL](#postgresql) | 17 | Phase 0 | Yes |
| [VS Code](#vs-code) + extensions | any recent | Phase 0 | Recommended |
| [pgvector](#pgvector) | 1.0 | Phase 3 | Yes |
| [Ollama](#ollama-and-local-models) + models | latest | Phase 3 | For AI answers (Jarvis runs without it) |
| [Microsoft Entra app registration](#microsoft-365-email-and-calendar) | n/a | Phase 4 | Only for Outlook mail/calendar |
| [Google search key](#google-web-search) | n/a | Phase 4 | Only for web search |
| [Google Cloud OAuth client](#google-calendar) | n/a | Phase 4 | Only for Google Calendar |
| [WhatsApp number (PAYG SIM)](#whatsapp-primary-messaging-channel) | n/a | Phase 4 | Yes, for messaging Jarvis |
| [Public HTTPS tunnel](#public-https-for-webhooks) | n/a | Phase 4 | Yes, for WhatsApp webhooks |
| [Telegram bot](#telegram-optional) | n/a | Phase 4 | Optional secondary channel |
| [FFmpeg](#voice-ffmpeg-faster-whisper-piper) | latest | Phase 5 | Only for voice |
| [Home Assistant](#home-assistant) | n/a | Phase 5 | Only for home control |

No paid services are required. Cloud AI providers are optional and disabled by default.

---

## Phase 0+ (needed now)

### Git

```powershell
winget install Git.Git
git --version
```

### Python

Python 3.13 or newer.

```powershell
winget install Python.Python.3.13
py -3 --version          # Python 3.13.x
```

You don't need to create a virtual environment yourself. `uv` manages `backend/.venv`.

### uv

uv is the Python package and environment manager. It installs dependencies from the lockfile
`backend/uv.lock`.

```powershell
winget install astral-sh.uv
uv --version
```

### Node.js

Node 20 or newer. Development uses Node 24 LTS.

```powershell
winget install OpenJS.NodeJS.LTS
node --version
npm --version
```

TypeScript is pinned to 6.0 because `typescript-eslint` doesn't support TypeScript 7 yet. npm
installs it automatically from `frontend/package.json`.

### Visual C++ runtime

The PostgreSQL installer tries to upgrade the Microsoft Visual C++ 2015–2022 runtime. If that step
is cancelled, or stalls behind a "Repair / Uninstall" dialog, **the whole PostgreSQL install fails
with exit code 1**. Install the latest runtime first so PostgreSQL skips that step:

```powershell
winget install Microsoft.VCRedist.2015+.x64
Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64' | Select-Object Version
```

### PostgreSQL

PostgreSQL 17 runs as a native Windows service.

**Install**

```powershell
winget install PostgreSQL.PostgreSQL.17
```

The installer asks for a password for the `postgres` superuser. Keep it safe. Jarvis uses this
account **only once**, during setup, to create its own restricted roles.

Optional: you can avoid typing the superuser password by saving it in a pgpass file, which only your
Windows user can read. `psql` uses it automatically:

```powershell
$dir = "$env:APPDATA\postgresql"; New-Item -ItemType Directory -Force $dir | Out-Null
# Replace YOUR_PASSWORD. Format: host:port:database:user:password
"localhost:5432:*:postgres:YOUR_PASSWORD" | Set-Content "$dir\pgpass.conf" -Encoding ascii
icacls "$dir\pgpass.conf" /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
```

**Restrict it to this machine.** By default the installer listens on all network addresses.
Jarvis requires localhost only (BUILD_SPEC §39, §68.7):

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -U postgres -c "ALTER SYSTEM SET listen_addresses = 'localhost';"
# Restarting the service needs an elevated (Administrator) PowerShell:
Restart-Service postgresql-x64-17
```

**Verify**

```powershell
Get-Service postgresql-x64-17                      # Status: Running, StartType: Automatic
Get-NetTCPConnection -LocalPort 5432 -State Listen  # only 127.0.0.1 and ::1
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -U postgres -Atc "select version();"
```

**Create the Jarvis roles and databases:** run `.\scripts\setup.ps1`. It creates:

| Name | Kind | Purpose |
| --- | --- | --- |
| `jarvis_owner` | role | Owns the schema; used only by migrations |
| `jarvis_app` | role | Used by the API; cannot bypass row-level security |
| `jarvis` | database | Development data |
| `jarvis_test` | database | Automated tests (wiped by `reset-db.ps1 -Target test -Yes`) |

The generated passwords for these roles are stored in `backend/.env`, which is never committed.

**About MySQL:** if MySQL is installed, it can stay. It uses port 3306 and doesn't conflict.
Jarvis can't use MySQL, because it needs PostgreSQL row-level security and pgvector. See
[ADR 0001](adr/0001-native-windows-development.md).

### VS Code

```powershell
winget install Microsoft.VisualStudioCode
```

Opening the repo prompts you to install the recommended extensions, listed in
`.vscode/extensions.json`: Python, Pylance, Ruff, ESLint, Prettier and Tailwind CSS.

### Browser test runner (optional)

The browser smoke tests use Playwright's Chromium, a separate download of about 150 MB.
They aren't needed to run Jarvis.

```powershell
cd frontend
npx playwright install chromium
npm run e2e        # with .\scripts\dev.ps1 running
```

### PowerShell script execution

If `.\scripts\setup.ps1` is blocked, allow locally created scripts once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### OneDrive

The repository currently lives inside a OneDrive folder. If you see file-lock errors or slow
installs, pause OneDrive syncing while you work, or move the repo outside OneDrive (for example
`C:\Dev\FamilyHub`). `backend/.venv` and `frontend/node_modules` contain thousands of files that
don't need syncing.

---

## Phase 3+ (local AI)

### pgvector

pgvector is the PostgreSQL extension that lets Jarvis search memories and documents by
meaning. There is no official Windows installer, so Jarvis builds the official source
(version 1.0.0) with Microsoft's free C++ compiler:

```powershell
.\scripts\install-pgvector.ps1   # installs VS Build Tools if needed (~4-6 GB), builds, installs
.\scripts\setup.ps1              # enables the extension in the Jarvis databases
```

Expect one or two admin prompts (Build Tools, and copying into `C:\Program Files\PostgreSQL`).

Verify:

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -U postgres -d jarvis -Atc "SELECT extversion FROM pg_extension WHERE extname='vector';"
# 1.0.0
```

### Ollama and local models

Ollama runs the AI models on your own machine. Nothing leaves your PC.

```powershell
winget install Ollama.Ollama
ollama pull qwen3:4b-instruct     # chat model, ~2.5 GB
ollama pull nomic-embed-text      # embedding model for memory search, ~270 MB
```

Then set them in `backend/.env`:

```
DEFAULT_CHAT_MODEL=qwen3:4b-instruct
DEFAULT_EMBEDDING_MODEL=nomic-embed-text
```

**Choosing models:**

- **Chat:** on a laptop without an NVIDIA GPU, models run on the CPU, so 3-4 billion
  parameter models are the practical size. Expect a few seconds before the first words of a
  reply. Use an **instruct** (non-thinking) model. "Thinking" models such as the plain
  `qwen3:4b` tag write their internal reasoning into the reply, which Jarvis must not show.
- **Embeddings:** must produce **768-dimension** vectors, because the database column is
  fixed at that size. `nomic-embed-text` does. Switching to a model with a different size
  needs a migration and re-indexing.
- With a capable NVIDIA GPU you can use larger chat models (for example 8-14B). Only
  `DEFAULT_CHAT_MODEL` changes.

Verify: `ollama list`, and the Jarvis startup check shows
`[OK] Ollama (qwen3:4b-instruct, nomic-embed-text)`.

Without Ollama, Jarvis still runs: chat explains that no model is configured, and memory
search falls back to keyword matching.

---

## Phase 4+ (integrations, all optional)

None of these are needed until the matching integration is built. Credentials go in `backend/.env`
for development and are encrypted at rest when connected per family. They're never committed.

### Encryption key for connections

`INTEGRATION_ENCRYPTION_KEYS` encrypts every stored credential (Outlook tokens, private calendar
links). `scripts/setup.ps1` generates one. To make one by hand:

```powershell
cd backend
uv run python -c "from app.integrations.secrets import generate_key; print(generate_key())"
```

To rotate, put the new key first and keep the old one after a comma until connections are
re-saved. Losing every key means people have to reconnect their accounts.

### iPhone (iCloud) calendar

Read-only for now. No setup is needed in `.env`. Each person shares a calendar link:

1. On the iPhone, open **Calendar**, tap **Calendars**, then the **(i)** next to a calendar.
2. Turn on **Public Calendar** and tap **Share Link**. Copy the `webcal://` link.
3. In Jarvis, go to **Integrations**, choose **Add calendar link** and paste it. Pick
   **Just me** or **Whole family** (parents only).

Anyone holding a public link can read that calendar, so Jarvis encrypts it and never shows it again.
Turning off **Public Calendar** on the phone revokes it. Write access through iCloud CalDAV is
planned for Phase 4b.

### Google web search

Uses the free Google Programmable Search JSON API (100 queries a day).

1. Create a search engine at <https://programmablesearchengine.google.com>. Under **What to
   search**, choose **Search the entire web**. Copy the **Search engine ID**.
2. In the [Google Cloud Console](https://console.cloud.google.com), create a project, enable the
   **Custom Search API** and create an **API key** under **APIs & Services > Credentials**.
   Restrict the key to the Custom Search API.
3. Set `GOOGLE_SEARCH_API_KEY` and `GOOGLE_SEARCH_ENGINE_ID` in `backend/.env` and restart the API.

Leaving them empty turns web search off. Jarvis can still open web pages you link to. Children's
searches always use SafeSearch.

### Microsoft 365 email and calendar

Covers Outlook.com, Hotmail, Live and work or school Microsoft 365 accounts. You need a free app
registration in the [Microsoft Entra admin centre](https://entra.microsoft.com). Sign in with any
Microsoft account.

1. Go to **Identity > Applications > App registrations > New registration**.
   - **Name:** `Jarvis (home)`.
   - **Supported account types:** *Accounts in any organizational directory and personal
     Microsoft accounts*.
   - **Redirect URI:** platform **Web**, value
     `http://localhost:5173/api/v1/integrations/microsoft/callback`.
2. Register it, then copy the **Application (client) ID** into `MICROSOFT_CLIENT_ID`.
3. Under **Certificates & secrets > New client secret**, copy the secret **Value** (not the ID)
   into `MICROSOFT_CLIENT_SECRET`. Diarise its expiry date (maximum 24 months).
4. Under **API permissions > Add a permission > Microsoft Graph > Delegated permissions**, add:
   `offline_access`, `openid`, `email`, `User.Read`, `Mail.ReadWrite`, `Mail.Send` and
   `Calendars.ReadWrite`. No admin consent is needed for personal accounts.
5. Restart the API. Each adult then goes to **Integrations > Connect Microsoft** and signs in.

`PUBLIC_API_URL` (default `http://localhost:5173`) must match the redirect URI's origin. If you
serve Jarvis at another address, add that redirect URI to the registration too.

What Jarvis does with it:

- Each person connects their own account. It's always private to them, and children can't
  connect one.
- It can search, read and draft email, and add events to the person's calendar, without asking.
- **Sending an email, or changing or deleting an event, always waits for the person to press
  Confirm.** A child's request also needs a parent's approval.
- Tokens are encrypted in the database and refreshed on the server. To disconnect, remove the
  connection in Jarvis. To revoke access completely, also remove the app at
  <https://account.live.com/consent/Manage> (personal accounts).

### Google Calendar

Requires an OAuth client in the [Google Cloud Console](https://console.cloud.google.com) (free).
Details will be documented in Phase 4.

### WhatsApp (primary messaging channel)

WhatsApp is Jarvis's main messaging channel (BUILD_SPEC §70,
[ADR 0004](adr/0004-whatsapp-primary-messaging-channel.md)).

- **A dedicated pay-as-you-go SIM.** Its number becomes Jarvis's WhatsApp number. Don't
  use your personal number: once a number is connected to Jarvis it generally can't be used
  in the normal WhatsApp app at the same time.
- **Keep the SIM active.** UK networks can disconnect and recycle pay-as-you-go numbers
  that go unused for several months. Top it up and use it occasionally, and note the
  network's inactivity rules. Losing the number means losing Jarvis's WhatsApp identity.
- **Keep the SIM somewhere you can receive a text.** Connecting (and later re-verifying)
  the number uses an SMS or voice code.
- **How Jarvis connects** (the official WhatsApp Business Platform, which needs a free Meta
  Business account, or another method) will be decided and documented when Phase 4
  starts.
- **No paid messages.** Jarvis is built to refuse any message WhatsApp would charge for.
  Reminders that can't go out free on WhatsApp arrive as web push notifications or email.

### Public HTTPS for webhooks

WhatsApp delivers incoming messages to a public HTTPS address. In development, a free
tunnel such as Cloudflare Tunnel (`winget install Cloudflare.cloudflared`) exposes only
the webhook endpoint without opening your router. Details will be documented in Phase 4.

### Web push and email (free reminder delivery)

Proactive reminders use web push from the Jarvis web app, installed to your phone's home
screen. Generating its keys needs no accounts. Email delivery needs an SMTP account;
a free tier is enough. Details will be documented in Phase 4.

### Telegram (optional)

Telegram is an optional secondary channel, useful for example for family group chats.
Create a bot with [@BotFather](https://t.me/BotFather) (free) to get `TELEGRAM_BOT_TOKEN`.

---

## Phase 5+ (voice and home)

### Voice: FFmpeg, faster-whisper, Piper

- **FFmpeg** converts audio formats, including WhatsApp voice notes:
  `winget install Gyan.FFmpeg`, then check with `ffmpeg -version`.
- **faster-whisper** (speech-to-text) and **Piper** (text-to-speech) install as Python
  dependencies or downloaded voice models. Details will be documented in Phase 5.
- An NVIDIA GPU with current drivers speeds up speech recognition considerably, but it's optional.

### Home Assistant

You need an existing Home Assistant instance reachable from this machine, plus a long-lived access
token created in your Home Assistant profile.

---

## Quick health check

After setup, these should all succeed:

```powershell
py -3 --version; uv --version; node --version; git --version
Get-Service postgresql-x64-17
.\scripts\test.ps1          # all checks pass
.\scripts\dev.ps1           # then open http://localhost:5173 and see "API: online"
```
