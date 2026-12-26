#!/usr/bin/env bash
# testbed/postgres-credentials.sh — per-machine credentials for the compose Postgres.
#
#   init   make sure .env holds a random owner password and a random Grafana password.
#          Values you set yourself are kept; empty ones and the old committed default
#          ("inframind") are replaced. Run by `make postgres-credentials`.
#   sync   apply those passwords to the running container: set the owner's password (the
#          image only reads POSTGRES_PASSWORD when the volume is first created) and
#          create or update the SELECT-only role Grafana logs in with. Run by `make up`.
#
# Both are idempotent. Passwords are never printed or put on a command line.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/scripts/lib/log.sh"
INFRAMIND_SCRIPT_NAME="postgres-credentials"

ENV_FILE="${INFRAMIND_ENV_FILE:-$REPO_ROOT/.env}"
CONTAINER="${INFRAMIND_POSTGRES_CONTAINER:-inframind-postgres}"
OLD_DEFAULT="inframind"

read_key() { # the last assignment of $1 in .env, or nothing
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1
}

ensure_password() { # generate $1 unless it already has a value of the user's own
  local key="$1" current new tmp
  current="$(read_key "$key")"
  if [ -n "$current" ] && [ "$current" != "$OLD_DEFAULT" ]; then
    return 0
  fi
  # Hex needs no escaping in the DSN, in YAML or in sed.
  new="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
  tmp="$(mktemp "$ENV_FILE.XXXXXX")"
  # Replace in place: POSTGRES_URL further down the file expands ${POSTGRES_PASSWORD}, so
  # the password must stay above it. The value goes through the environment, not argv.
  KEY="$key" NEW="$new" awk '
    index($0, ENVIRON["KEY"] "=") == 1 { if (!done) print ENVIRON["KEY"] "=" ENVIRON["NEW"]; done = 1; next }
    { print }
    END { if (!done) print ENVIRON["KEY"] "=" ENVIRON["NEW"] }
  ' "$ENV_FILE" >"$tmp"
  mv "$tmp" "$ENV_FILE" # mktemp created it with mode 0600
  log_ok "generated $key in $ENV_FILE"
}

init() {
  # Start from the template, so a new .env has every documented key.
  if [ ! -f "$ENV_FILE" ]; then
    (umask 077 && cp "$REPO_ROOT/.env.example" "$ENV_FILE")
  fi
  ensure_password POSTGRES_PASSWORD
  ensure_password INFRAMIND_GRAFANA_DB_PASSWORD
}

sync() {
  INFRAMIND_GRAFANA_DB_PASSWORD="$(read_key INFRAMIND_GRAFANA_DB_PASSWORD)"
  if [ -z "$INFRAMIND_GRAFANA_DB_PASSWORD" ]; then
    log_fail "INFRAMIND_GRAFANA_DB_PASSWORD is not set in $ENV_FILE; run: make postgres-credentials"
    exit 1
  fi
  export INFRAMIND_GRAFANA_DB_PASSWORD
  # psql runs inside the container over its local socket, so this works even when the
  # volume still has an older password. POSTGRES_* are the container's own values.
  docker exec -i -e INFRAMIND_GRAFANA_DB_PASSWORD "$CONTAINER" \
    sh -c 'exec psql -qX -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
\getenv owner POSTGRES_USER
\getenv owner_password POSTGRES_PASSWORD
\getenv database POSTGRES_DB
\getenv grafana_password INFRAMIND_GRAFANA_DB_PASSWORD
BEGIN;
ALTER ROLE :"owner" PASSWORD :'owner_password';
SELECT 'CREATE ROLE inframind_grafana'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'inframind_grafana') \gexec
ALTER ROLE inframind_grafana LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
  PASSWORD :'grafana_password';
GRANT CONNECT ON DATABASE :"database" TO inframind_grafana;
GRANT USAGE ON SCHEMA public TO inframind_grafana;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO inframind_grafana;
-- Tables the pipeline creates later (init_schema runs after this on a fresh volume).
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT SELECT ON TABLES TO inframind_grafana;
COMMIT;
SQL
  log_ok "passwords applied to $CONTAINER; Grafana role inframind_grafana is SELECT-only"
}

case "${1:-}" in
  init) init ;;
  sync) sync ;;
  *) echo "usage: $0 init|sync" >&2; exit 2 ;;
esac
