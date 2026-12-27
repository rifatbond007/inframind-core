# scripts/lib/env.sh — read and write single keys of the gitignored .env.
# Source after scripts/lib/log.sh. Used by testbed/credentials.sh, testbed/obs/install.sh and
# testbed/observe_fault.sh.

ENV_FILE="${INFRAMIND_ENV_FILE:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.env}"

read_env_key() { # the last assignment of $1, or nothing
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1
}

write_env_key() { # set $1 to $2 in place, or append it
  # In place, because later lines may expand it (POSTGRES_URL uses ${POSTGRES_PASSWORD}).
  # The value goes through the environment, never a command line.
  local tmp
  tmp="$(mktemp "$ENV_FILE.XXXXXX")"
  KEY="$1" NEW="$2" awk '
    index($0, ENVIRON["KEY"] "=") == 1 { if (!done) print ENVIRON["KEY"] "=" ENVIRON["NEW"]; done = 1; next }
    { print }
    END { if (!done) print ENVIRON["KEY"] "=" ENVIRON["NEW"] }
  ' "$ENV_FILE" >"$tmp"
  mv "$tmp" "$ENV_FILE" # mktemp created it with mode 0600
}

kind_gateway() { # IPv4 gateway of the `kind` docker network: how pods reach this host
  docker network inspect kind --format '{{range .IPAM.Config}}{{.Gateway}} {{end}}' 2>/dev/null \
    | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -n1 || true
}
