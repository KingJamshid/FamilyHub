-- Jarvis PostgreSQL bootstrap. Run ONCE as a PostgreSQL superuser via scripts/setup.ps1:
--
--   psql -h localhost -U postgres -v owner_password=... -v app_password=... -f bootstrap.sql
--
-- Creates two roles:
--   jarvis_owner : owns the schema; used only by Alembic migrations.
--   jarvis_app   : used by the API and workers. NOSUPERUSER, NOBYPASSRLS, no DDL.
--                  Table-level grants are made explicitly in migrations, never by default.
-- and two databases: jarvis (development) and jarvis_test (automated tests).
--
-- Idempotent: re-running updates role passwords and leaves existing data untouched.

\set ON_ERROR_STOP on

-- Roles ---------------------------------------------------------------------

SELECT format('CREATE ROLE jarvis_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'owner_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jarvis_owner')
\gexec

SELECT format('CREATE ROLE jarvis_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jarvis_app')
\gexec

SELECT format('ALTER ROLE jarvis_owner WITH LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'owner_password')
\gexec

SELECT format('ALTER ROLE jarvis_app WITH LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT PASSWORD %L', :'app_password')
\gexec

-- Databases -----------------------------------------------------------------

SELECT 'CREATE DATABASE jarvis OWNER jarvis_owner ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'jarvis')
\gexec

SELECT 'CREATE DATABASE jarvis_test OWNER jarvis_owner ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'jarvis_test')
\gexec

-- Per-database hardening ----------------------------------------------------

\connect jarvis
\ir bootstrap_database.sql

\connect jarvis_test
\ir bootstrap_database.sql
