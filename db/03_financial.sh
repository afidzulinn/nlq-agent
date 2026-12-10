#!/bin/bash
# Runs once, after 02_readonly.sh, when the Postgres container initialises an empty volume.
# Loads the Czech bank (Berka) data into a second database, if it has been built with
#   python db/financial/build_financial.py
# Without that file the stack still starts, with the Chinook dataset only.
set -euo pipefail

DUMP=/docker-entrypoint-initdb.d/financial/financial.sql.gz
if [ ! -f "$DUMP" ]; then
  echo "03_financial: $DUMP not found, skipping the financial dataset"
  exit 0
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "CREATE DATABASE financial"
gunzip -c "$DUMP" | psql -v ON_ERROR_STOP=1 -q --username "$POSTGRES_USER" --dbname financial
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname financial <<'EOSQL'
GRANT CONNECT ON DATABASE financial TO nlq_readonly;
GRANT USAGE ON SCHEMA public TO nlq_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO nlq_readonly;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
EOSQL
