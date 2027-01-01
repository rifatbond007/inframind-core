#!/usr/bin/env bash
# testbed/credentials.sh — per-machine secrets for the compose stack, kept in .env.
#
#   init   make sure .env holds random Postgres passwords (owner and Grafana), a random
#          Grafana admin password, a random Alertmanager webhook secret and one API user. Values you set yourself are kept;
#          empty ones and the old committed defaults are replaced. Run by `make credentials`.
#   gateway  record the kind network's gateway in .env. The compose API is published there
#          and on 127.0.0.1, so pods reach it and the network does not. Run by `make up`.
#   sync   apply the Postgres passwords to the running container: set the owner's password (the
#          image only reads POSTGRES_PASSWORD when the volume is first created) and
#          create or update the SELECT-only role Grafana logs in with. Run by `make up`.
#   chart-values  print a Helm values document with the chart's secrets, for `helm -f -`.
#
# All are idempotent. Secrets are never printed to a terminal or put on a command line.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/scripts/lib/log.sh"
# shellcheck source=/dev/null
source "$REPO_ROOT/scripts/lib/env.sh"
INFRAMIND_SCRIPT_NAME="credentials"

CONTAINER="${INFRAMIND_POSTGRES_CONTAINER:-inframind-postgres}"

new_secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; } # hex: safe in a DSN, YAML and sed

ensure_secret() { # generate $1 unless it already has a value other than $2, the old default
  local current
  current="$(read_env_key "$1")"
  if [ -n "$current" ] && [ "$current" != "$2" ]; then
    return 0
  fi
  write_env_key "$1" "$(new_secret)"
  log_ok "generated $1 in $ENV_FILE"
}

ensure_api_user() { # one API login for whoever runs this; more can be added, comma-separated
  local name
  [ -z "$(read_env_key INFRAMIND_API_USERS)" ] || return 0
  name="${GITHUB_USER:-$(git -C "$REPO_ROOT" config user.name || true)}"
  if [[ ! "$name" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]]; then
    name="operator"
    log_warn "no GitHub username found (git config user.name); the API user is '$name'"
  fi
  write_env_key INFRAMIND_API_USERS "$name:$(new_secret)"
  log_ok "generated INFRAMIND_API_USERS (user: $name) in $ENV_FILE"
}

init() {
  # Start from the template, so a new .env has every documented key.
  if [ ! -f "$ENV_FILE" ]; then
    (umask 077 && cp "$REPO_ROOT/.env.example" "$ENV_FILE")
  fi
  ensure_secret POSTGRES_PASSWORD inframind
  ensure_secret INFRAMIND_GRAFANA_DB_PASSWORD inframind
  ensure_secret INFRAMIND_GRAFANA_ADMIN_PASSWORD prom-operator
  ensure_secret INFRAMIND_ALERT_WEBHOOK_SECRET dev-secret
  ensure_api_user
}

gateway() {
  local addr
  addr="$(kind_gateway)"
  if [ -z "$addr" ] || ! ip -4 -o addr show 2>/dev/null | grep -qF " $addr/"; then
    log_warn "the kind gateway '${addr:-none}' is not an address of this host; the API stays on"
    log_warn "  127.0.0.1 and the in-cluster Alertmanager and Prometheus cannot reach it"
    addr="127.0.0.1"
  fi
  write_env_key INFRAMIND_KIND_GATEWAY "$addr"
  log_ok "API published on 127.0.0.1 and $addr"
}

sync() {
  INFRAMIND_GRAFANA_DB_PASSWORD="$(read_env_key INFRAMIND_GRAFANA_DB_PASSWORD)"
  if [ -z "$INFRAMIND_GRAFANA_DB_PASSWORD" ]; then
    log_fail "INFRAMIND_GRAFANA_DB_PASSWORD is not set in $ENV_FILE; run: make credentials"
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

chart_values() { # a pipe only: the output holds every secret
  local key password
  if [ -t 1 ]; then
    log_fail "chart-values prints secrets; pipe it into helm -f -"
    exit 1
  fi
  password="$(read_env_key POSTGRES_PASSWORD)"
  echo "secretRef:"
  for key in LLM_API_KEY INFRAMIND_ALERT_WEBHOOK_SECRET INFRAMIND_API_USERS \
    INFRAMIND_ALERTING_SLACK_WEBHOOK_URL; do
    printf "  %s: '%s'\n" "$key" "$(read_env_key "$key" | sed "s/'/''/g")"
  done
  printf "  REDIS_URL: '%s'\n" "$(read_env_key INFRAMIND_CHART_REDIS_URL | sed "s/'/''/g")"
  printf "  POSTGRES_URL: 'postgresql://inframind:%s@inframind-postgres:5432/inframind'\n" "$password"
}

case "${1:-}" in
  init) init ;;
  gateway) gateway ;;
  sync) sync ;;
  chart-values) chart_values ;;
  *) echo "usage: $0 init|gateway|sync|chart-values" >&2; exit 2 ;;
esac
