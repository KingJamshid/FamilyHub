-- Included by bootstrap.sql once per database (run as superuser, connected to that database).

\set ON_ERROR_STOP on

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO jarvis_owner', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO jarvis_app', current_database()) \gexec

-- The schema belongs to the owner role; the app role may only use objects it is
-- explicitly granted by migrations.
ALTER SCHEMA public OWNER TO jarvis_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO jarvis_app;

-- Extensions that need superuser to install.
CREATE EXTENSION IF NOT EXISTS citext;
-- pgvector (semantic memory search). On Windows it must be built/installed first;
-- see Documents/PREREQUISITES.md.
CREATE EXTENSION IF NOT EXISTS vector;
