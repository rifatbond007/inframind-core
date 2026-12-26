#!/usr/bin/env bash
# testbed/k8lens/run.sh — start the optional K8Lens dashboard for the kind cluster.
#
# Applies rbac.yaml (view-only, no Secrets), mints a token for it, writes a kubeconfig to
# testbed/.kube/k8lens/config (gitignored) and runs K8Lens on the `kind` docker network,
# published on 127.0.0.1 only because it has no login. Its telemetry is off. The kubeconfig is
# world-readable because the container runs as uid 1001. Re-run (`make k8lens`) after the token
# expires or the cluster is recreated.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/scripts/lib/log.sh"
INFRAMIND_SCRIPT_NAME="k8lens"

CLUSTER_NAME="${TESTBED_CLUSTER_NAME:-inframind}"
CONTEXT_NAME="${TESTBED_CONTEXT:-kind-inframind}"
KUBECONFIG_PATH="${TESTBED_KUBECONFIG:-$REPO_ROOT/testbed/.kube/config}"
OUT_DIR="${K8LENS_KUBECONFIG_DIR:-$REPO_ROOT/testbed/.kube/k8lens}"
TOKEN_DURATION="${TOKEN_DURATION:-720h}"
PORT="${K8LENS_PORT:-3000}"
# v0.2.0, pinned by digest: the image is third-party and its tags can move.
IMAGE="ghcr.io/codescapes-dev/k8lens-app@sha256:2d06213e821ba3cbb140a89bf5a8fe29ee3b322738acf18cfe66bb93e90449f2"
CONTAINER="k8lens"
NAMESPACE="default"
SA="k8lens-viewer"

case "$CONTEXT_NAME" in
  kind-*) ;;
  *) log_fail "context $CONTEXT_NAME is not a kind cluster; refusing"; exit 1 ;;
esac

kc() { kubectl --kubeconfig "$KUBECONFIG_PATH" --context "$CONTEXT_NAME" "$@"; }

if ! kc version --request-timeout=10s >/dev/null 2>&1; then
  log_fail "no '$CONTEXT_NAME' cluster on this machine; run 'make up' first"
  log_warn "  if the cluster is in the codespace, run 'make codespace-k8lens' instead"
  exit 1
fi

kc apply -f "$REPO_ROOT/testbed/k8lens/rbac.yaml" >/dev/null

# Check the account before handing its token to a third-party image.
check() { kc auth can-i "$@" --as="system:serviceaccount:${NAMESPACE}:${SA}" -A 2>/dev/null || true; }
if [ "$(check list pods)" != "yes" ] || [ "$(check get secrets)" != "no" ] ||
  [ "$(check delete pods)" != "no" ] || [ "$(check get nodes --subresource=proxy)" != "no" ] ||
  [ "$(check create pods --subresource=exec)" != "no" ]; then
  log_fail "the $SA ServiceAccount is not view-only as expected"
  exit 1
fi

token="$(kc -n "$NAMESPACE" create token "$SA" --duration="$TOKEN_DURATION")"
ca="$(kc config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')"

mkdir -p "$OUT_DIR"
umask 022
cat >"$OUT_DIR/config.tmp" <<KUBECONFIG
apiVersion: v1
kind: Config
current-context: ${CONTEXT_NAME}
clusters:
  - name: ${CLUSTER_NAME}
    cluster:
      server: https://${CLUSTER_NAME}-control-plane:6443
      certificate-authority-data: ${ca}
users:
  - name: ${SA}
    user:
      token: ${token}
contexts:
  - name: ${CONTEXT_NAME}
    context:
      cluster: ${CLUSTER_NAME}
      user: ${SA}
KUBECONFIG
chmod 0755 "$OUT_DIR"
chmod 0644 "$OUT_DIR/config.tmp"
mv "$OUT_DIR/config.tmp" "$OUT_DIR/config"

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$CONTAINER" --network kind --restart unless-stopped \
  -p "127.0.0.1:${PORT}:3000" --memory 512m \
  --cap-drop ALL --security-opt no-new-privileges \
  -e TELEMETRY_DISABLED=true -e KUBECONFIG=/kube/config \
  -v "$(cd "$OUT_DIR" && pwd):/kube:ro" "$IMAGE" >/dev/null

# Ready means it can read the cluster, not only that the page loads. The reply holds the
# token, so it is never printed.
for _ in $(seq 20); do
  if curl -fsS -m 10 -X POST "http://127.0.0.1:${PORT}/api/cluster/auto-detect" 2>/dev/null |
    grep -q '"success":true'; then
    log_ok "K8Lens is connected to $CONTEXT_NAME (view only, token valid $TOKEN_DURATION)"
    log_info "open http://localhost:${PORT} and click 'Auto-detect clusters'"
    exit 0
  fi
  sleep 1
done
log_fail "K8Lens did not connect to the cluster; see: docker logs $CONTAINER"
exit 1
