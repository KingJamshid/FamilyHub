# ADR 0001: Native Windows development, no Docker

- **Status:** Accepted (2026-12-24)
- **Supersedes:** BUILD_SPEC §4 Infrastructure and §39 Docker Compose, for local development

## Context

The spec assumes Docker Compose for local development. The developer prefers not to use Docker.
MySQL was considered as the database because it was already installed.

## Decision

- Run PostgreSQL 17 as a native Windows service, installed with
  `winget install PostgreSQL.PostgreSQL.17` and bound to localhost.
- Run the API (uvicorn) and the frontend (Vite) directly, started by `scripts/dev.ps1`.
- Run Ollama natively when it is needed (Phase 3). This also gives the best GPU access.
- Stay on PostgreSQL rather than MySQL. Two non-negotiable requirements depend on it:
  - **Row-level security** (§8, §68.8). MySQL has no equivalent, so tenant isolation would rely
    on application code alone.
  - **pgvector** (§15). It gives permission-filtered similarity search in the same SQL query.
    MySQL Community has no vector distance functions.
- CI uses a PostgreSQL service container on GitHub's runners. Nothing in the application depends on
  containers.

## Consequences

- `scripts/setup.ps1` bootstraps roles and databases with `psql`, using the superuser once.
- pgvector must be installed into the native PostgreSQL before Phase 3, either built with Visual
  Studio Build Tools or from a prebuilt binary.
- Production hosting is a separate decision (§68.7). The code makes no assumptions about how it is
  deployed.
