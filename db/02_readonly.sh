#!/bin/bash
# Runs once, after 01_chinook.sql, when the Postgres container initialises an empty volume.
# Creates the role the API connects with: SELECT only, read-only transactions, short timeout.
set -euo pipefail

: "${NLQ_RO_PASSWORD:?NLQ_RO_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
     -v pw="$NLQ_RO_PASSWORD" -v db="$POSTGRES_DB" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
CREATE ROLE nlq_readonly LOGIN PASSWORD :'pw' CONNECTION LIMIT 10;
GRANT CONNECT ON DATABASE :"db" TO nlq_readonly;
GRANT USAGE ON SCHEMA public TO nlq_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO nlq_readonly;
ALTER ROLE nlq_readonly SET default_transaction_read_only = on;
ALTER ROLE nlq_readonly SET statement_timeout = '15s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
COMMENT ON DATABASE :"db" IS 'Chinook, a sample digital music store: artists, albums, tracks, playlists, customers, employees and invoices (sales). Amounts are in US dollars.';
EOSQL
