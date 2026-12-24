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
| [pgvector](#pgvector) | 0.8+ | Phase 3 | Yes, from Phase 3 |
| [Ollama](#ollama) + a local model | latest | Phase 3 | Yes, from Phase 3 |
| [Microsoft Entra app registration](#microsoft-365-email-and-calendar) | n/a | Phase 4 | Only for Outlook mail/calendar |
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

pgvector is the PostgreSQL extension used for semantic memory and document search. It isn't
bundled with the Windows installer. Choose one way to install it:

- **Build from source:** install
  [Visual Studio Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/) with
  "Desktop development with C++", then follow the Windows instructions in the
  [pgvector README](https://github.com/pgvector/pgvector#windows), which use `nmake /F Makefile.win`
  from an *x64 Native Tools Command Prompt* run as Administrator.
- **Prebuilt binary:** copy the DLL and extension files for PostgreSQL 17 into
  `C:\Program Files\PostgreSQL\17\`.

Verify:

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\psql.exe' -h localhost -U postgres -d jarvis -c "CREATE EXTENSION IF NOT EXISTS vector; SELECT extversion FROM pg_extension WHERE extname='vector';"
```

Setup instructions will be finalised when Phase 3 starts.

### Ollama

Ollama runs local language and embedding models. Running it natively, rather than in a container,
gives it direct GPU access.

```powershell
winget install Ollama.Ollama
ollama --version
```

Pull a chat model and an embedding model, then set them in `backend/.env`
(`DEFAULT_CHAT_MODEL`, `DEFAULT_EMBEDDING_MODEL`). Model choice depends on your GPU and RAM. Jarvis
never hard-codes a model name. Recommendations will be added in Phase 3.

Verify: `ollama list`, and the Jarvis startup check shows `[OK] Ollama`.

---

## Phase 4+ (integrations, all optional)

None of these are needed until the matching integration is built. Credentials go in `backend/.env`
for development and are encrypted at rest when connected per family. They're never committed.

### Microsoft 365 email and calendar

Requires an app registration in the [Microsoft Entra admin centre](https://entra.microsoft.com)
(free with a Microsoft account). It provides `MICROSOFT_CLIENT_ID` and `MICROSOFT_CLIENT_SECRET`.
The exact redirect URIs and API permissions will be documented in Phase 4.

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
