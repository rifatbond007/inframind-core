#!/usr/bin/env bash
# testbed/obs/install.sh — idempotent install of the observability
# stack (kube-prometheus-stack + Loki + Jaeger) onto the
# `kind-inframind` cluster. Sources the D23-permitted shell helper.
# Run by `make obs`.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRIPTS_LIB="$REPO_ROOT/scripts/lib/log.sh"

# shellcheck source=/dev/null
source "$SCRIPTS_LIB"
# shellcheck source=/dev/null
source "$REPO_ROOT/scripts/lib/env.sh"

INFRAMIND_SCRIPT_NAME="obs-install"

# --- knobs (env-overridable for tests) ---
# CLUSTER_NAME is the *kind cluster name* (what `kind create/delete cluster
# --name` accepts). CONTEXT_NAME is the kubectl context (kind adds the
# `kind-` prefix automatically). They differ: cluster=inframind,
# context=kind-inframind. The Makefile threads TESTBED_CLUSTER_NAME +
# TESTBED_CONTEXT; this script defaults to the standard names if unset.
CLUSTER_NAME="${TESTBED_CLUSTER_NAME:-inframind}"
CONTEXT_NAME="${TESTBED_CONTEXT:-kind-inframind}"
KUBECONFIG_PATH="${TESTBED_KUBECONFIG:-$REPO_ROOT/testbed/.kube/config}"
KPS_CHART_VERSION="${KPS_CHART_VERSION:-55.7.0}"
LOKI_CHART_VERSION="${LOKI_CHART_VERSION:-6.21.0}"
JAEGER_CHART_VERSION="${JAEGER_CHART_VERSION:-3.3.0}"
ALLOY_CHART_VERSION="${ALLOY_CHART_VERSION:-1.13.1}"
MONITORING_NAMESPACE="${TESTBED_NS:-monitoring}"
KPS_RELEASE="${KPS_RELEASE:-kube-prometheus-stack}"
LOKI_RELEASE="${LOKI_RELEASE:-loki}"
JAEGER_RELEASE="${JAEGER_RELEASE:-jaeger}"
ALLOY_RELEASE="${ALLOY_RELEASE:-alloy}"
VALUES_DIR="$REPO_ROOT/testbed/helm-values"
WAIT_TIMEOUT="${OBS_WAIT_TIMEOUT:-600s}"

log_info "observability install"
log_info "  context     : $CONTEXT_NAME"
log_info "  namespace   : $MONITORING_NAMESPACE"
log_info "  values dir  : $VALUES_DIR"
log_info "  versions    : kps=$KPS_CHART_VERSION, loki=$LOKI_CHART_VERSION, jaeger=$JAEGER_CHART_VERSION, alloy=$ALLOY_CHART_VERSION"

# --- pre-flight: kind on PATH ---
if ! command -v kind >/dev/null 2>&1; then
  log_fail "kind not found on PATH. Run: make kind-check"
  exit 1
fi
log_ok "kind $(kind version | awk '{print $2}')"

# --- pre-flight: helm on PATH ---
if ! command -v helm >/dev/null 2>&1; then
  log_fail "helm not found on PATH. Run: make helm-check"
  exit 1
fi
log_ok "helm $(helm version --short)"

# --- pre-flight: cluster reachable ---
if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"; then
  log_fail "kind cluster '$CLUSTER_NAME' not found. Run: make kind"
  exit 1
fi
log_ok "kind cluster '$CLUSTER_NAME' is up"

# --- idempotency: create the namespace once ---
log_info "ensuring namespace '$MONITORING_NAMESPACE' exists"
if ! kubectl --kubeconfig "$KUBECONFIG_PATH" --context "$CONTEXT_NAME" \
     get namespace "$MONITORING_NAMESPACE" >/dev/null 2>&1; then
  kubectl --kubeconfig "$KUBECONFIG_PATH" --context "$CONTEXT_NAME" \
    create namespace "$MONITORING_NAMESPACE"
  log_ok "namespace '$MONITORING_NAMESPACE' created"
else
  log_ok "namespace '$MONITORING_NAMESPACE' already exists"
fi

# --- helm repos (add only if missing) ---
log_info "ensuring helm repos"
helm_repo_add_if_missing() {
  local name="$1"
  local url="$2"
  if helm repo list 2>/dev/null | awk '{print $1}' | grep -qx "$name"; then
    log_ok "  repo '$name' already present"
  else
    helm repo add "$name" "$url" >/dev/null
    log_ok "  repo '$name' added ($url)"
  fi
}
helm_repo_add_if_missing prometheus-community https://prometheus-community.github.io/helm-charts
helm_repo_add_if_missing grafana              https://grafana.github.io/helm-charts
helm_repo_add_if_missing jaegertracing        https://jaegertracing.github.io/helm-charts
# Jaeger 3.3.0 depends on the incubator/cassandra and bitnami/elasticsearch
# sub-charts (gated by provisionDataStore.{cassandra,elasticsearch}). Even
# when we disable those, helm still pulls them to resolve dependencies.
helm_repo_add_if_missing incubator            https://charts.helm.sh/incubator
helm_repo_add_if_missing bitnami              https://charts.bitnami.com/bitnami
helm repo update >/dev/null

# --- install: kube-prometheus-stack CRDs (subchart) ---
# Chart 48+ split the prometheus-operator CRDs out of the main chart
# into a separate subchart (charts/crds in the helm package). The
# main chart's `crds.enabled: true` flag is a leftover from chart
# 47.x and no longer auto-installs the CRDs — you have to install
# the subchart as its own release BEFORE the main chart or the
# operator will fail with `no matches for kind "Prometheus" in
# version "monitoring.coreos.com/v1"`.
#
# Mechanism: the subchart at $CHART_DIR/charts/crds/ ships the 10
# CRD YAMLs (one per kind — Alertmanager, AlertmanagerConfig,
# PodMonitor, Probe, Prometheus, PrometheusAgent, PrometheusRule,
# ScrapeConfig, ServiceMonitor, ThanosRuler) under its own crds/
# directory. Helm 3 auto-loads files under a chart's `crds/` dir
# as `kind: CustomResourceDefinition` resources; we install the
# subchart as its own release so its CRDs are managed independently
# of the main chart (so `helm uninstall kube-prometheus-stack`
# won't drop the CRDs, and CRD upgrades can be done in isolation).
# Ref: https://github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/UPGRADE.md
KPS_CRDS_RELEASE="${KPS_CRDS_RELEASE:-kube-prometheus-stack-crds}"
log_info "installing kube-prometheus-stack CRDs (subchart, release=$KPS_CRDS_RELEASE)"
KPS_CHART_CACHE_DIR="$REPO_ROOT/.cache/kube-prometheus-stack-charts"
KPS_CHART_DIR="$KPS_CHART_CACHE_DIR/kube-prometheus-stack"
if [ ! -d "$KPS_CHART_DIR/charts/crds" ]; then
  log_info "  pulling chart kube-prometheus-stack@$KPS_CHART_VERSION to $KPS_CHART_DIR"
  mkdir -p "$KPS_CHART_CACHE_DIR"
  # `helm pull --untar` extracts the chart into a directory named after
  # the chart (here: kube-prometheus-stack/) inside --untardir. So the
  # crds subchart ends up at $KPS_CHART_DIR/charts/crds/.
  helm pull prometheus-community/kube-prometheus-stack \
    --version "$KPS_CHART_VERSION" --untar --untardir "$KPS_CHART_CACHE_DIR" >/dev/null
fi
# shellcheck disable=SC2086
helm upgrade --install "$KPS_CRDS_RELEASE" "$KPS_CHART_DIR/charts/crds" \
  --kube-context "$CONTEXT_NAME" \
  --kubeconfig "$KUBECONFIG_PATH" \
  --namespace "$MONITORING_NAMESPACE" \
  --wait --timeout "$WAIT_TIMEOUT"
log_ok "kube-prometheus-stack CRDs ready"

# --- resolve the host address kind pods use to reach the InfraMind API ---
# Alertmanager posts to the API on the dev host through the gateway of the `kind`
# docker network. That gateway differs between Docker Engine and Docker Desktop
# (and between hosts), so it is looked up here and substituted for the
# KIND_HOST_GATEWAY placeholder in the values file, instead of being hard-coded.
KIND_HOST_GATEWAY="${KIND_HOST_GATEWAY:-$(kind_gateway)}"
if [[ -z "$KIND_HOST_GATEWAY" ]]; then
  log_fail "could not read the IPv4 gateway of the 'kind' docker network"
  log_warn "  check: docker network inspect kind   (or set KIND_HOST_GATEWAY=<ip>)"
  exit 1
fi
log_ok "kind host gateway: $KIND_HOST_GATEWAY (Alertmanager -> InfraMind API)"
# Per-machine secrets, generated into .env by `make credentials`.
GRAFANA_DB_PASSWORD="$(read_env_key INFRAMIND_GRAFANA_DB_PASSWORD)"
GRAFANA_ADMIN_PASSWORD="$(read_env_key INFRAMIND_GRAFANA_ADMIN_PASSWORD)"
ALERT_WEBHOOK_SECRET="$(read_env_key INFRAMIND_ALERT_WEBHOOK_SECRET)"
for name in GRAFANA_DB_PASSWORD GRAFANA_ADMIN_PASSWORD ALERT_WEBHOOK_SECRET; do
  if [[ ! "${!name}" =~ ^[A-Za-z0-9_-]+$ ]]; then
    log_fail "INFRAMIND_$name in .env is missing or not made of A-Z a-z 0-9 _ -"
    log_warn "  run: make credentials"
    exit 1
  fi
done
KPS_VALUES_RENDERED="$(mktemp)"
trap 'rm -f "$KPS_VALUES_RENDERED"' EXIT
# The sed script comes from stdin, so no secret is ever on a command line.
sed -f - "$VALUES_DIR/kube-prometheus-stack.yaml" >"$KPS_VALUES_RENDERED" <<EOF
s/KIND_HOST_GATEWAY/$KIND_HOST_GATEWAY/g
s/password: GRAFANA_DB_PASSWORD/password: "$GRAFANA_DB_PASSWORD"/
s/adminPassword: GRAFANA_ADMIN_PASSWORD/adminPassword: "$GRAFANA_ADMIN_PASSWORD"/
s/credentials: ALERT_WEBHOOK_SECRET/credentials: "$ALERT_WEBHOOK_SECRET"/
EOF

# --- install: kube-prometheus-stack ---
log_info "installing kube-prometheus-stack chart $KPS_CHART_VERSION"
helm upgrade --install "$KPS_RELEASE" \
  prometheus-community/kube-prometheus-stack \
  --kube-context "$CONTEXT_NAME" \
  --kubeconfig "$KUBECONFIG_PATH" \
  --namespace "$MONITORING_NAMESPACE" \
  --version "$KPS_CHART_VERSION" \
  --values "$KPS_VALUES_RENDERED" \
  --wait --timeout "$WAIT_TIMEOUT"
log_ok "kube-prometheus-stack ready"

# --- install: Loki ---
log_info "installing loki chart $LOKI_CHART_VERSION (single-binary mode)"
helm upgrade --install "$LOKI_RELEASE" \
  grafana/loki \
  --kube-context "$CONTEXT_NAME" \
  --kubeconfig "$KUBECONFIG_PATH" \
  --namespace "$MONITORING_NAMESPACE" \
  --version "$LOKI_CHART_VERSION" \
  --values "$VALUES_DIR/loki.yaml" \
  --wait --timeout "$WAIT_TIMEOUT"
log_ok "loki ready"

# --- install: Jaeger ---
log_info "installing jaeger chart $JAEGER_CHART_VERSION (allInOne strategy)"
helm upgrade --install "$JAEGER_RELEASE" \
  jaegertracing/jaeger \
  --kube-context "$CONTEXT_NAME" \
  --kubeconfig "$KUBECONFIG_PATH" \
  --namespace "$MONITORING_NAMESPACE" \
  --version "$JAEGER_CHART_VERSION" \
  --values "$VALUES_DIR/jaeger.yaml" \
  --wait --timeout "$WAIT_TIMEOUT"
log_ok "jaeger ready"
kubectl --kubeconfig "$KUBECONFIG_PATH" --context "$CONTEXT_NAME" \
  apply -f "$REPO_ROOT/testbed/obs/jaeger-nodeports.yaml" >/dev/null
log_ok "jaeger NodePorts applied (30686 UI, 30317/30318 OTLP)"

# --- install: Alloy (pod logs -> Loki) ---
log_info "installing alloy chart $ALLOY_CHART_VERSION (pod log shipper)"
helm upgrade --install "$ALLOY_RELEASE" \
  grafana/alloy \
  --kube-context "$CONTEXT_NAME" \
  --kubeconfig "$KUBECONFIG_PATH" \
  --namespace "$MONITORING_NAMESPACE" \
  --version "$ALLOY_CHART_VERSION" \
  --values "$VALUES_DIR/alloy.yaml" \
  --wait --timeout "$WAIT_TIMEOUT"
log_ok "alloy ready"

# --- Grafana dashboards shipped with the testbed ---
# Every JSON file in testbed/obs/dashboards/ becomes one key of a ConfigMap
# labelled `grafana_dashboard`, which the kube-prometheus-stack Grafana
# sidecar watches in all namespaces and loads within a few seconds.
DASHBOARDS_DIR="$REPO_ROOT/testbed/obs/dashboards"
log_info "loading Grafana dashboards from $DASHBOARDS_DIR"
kubectl --context "$CONTEXT_NAME" --kubeconfig "$KUBECONFIG_PATH" \
  -n "$MONITORING_NAMESPACE" create configmap inframind-dashboards \
  --from-file="$DASHBOARDS_DIR" --dry-run=client -o yaml \
  | kubectl label --local -f - grafana_dashboard=1 -o yaml \
  | kubectl --context "$CONTEXT_NAME" --kubeconfig "$KUBECONFIG_PATH" apply -f - >/dev/null
log_ok "dashboards loaded (InfraMind / Signals: http://localhost:30300/d/inframind-signals)"

# --- summary ---
log_ok "observability stack is up"
log_info "  kubectl --context $CONTEXT_NAME get pods -n $MONITORING_NAMESPACE"
log_info "  Prometheus  : http://localhost:30090 (NodePort)"
log_info "  Grafana     : http://localhost:30300 (NodePort; admin, password: INFRAMIND_GRAFANA_ADMIN_PASSWORD in .env)"
log_info "  Alertmanager: http://localhost:30093 (NodePort)"
log_info "  Loki ready  : http://localhost:30100/ready"
log_info "  Jaeger UI   : http://localhost:30686 (NodePort)"
log_info "  Jaeger OTLP : localhost:30317 (gRPC), localhost:30318 (HTTP)  (D1)"
log_info "  next: slice 4 -> make boutique (Online Boutique) and make chaos (Chaos Mesh)"
