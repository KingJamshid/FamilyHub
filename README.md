# Jarvis

A private, multi-tenant AI assistant platform: a "family brain" first, designed from day one
to serve independent families, individuals and businesses with strict tenant isolation.

The authoritative specification is [BUILD_SPEC.md](BUILD_SPEC.md). Architecture notes are in
[docs/architecture.md](docs/architecture.md) and decisions in [docs/adr/](docs/adr/).

**Status:** Phase 0 (repository, tooling, CI). Phase 1 (identity, tenancy, security) is next.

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
docs/             Architecture notes and ADRs
BUILD_SPEC.md     Authoritative product and technical specification
```

## Security ground rules

- Tenant isolation is the primary security boundary. It is enforced in the application *and* by
  PostgreSQL row-level security. The API's database role cannot bypass RLS.
- The server derives the tenant context from the authenticated membership. It never takes a tenant ID from the browser or the LLM.
- Never commit `backend/.env`, API keys, OAuth secrets or tokens. CI runs a secret scan.
