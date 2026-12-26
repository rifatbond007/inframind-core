# 9. Testbed ops — bring up, verify, tear down, hard rules
> standards · Process · InfraMind. Pairs with the `testbed-ops` skill in `.claude/skills/testbed-ops/SKILL.md`. This file is the rationale and the common-issue index.

## 9.1 Bring up — the single command

```bash
make up
```

`make up` is `credentials kind obs boutique chaos watcher-kubeconfig` followed by
`docker compose up -d`. The Postgres passwords are random per machine: `credentials`
writes them to `.env`, and `make up` applies them to the database, including a volume created
earlier. Postgres and Redis are published on `127.0.0.1` only; the API also on the
`kind` network's gateway, where the in-cluster Alertmanager and Prometheus reach it. The same step
generates the webhook secret and your API login (`grep ^INFRAMIND_API_USERS= .env`).
It brings up, in order:

1. **`kind` cluster** — 1 control + 1 worker (`inframind`; context `kind-inframind`), via
   `testbed/kind/bootstrap.sh`. The slim default targets 7-8 GiB hosts (see
   `testbed/README.md` section 7). The `make testbed-full` profile (commented out in the
   Makefile; uncomment it on a 16+ GiB host) runs 2c2w.
2. **`make obs`** — `testbed/obs/install.sh` installs four charts into `monitoring`, in this
   order: the kube-prometheus-stack **CRD subchart**, kube-prometheus-stack (Prometheus +
   Alertmanager + Grafana), Loki, Jaeger (allInOne), then Grafana Alloy as the pod-log shipper.
3. **`make boutique`** — `kubectl kustomize testbed/boutique | kubectl apply -f -`. The vendored
   Online Boutique v0.10.7 is the system under test. Its load generator is **0 replicas** in the
   slim profile; `make loadgen-on` turns it on about 10 minutes before a recording.
4. **`make chaos`** — `testbed/chaos/install.sh` installs Chaos Mesh, then applies the five
   baseline chaos CRs.
5. **`make watcher-kubeconfig`** — `testbed/kind/watcher-kubeconfig.sh` writes the read-only
   kubeconfig the compose `rca` change watcher uses (D22).
6. **Docker Compose** — Redis 7 and PostgreSQL 16, then the eight services in
   `docker-compose.yml` (`inframind-net`).

The order matters: dependencies must be up before dependents. `make obs` needs the cluster;
`make boutique` and `make chaos` both depend on `kind`.

**InfraMind itself is not part of `make up`.** `make up-app` layers it on top of a running
testbed — `image` → `image-load` → `helm-install` (`helm upgrade --install inframind
deploy/helm/inframind --namespace inframind --create-namespace --set image.tag=$(APP_TAG)
--wait --timeout 5m`). `make app-status` shows the resulting Deployments and pods, and
`make helm-uninstall` removes them. The Makefile comment is explicit that `make up` is
unchanged by P8.

**Optional:** `make k8lens` starts the K8Lens dashboard on `127.0.0.1:3000` with a view-only
account (`testbed/k8lens/rbac.yaml`: no Secrets, no exec). It has no login, so never publish it on
another address or give it the admin kubeconfig. See `testbed/README.md`.

### Remote host (D31)

The same bring-up can run in a GitHub Codespace: `make remote-on` writes
`.inframind-remote.mk`, from then on every target except the `codespace-*` / `remote-*` ones is
forwarded to the codespace as one `make` call, and `make down` also stops the codespace. The
procedure, secrets and limits are in `testbed/README.md` section 7b. The codespace runs the
**pushed** branch, so push before `make remote-on`. Record all repeats of one scenario on one
host.

## 9.2 Verify

```bash
make smoke-testbed
```

`testbed/smoke.sh` runs six checks, and prints `P1 -> P2 gate: 6/6 checks passed` on success.
Its exit code is the gate — a non-zero exit means `make down` and start over, not
investigating mid-state.

| Check | What it asserts |
|---|---|
| C1 `compose` | `inframind-redis` and `inframind-postgres` are `running` or `running (healthy)` per `docker compose ps`. A `running (unhealthy)`, `exited`, `restarting` or `dead` state fails. |
| C2 `pods` | No pod in any namespace is `Pending`, `CrashLoopBackOff`, `ImagePullBackOff` or `Error`. |
| C3 `prom` | `GET http://localhost:30090/api/v1/status/runtimeinfo` is 200 **and** `.status == "success"`. |
| C4 `loki` | `GET http://localhost:30100/loki/api/v1/status/buildinfo` is 200 with a non-empty `.version`. The gateway's nginx proxies `/ready` too (`testbed/helm-values/loki.yaml` `nginxConfig`); the smoke test still uses buildinfo because it proves a worker serves, not just that the gateway is up. |
| C5 `jaeger` | `GET http://localhost:30686/` is 200 and the body contains `<title>Jaeger`. |
| C6 `pod-kill` | Re-creates the `boutique-frontend-pod-kill` PodChaos CR inside its own polling window, then asserts Prometheus sees a **newer** frontend pod (`max(kube_pod_created)`), Loki has logs from **at least 2** distinct frontend pods (killed + replacement) in the last 15 minutes, and Jaeger has at least one `frontend` trace in the last 5 minutes — driven by five requests the check itself sends through a port-forward, because the load generator is scaled to 0. It never asserts the pod's restart counter moved (a pod-kill on a Deployment makes a new pod rather than restarting one), and `Killing` is a Kubernetes event reason, not a log line. |

A green smoke-test is the precondition for any evaluation run. If a component is not ready,
fix the bring-up; do not start the eval. The per-phase live gates that follow are
`make smoke-ingestion` (P3, standard 04 section 4.6), `make smoke-detection` (P4, standard 05
section 5.9) and `make smoke-rca` (P5, unit tests only).

## 9.3 Tear down

```bash
make down
```

Brings everything down and removes volumes. Use this when:

- Switching test app.
- Tearing down the cluster for a CI step.

`make down` is a full reset: it tears down Docker Compose *with volumes*
(`docker compose down -v`) and deletes the kind cluster (`kind delete
cluster`). The Postgres and Redis volumes are gitignored. There is no
`DOWN_VOLUMES` knob — full reset is the only behavior, by design (partial
teardown leaves a half-configured cluster that's harder to reason about
than a clean rebuild).

## 9.4 Common issues

| Symptom | Cause | Fix |
|---|---|---|
| A daemon-path Chaos Mesh fault never injects (`AllInjected=False`, `expected docker:// but got containerd://`) | The chaos-daemon is pointed at a docker socket on a containerd node. | **Already fixed — do not reintroduce the shim.** D2-Chaos-runtime was applied 2026-11-16: `testbed/helm-values/chaos-mesh.yaml` sets `chaosDaemon.runtime: containerd` and `socketPath: /run/containerd/containerd.sock`, with `privileged: true` and `hostNetwork: true`. The chart mounts the parent directory at `/host-run`, so the daemon reads `/host-run/containerd.sock`. The `/var/run/docker.sock` `extraMounts` entry in `testbed/kind/cluster.yaml` is **now unused**; it stays until the next cluster re-create (no restart needed). `make kind` still runs a D2 readiness check that fails loudly if `/var/run/docker.sock` is missing inside the node container — that check is a leftover of the shim and still passes, because the mount is still there. |
| Six Stress/NetworkChaos scenarios stay `blocked` | D2-Chaos-runtime unblocked `container-kill` (verified live: `AllInjected=True`, restart count 1 → 2) but each Stress/NetworkChaos scenario still needs its own live probe. | See D26 and standard 10 section 10.3. NetworkChaos additionally needs the host kernel modules `sch_netem`, `ip_set_hash_ipport`, `ip_set_hash_net` (`sudo modprobe`). |
| Prometheus OOMKilled | The default retention + scrape density is too high. | `testbed/helm-values/kube-prometheus-stack.yaml` already pins `retention: 6h` and `retentionSize: "10GB"`; the header comment lists the further slimming steps (4h / 6GB). |
| Loki OOMKilled | Same. | `testbed/helm-values/loki.yaml` pins `retention_period: 168h` (7 d, a hard cap regardless of the compactor). Reduce ingestion rate; switch to a smaller schema. |
| Jaeger OOMKilled on the slim profile | The allInOne in-memory store grows for as long as the cluster runs. | Restart the pod, or move to the 32 GB `make testbed-full` profile before a long run. |
| Memory pressure on host | Online Boutique + Prometheus + Loki + Jaeger + Chaos Mesh is tight on 16 GB. | 32 GB is recommended for eval runs; the slim 1c1w profile (`testbed/README.md` section 7) targets 7-8 GiB. |
| Port collision on 6379 / 5432 / 9090 / 3100 / 16686 / 9093 | A previous run, a sibling project, or a system service. | Free the port, or edit the docker-compose / Helm values to remap. The testbed's `extraPortMappings` in `testbed/kind/cluster.yaml` are 30090 (Prometheus), 30300 (Grafana), 30093 (Alertmanager), 30100 (Loki), 30686 (Jaeger query) and 30317 / 30318 (Jaeger OTLP gRPC / HTTP). |
| `kubectl` against the wrong context | The default context may not be `kind-inframind`. | Always pass `--kubeconfig testbed/.kube/config --context kind-inframind` — the Makefile pins both on every invocation. Or `kubectl config use-context kind-inframind` for the session. |
| Jaeger shows no traces | The OTel Collector is mis-piped, or the Online Boutique app is not instrumented. | `make boutique` applies `testbed/boutique/patches/tracing.yaml`, which sets `ENABLE_TRACING`, `COLLECTOR_SERVICE_ADDR` and `OTEL_SERVICE_NAME` for frontend, checkout, productcatalog, currency, payment and recommendation. `adservice`, `cartservice`, `shippingservice` and `emailservice` have no upstream OTel support, so the RCA graph is partial by design. |
| Chaos Mesh web UI unreachable | Port-forward needed. | `kubectl port-forward -n chaos-mesh svc/chaos-dashboard 2333:2333 --context kind-inframind` |
| Online Boutique pods pending | Insufficient cluster resources. | Reduce replicas. |

## 9.5 The contexts rule

Every `kubectl` / `helm` invocation in InfraMind runs against a `kind-*` context. Never against
production or a shared cluster. The Makefile threads `--kubeconfig $(TESTBED_KUBECONFIG)
--context $(TESTBED_CONTEXT)` on every `kubectl` and `helm` call, and the testbed kubeconfig is
`testbed/.kube/config`, **not** `~/.kube/config` (D23-Scripts). The alternative is to pass both
flags by hand on every invocation.

**The most-violated rule.** A reviewer who sees `kubectl apply` without a context argument in a
PR rejects it. The repo has shipped against the wrong context once. It will not again.

## 9.6 What never goes in the testbed

- **Real secrets.** The LLM key is read from the host env as **`LLM_API_KEY`** (or
  `OPENAI_API_KEY`, which `llm/config.py` falls back to), and is never committed to a ConfigMap.
  The chart's install path is `--set secretRef.LLM_API_KEY="$LLM_API_KEY"`, which renders a
  Secret — `deploy/helm/inframind/values.yaml` ships it as an empty placeholder. There is no
  `INFRAMIND_LLM_API_KEY`.
- **Real customer data.** Online Boutique is a sample app. It carries no PII.
- **Production-looking ingress.** No public LB. Port-forwards only.

## 9.7 The OS-side checklist (a brief checklist)

Before any evaluation run:

- [ ] `make up` completed without error.
- [ ] `make smoke-testbed` is green (6/6).
- [ ] Chaos Mesh web UI is reachable.
- [ ] The scenario YAML's `seed` is set.
- [ ] No production context is current (`kubectl config current-context`).
- [ ] `make loadgen-on` has been running for about 10 minutes, if the run records a fixture —
      without traffic a fixture's graph has one edge, and `make eval-live` refuses to inject
      (`EvalParams.min_baseline_graph_updates`).

## 9.8 Hard rules

- **`kubectl`/`helm` only against `kind-*` contexts.** Never against the default context. Never
  against a production cluster.
- **Never commit kubeconfigs.** `.gitignore` blocks `kubeconfig*`, `*.kubeconfig`.
- **Bring up down.** If `make up` partially succeeds, `make down` and start over; do not
  investigate mid-state.
- **The smoke-test is the precondition.** No eval run without it.
- **Never point chaos-daemon back at a docker socket.** D2-Chaos-runtime is applied; the
  containerd runtime is the current state, and the shim was what broke every daemon-path fault.

## 9.9 Cross-reference

- **Skill:** `.claude/skills/testbed-ops/SKILL.md`.
- **Compose:** `docker-compose.yml` at the repo root.
- **Helm:** `11-helm-packaging.md` in this set — the InfraMind chart itself.
- **Evaluation:** `10-evaluation.md` in this set — how the testbed becomes numbers.
- **Locked decisions:** `docs/decision-tree.md` — D2-Chaos-runtime (applied 2026-11-16),
  D23-Scripts (the testbed kubeconfig never touches `~/.kube/config`), D26 (the scenarios still
  blocked), D31 (the Codespace host).
- **Live gates:** `testbed/README.md` section 4 lists the P1 → P2 checks; the P3 and P4 gates
  are in standards 04 and 05.
