#!/bin/sh
# Opretter den read-only databasebruger, som MCP-serveren bruger.
# Databasen håndhæver læseadgangen, uanset hvad SQL-vagten tillader.
set -eu

: "${MCP_READER_PASSWORD:?MCP_READER_PASSWORD skal være sat}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v reader_pw="$MCP_READER_PASSWORD" <<'SQL'
CREATE ROLE mcp_reader LOGIN PASSWORD :'reader_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    CONNECTION LIMIT 20;

-- Kun forbindelse og læsning
REVOKE ALL ON DATABASE legacy FROM PUBLIC;
GRANT CONNECT ON DATABASE legacy TO mcp_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO mcp_reader;
GRANT SELECT ON kunde_mst, vare_tab, ord_hdr, ord_lin, fakt_x, kode_tab TO mcp_reader;

-- Forsvar i dybden: transaktioner er read-only, og forespørgsler har en grænse.
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '10s';
ALTER ROLE mcp_reader SET idle_in_transaction_session_timeout = '30s';
-- mcp_reader er ikke medlem af pg_read_server_files, pg_write_server_files
-- eller pg_execute_server_program. Det tjekkes i tests/test_schema.py.
SQL
