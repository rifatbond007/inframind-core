# InfraMind developer entry point: run `make help` to see the targets.

# Remote mode (D31): after `make remote-on`, targets run in the codespace through scripts/remote.mk.
-include .inframind-remote.mk
ifeq ($(INFRAMIND_REMOTE),codespace)
ifneq ($(CODESPACES),true)
INFRAMIND_FORWARD := 1
endif
endif

ifdef INFRAMIND_FORWARD
include scripts/remote.mk
else

.DEFAULT_GOAL := help

PY ?= python3
PIP ?= $(PY) -m pip
RUFF ?= $(PY) -m ruff
MYPY ?= $(PY) -m mypy
PYTEST ?= $(PY) -m pytest
COMPOSE ?= docker compose

# Tool and chart pins: do not bump one without re-running `make smoke-testbed`.
KIND_VERSION ?= v0.24.0
KUBECTL_VERSION ?= v1.30.0
HELM_VERSION ?= v3.15.4
KPS_CHART_VERSION ?= 55.7.0
LOKI_CHART_VERSION ?= 6.21.0
JAEGER_CHART_VERSION ?= 3.3.0
ALLOY_CHART_VERSION ?= 1.13.1
CHAOS_MESH_CHART_VERSION ?= 2.7.3

# kind prefixes the cluster name with `kind-` to make the context; ~/.kube/config is never used.
TESTBED_CLUSTER_NAME ?= inframind
TESTBED_CONTEXT ?= kind-inframind
TESTBED_KUBECONFIG ?= $(CURDIR)/testbed/.kube/config
TESTBED_NS ?= monitoring
CHAOS_MESH_NS ?= chaos-mesh
CHAOS_TESTING_NS ?= chaos-testing
CHAOS_CR ?= testbed/chaos/network-delay.yaml

CHART_DIR ?= deploy/helm/inframind
APP_NAMESPACE ?= inframind
APP_TAG ?= 0.1.0
GHCR_IMAGE ?= ghcr.io/rifatbond007/inframind-core
GHCR_TAG ?= $(shell git rev-parse --abbrev-ref HEAD 2>/dev/null | tr '/' '-')

EVAL_SET ?= dev
SCENARIO ?=

KUBECTL = kubectl --kubeconfig $(TESTBED_KUBECONFIG) --context $(TESTBED_CONTEXT)
TESTBED_ENV = $(foreach v,TESTBED_CLUSTER_NAME TESTBED_CONTEXT TESTBED_KUBECONFIG TESTBED_NS CHAOS_MESH_NS CHAOS_TESTING_NS,$(v)=$($(v)))
CHART_ENV = $(foreach v,KPS LOKI JAEGER ALLOY CHAOS_MESH,$(v)_CHART_VERSION=$($(v)_CHART_VERSION))
EVAL = $(PY) -m inframind.evaluation.runner.main
# The recorder logs in to the API with the first user in .env.
API_USERS_ENV = INFRAMIND_API_USERS="$${INFRAMIND_API_USERS:-$$(sed -n 's/^INFRAMIND_API_USERS=//p' .env 2>/dev/null | tail -n1)}"

# $(call check_tool,name,pinned version,command that prints the version,install command)
define check_tool
	@if ! command -v $(1) >/dev/null 2>&1; then \
		echo "$(1) not found on PATH. Install:"; \
		echo "  $(4)"; \
		exit 1; \
	fi
	@ver=$$($(3)); \
	echo "$(1) $$ver (expected $(2))"; \
	if [ "$$ver" != "$(2)" ]; then echo "WARN: $(1) version mismatch. Re-install $(2)."; fi
endef

# $(call with_paused,compose services,command): stop the running ones, run, then restart them.
define with_paused
	@running=$$(for s in $(1); do [ -n "$$($(COMPOSE) ps -q --status running $$s 2>/dev/null)" ] && echo $$s; done); \
	if [ -n "$$running" ]; then echo "[$@] pausing compose:" $$running; $(COMPOSE) stop $$running >/dev/null; fi; \
	$(2); rc=$$?; \
	if [ -n "$$running" ]; then echo "[$@] restarting compose:" $$running; $(COMPOSE) start $$running >/dev/null; fi; \
	exit $$rc
endef

.PHONY: help
help: ## show the available targets
	@awk 'BEGIN {FS = ":.*##"; printf "Targets:\n"} \
		/^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

# --- development ---
.PHONY: install precommit lint format test
install: ## install the package in editable mode with dev extras
	$(PIP) install -e ".[dev]"

precommit: ## install the pre-commit hooks
	$(PY) -m pre_commit install

lint: ## run ruff check, ruff format check and mypy
	$(RUFF) check src tests
	$(RUFF) format --check src tests
	$(MYPY) src

format: ## fix lint issues and format
	$(RUFF) check --fix src tests
	$(RUFF) format src tests

test: ## run all tests (integration tests skip when their backend is down)
	$(PYTEST) -q

# --- testbed ---
.PHONY: up down credentials status logs
up: credentials kind obs boutique chaos watcher-kubeconfig ## bring up the full testbed and the compose stack
	@bash testbed/credentials.sh gateway
	$(COMPOSE) up -d --wait postgres
	@bash testbed/credentials.sh sync
	$(COMPOSE) up -d
	@echo "Stack + testbed up. Try: make smoke-testbed"

down: k8lens-delete credentials ## delete the cluster, the compose stack and its volumes (stored incidents too)
	$(COMPOSE) down -v
	@if command -v kind >/dev/null 2>&1; then \
		kind delete cluster --name $(TESTBED_CLUSTER_NAME) --kubeconfig $(TESTBED_KUBECONFIG) || true; \
	else \
		echo "kind not on PATH; skipping cluster teardown. Install it to fully clean up."; \
	fi

credentials: ## write random passwords and secrets to .env (keeps the ones you set)
	@bash testbed/credentials.sh init

status: ## show the cluster's nodes, pods and active chaos faults
	@$(KUBECTL) get nodes -o wide
	@$(KUBECTL) get pods -A -o wide
	@$(KUBECTL) get podchaos,networkchaos,stresschaos -n $(CHAOS_TESTING_NS) || true

logs: ## follow the compose logs
	$(COMPOSE) logs -f

.PHONY: kind-check kubectl-check helm-check
kind-check: ## check the installed kind version
	$(call check_tool,kind,$(KIND_VERSION),kind version | awk '{print $$2}',curl -fsSL https://kind.sigs.k8s.io/dl/$(KIND_VERSION)/kind-linux-amd64 -o ~/.local/bin/kind && chmod +x ~/.local/bin/kind)

kubectl-check: ## check the installed kubectl version
	$(call check_tool,kubectl,$(KUBECTL_VERSION),kubectl version --client --output=yaml 2>/dev/null | awk '/gitVersion:/{print $$2}',curl -fsSLO https://dl.k8s.io/release/$(KUBECTL_VERSION)/bin/linux/amd64/kubectl && install -m 0755 kubectl ~/.local/bin/kubectl)

helm-check: ## check the installed helm version
	$(call check_tool,helm,$(HELM_VERSION),helm version --short | sed 's/+.*//',curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash -s -- --version $(HELM_VERSION))

.PHONY: kind kind-delete watcher-kubeconfig obs boutique chaos chaos-delete
kind: kind-check ## create the kind-inframind cluster
	@$(TESTBED_ENV) bash testbed/kind/bootstrap.sh

kind-delete: k8lens-delete ## delete the cluster only (stored incidents are kept)
	@kind delete cluster --name $(TESTBED_CLUSTER_NAME) --kubeconfig $(TESTBED_KUBECONFIG)

watcher-kubeconfig: ## write the read-only kubeconfig of the rca change watcher (D22)
	@$(TESTBED_ENV) bash testbed/kind/watcher-kubeconfig.sh

obs: credentials kind helm-check ## install Prometheus, Grafana, Alertmanager, Loki, Jaeger and Alloy
	@$(TESTBED_ENV) $(CHART_ENV) bash testbed/obs/install.sh

# `apply -f -` instead of `apply -k`, which some sandboxes block.
boutique: kind ## install Online Boutique, the system under test
	@kubectl kustomize testbed/boutique | $(KUBECTL) apply -f -

chaos: kind helm-check ## install Chaos Mesh and apply the 5 baseline faults
	@$(TESTBED_ENV) $(CHART_ENV) bash testbed/chaos/install.sh

chaos-delete: ## remove all chaos faults (Chaos Mesh stays installed)
	@$(KUBECTL) delete podchaos,networkchaos,stresschaos --all -n $(CHAOS_TESTING_NS) --ignore-not-found

.PHONY: loadgen-on loadgen-off k8lens k8lens-delete
loadgen-on: ## start Boutique's traffic, about 10 min before eval-live
	@$(KUBECTL) -n default scale deploy/loadgenerator --replicas=1
	@$(KUBECTL) -n default rollout status deploy/loadgenerator --timeout=180s
	@echo "loadgen-on: traffic started; wait ~10 min before make eval-live"

loadgen-off: ## stop Boutique's traffic
	@$(KUBECTL) -n default scale deploy/loadgenerator --replicas=0

k8lens: ## start the optional K8Lens dashboard (view only) on http://localhost:3000
	@$(TESTBED_ENV) bash testbed/k8lens/run.sh

k8lens-delete: ## stop and remove the K8Lens dashboard
	@docker rm -f k8lens >/dev/null 2>&1 || true

# --- live gates (need `make up`) ---
.PHONY: smoke-testbed smoke-ingestion smoke-detection observe-fault
smoke-testbed: ## check the testbed (P1 gate, 6 checks)
	@$(TESTBED_ENV) bash testbed/smoke.sh

# This gate and observe-fault bind :8080 themselves, so the compose copies are paused.
smoke-ingestion: ## check the API, the collectors and a real alert (P3 gate)
	$(call with_paused,api,$(PY) testbed/smoke_ingestion.py)

smoke-detection: ## check that a burst becomes one incident and resolves (P4 gate, about 8 min)
	$(PY) testbed/smoke_detection.py

observe-fault: ## show the signals around one fault [CHAOS_CR=testbed/chaos/<file>.yaml]
	$(call with_paused,api ingestion-prometheus ingestion-loki ingestion-jaeger,PY=$(PY) bash testbed/observe_fault.sh $(CHAOS_CR))

# --- evaluation (replay unless the name says live; INFRAMIND_EVAL_* overrides, standard 10) ---
.PHONY: eval eval-all eval-soak eval-ablation eval-live eval-live-soak
eval: ## score the dev set with InfraMind and the baselines
	$(EVAL) --set dev

eval-all: ## score dev and test with baselines and ablations (the scored-once run, D6)
	$(EVAL) --set all --ablation

eval-soak: ## score the recorded fault-free window: false alarms per hour (D6)
	$(EVAL) --soak

eval-ablation: ## score the ablations on the dev set (asserts D1)
	$(EVAL) --set dev --ablation

eval-live: ## record fixtures on the live cluster, run by a human [EVAL_SET=dev|test|all SCENARIO=<id>]
	@$(API_USERS_ENV) $(EVAL) --set $(EVAL_SET) --live $(if $(SCENARIO),--scenario $(SCENARIO))

eval-live-soak: ## record the 45-min fault-free window, run by a human (needs loadgen-on)
	@$(API_USERS_ENV) $(EVAL) --soak --live

# --- packaging (standard 11) ---
.PHONY: image image-pull image-load hadolint chart-lint
image: ## build the inframind:dev image
	docker build -t inframind:dev .

image-pull: ## pull this branch's CI image as inframind:dev, or build it
	@if [ -n "$$GITHUB_TOKEN" ]; then \
		echo "$$GITHUB_TOKEN" | docker login ghcr.io -u "$${GITHUB_USER:-$$USER}" --password-stdin >/dev/null 2>&1 || true; \
	fi
	@if docker pull -q $(GHCR_IMAGE):$(GHCR_TAG) >/dev/null 2>&1; then \
		docker tag $(GHCR_IMAGE):$(GHCR_TAG) inframind:dev && echo "image-pull: $(GHCR_IMAGE):$(GHCR_TAG) -> inframind:dev"; \
	else \
		echo "image-pull: $(GHCR_IMAGE):$(GHCR_TAG) not available; building locally"; \
		docker build -t inframind:dev .; \
	fi

image-load: kind-check ## load inframind:dev into the kind cluster
	kind load docker-image inframind:dev --name $(TESTBED_CLUSTER_NAME)

hadolint: ## lint the Dockerfile, as CI does
	docker run --rm -i hadolint/hadolint:v2.12.0 --failure-threshold warning < Dockerfile

chart-lint: helm-check ## lint and render the Helm chart
	bash $(CHART_DIR)/tests/helm-lint.sh
	helm template inframind $(CHART_DIR) --set secretRef.REDIS_URL=redis://:lint@redis:6379/0 > /tmp/inframind-rendered.yaml
	@echo "chart-lint: rendered to /tmp/inframind-rendered.yaml"

.PHONY: up-app helm-install helm-uninstall
up-app: image image-load helm-install ## build the image and install InfraMind into the cluster

# Secrets come from .env through a pipe, never a command line.
helm-install: SHELL := /bin/bash -o pipefail
helm-install: helm-check ## install or upgrade the InfraMind chart
	bash testbed/credentials.sh chart-values | \
	helm upgrade --install inframind $(CHART_DIR) -f - \
		--kubeconfig $(TESTBED_KUBECONFIG) \
		--namespace $(APP_NAMESPACE) \
		--create-namespace \
		--set image.tag=$(APP_TAG) \
		--wait --timeout 5m

helm-uninstall: helm-check ## remove the InfraMind chart
	helm uninstall inframind --kubeconfig $(TESTBED_KUBECONFIG) --namespace $(APP_NAMESPACE) || true

endif

# Codespace management (D31) always runs on this machine.
include scripts/codespace.mk
