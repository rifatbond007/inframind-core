# Decision tree — InfraMind

> **Source of truth for WHAT InfraMind is and WHY.** Pairs with [`ARCHITECTURE.md`](ARCHITECTURE.md)
> (the diagram) and [`REPO_LAYOUT.md`](REPO_LAYOUT.md) (where the code lives). This file decides
> things; the others describe the consequences.
>
> Every decision below is **locked** — to change one, append a row to
> [Change log](#change-log-adr-lite) (date, change, trigger, supervisor sign-off when required).
> The hard rules in `CLAUDE.md` (no DL training, no scope creep, no
> invented numbers) are not repeated here; they cannot be overridden by any decision below.
>
> Decisions are numbered `D-NN` or `D-<name>`. Older IDs come first. Proposal deltas stay in the
> change log until supervisor approval, then move into a numbered section here.

---

## D1. Root-cause selection is deterministic

The ranking of candidate root-cause services comes from the graph walk and the scoring formula.
The LLM **never** picks the root cause — it only writes the natural-language summary over the
evidence bundle the ranking produced.

**Trigger to revisit:** supervisor requests an LLM-as-judge ablation for the paper. Revisit, do
not reverse: any ablation that lets the LLM *pick* must be reported as a separate baseline, not as
a change to the system's output.

## D2. Dependency graph orientation and RCA walk direction

The service dependency graph is a native directed graph (`ServiceGraph` in `rca/graph.py`, D21)
with edges **caller → callee**. Failures propagate **callee → caller**. RCA starts at the symptom
service and walks **toward its callees** (deeper into the graph). Do not use “upstream” without
stating which direction you mean.

**Trigger to revisit:** if trace topology cannot be inferred reliably, document the fallback in
the change log and get supervisor sign-off.

## D3. No deep-learning training

Detection is statistical only (Z-score, EWMA, percentile, error-rate spike). No DL model is
trained inside InfraMind. The only learned component in the loop is the dependency graph's edge
weights, and those are computed from traces, not learned.

**Trigger to revisit:** never. Out of scope: D8.

## D4. Baselines freeze while an incident is open

While an incident is in the `OPEN` or `ACKNOWLEDGED` state, the detector does not update the
service's rolling baseline. Otherwise the fault gradually becomes "normal" and the detector
silently stops firing. Baselines resume updating after the incident transitions to `RESOLVED`
or after the configured decay window expires.

## D5. Test app is Online Boutique / OTel Demo, on kind

The system-under-test is Google's `microservices-demo` (Online Boutique) or the OpenTelemetry
Demo (`opentelemetry-demo` / Astronomy Shop). Sock Shop is **not** acceptable — its tracing is
too thin to exercise the Jaeger collector. The cluster is **kind** (Kubernetes-in-Docker), one
node, no cloud.

**Trigger to revisit:** if Online Boutique's repo is archived or its instrumentation is removed,
fall back to OTel Demo. Anything beyond that needs supervisor sign-off.

## D6. Evaluation: ≥12 distinct scenarios × 5 reps, plus a fault-free soak

Every scenario runs **5 times with a fresh seed**. Numbers in the paper are **mean ± std with a
95% confidence interval**. One **fault-free 30–60 minute soak run** exists solely to measure
false-alarm rate (false alarms per hour). The dev/test split is used for detector-weight tuning
only — final numbers come from the held-out test set.

## D7. Six baselines

| # | Baseline | What it does |
|---|---|---|
| 1 | **Raw Alertmanager** | Standard `kube-prometheus-stack` rules, unedited. The floor one can defend. |
| 2 | **Random** | Uniform random service. Sanity check. |
| 3 | **Highest-error-service** | The service with the highest error rate in the incident window. |
| 4 | **Deepest-erroring-span** | The deepest erroring leaf span in the trace. |
| 5 | **PageRank (MicroRCA-style)** | Personalized PageRank on the service-call graph seeded by anomalous services. |
| 6 | **LLM-only** | The LLM receives the same evidence bundle InfraMind produces and is asked to pick the root cause directly. Reported separately; not the system's choice. |

These are the comparison set. Adding or removing a baseline is a D-change.

## D7-Replay. Replay is the reproducibility mechanism

A scenario run is reproducible from `(scenario_id, seed)` because the pipeline is
**signal-time-driven**: detection, correlation, and ranking consume the `Signal` stream's
`ts` values, not the wall clock. `evaluation/runner/replay.py` re-feeds a fixture's
`signals.ndjson` through detection → correlation → ranking and yields a `ResultRow` that
is byte-identical across runs on the same fixture.

**Why:** the bus, the collectors, the freeze coordination, and the chronograph all read
signal time. A fixture pins that signal time, so a replay pins the whole pipeline's
output. The replay is the **only** way to run the harness on a dev box without docker
(it is what `make eval` runs); cluster-backed live runs become a way to *produce*
fixtures, not to score them.

**Alternatives:**

- Wall-clock regression (rely on the timestamp at replay time): rejected because it cannot
  be made deterministic across hosts.
- Mocking the pipeline: rejected because it does not exercise the production path.

**Trigger to revisit:** if any future code path inside detection, correlation, or ranking
starts reading wall time, this decision breaks and a fixture cannot reproduce — that is
itself the bug. The `tests/unit/test_repo_metadata.py` `INFRAMIND_*` env-key list and the
P7 replay integration test are the mechanical reminders.

## D26-Chaos-runtime-blocked. Stress/Network chaos is blocked; PodChaos is the live path

The D2-Chaos-runtime proposal (containerd runtime in `testbed/helm-values/chaos-mesh.yaml`)
remains pending user approval, a `make chaos` re-run, and a `make smoke-testbed` check
that includes a StressChaos injection. Until it lands, StressChaos / NetworkChaos do not
inject against the containerd node — they raise `expected docker:// but got container`.

**Why this PR records the blocker:**

- 6 of the 14 locked scenarios (D6) require StressChaos or NetworkChaos. Leaving them in
  the scenarios folder without a marker would let a future run silently score them as
  zero (a fabricated number).
- P7 makes the blocker an artefact: every blocked scenario file carries
  `# block_status: d2_chaos_runtime_docker` and `status: blocked`. The harness refuses
  such a scenario unless `INFRAMIND_EVAL_ALLOW_BLOCKED=1`, in which case it writes
  rows with `blocked=True` and a *non-fabricated* `detected=False`. The runner's exit
  code is 3 on a refused blocked run.
- The blocked scenarios are P7-mandatory once D2-Chaos-runtime lands; P7's seed corpus
  keeps them written and the tests keep the blocked marker asserted.

**Alternatives:**

- Delete the blocked scenarios from the repo until the runtime lands: rejected because
  D6's "≥12 distinct scenarios" promise then becomes 8 scenarios in dev and 4 in test,
  which would itself break the locked coverage. Writing the blocker preserves the locked
  spec.
- Score blocked scenarios as zero today: rejected (PUKU.md: never invent a number).

**Amendment (2026-11-16): PodChaos `container-kill` is blocked too.** It runs through the
Chaos Mesh daemon like Stress/NetworkChaos. Live, all five dev-02 repeats were accepted by
the API server (and a server-side dry run passed) but the CR reported
`AllInjected=False` / `expected docker:// but got containerd://`, and the recordings held no
fault. dev-02 and test-02 were marked `status: blocked` (later the same day D2-Chaos-runtime
was applied, `container-kill` verified, and dev-02 unblocked; see the change log). `pod-kill` and `pod-failure` go through the
Kubernetes API and were verified to inject the same day. The recorder now refuses to record
a fault it cannot confirm (`AllInjected=True`, or a new observed Deployment generation).

**Trigger to revisit:** D2-Chaos-runtime is approved and `make smoke-testbed` confirms
all six blocked scenarios now replay end-to-end. The harness then drops the
`d2_chaos_runtime_docker` block reason from those files and the 6 become runnable.

**Cross-ref:** `docs/standards/10-evaluation.md` §10.3; `tests/integration/test_evaluation_replay.py::test_blocked_scenarios_all_need_the_chaos_daemon`.

## D9. LLM access is gated by redaction and a local fallback

Before any text leaves the process:

1. Secret-like strings (tokens, passwords, connection strings, bearer headers) are redacted.
2. Pod names, container images, and node names are hashed.
3. The LLM provider is `OPENAI` by default; **`OLLAMA`** is the local fallback (set
   `LLM_PROVIDER=OLLAMA`).

No raw log lines, env vars, or request bodies are sent to the LLM. The validator (see the LLM
explainer agent) re-checks that the LLM's output references entities present in the evidence.

## D12. Sidecars over a sidecar-less pod

Where the system-under-test needs instrumentation the upstream doesn't ship, InfraMind adds a
**sidecar** rather than forking the upstream image. Sidecar images live under
`testbed/sidecars/` and are version-pinned.

**Trigger to revisit:** if the upstream image ships an OpenTelemetry SDK natively, the sidecar
is removed and the change is recorded in the [change log](#change-log-adr-lite).

## D15. Evidence is bundled before ranking, not after

The RCA stage walks the graph from the symptom service toward its callees and **gathers
evidence per candidate** as it goes. Ranking happens on the bundle, never on a score computed
before the evidence is known. This keeps the score explainable and the LLM prompt stable.

## D20. Storage is the source of truth, the bus is the conduit

Postgres holds incidents, evidence, RCA results, and the append-only audit log. Redis Streams
is the conduit between stages — it is **not** a source of truth. If Postgres is unavailable,
the system refuses to acknowledge an incident rather than silently dropping it.

## D21. The service graph is a `ServiceGraph` primitive owned by the RCA worker

The service dependency graph is a single, pinned primitive called `ServiceGraph`. Its shape
is a native directed graph — a small multi-graph with per-edge EWMA state, implemented in
`rca/graph.py` rather than pulled in from NetworkX — with edges `caller -> callee` (D2). The
**authoritative live copy** lives in-memory in the **RCA worker**
(`src/inframind/rca/graph.py`); it is the only consumer on the request path. The cold-start
seed is `RCA_GRAPH_PATH` (default `data/service-graph.json`). Live updates arrive from the
OTel / Jaeger collector over a **pinned Redis stream** named `stream:graph-updates` — a new
pinned key alongside `stream:signals` and `stream:incidents`.

Edges are weighted by `p95_latency_ms * log(call_count)`, exponentially weighted moving
average with α = 0.1 (`INFRAMIND_RCA_EWMA_ALPHA`). An edge is added only after
`INFRAMIND_RCA_MIN_OBSERVATIONS` (default 3) observations. `ServiceGraph.decay()` prunes an
edge that is not re-observed within `2 * INFRAMIND_RCA_DECAY_HALF_LIFE_S`, but nothing in
`src/` schedules it — the worker only snapshots. The on-disk snapshot is taken every 60 s and
on `SIGTERM`. A corrupt snapshot is logged at `ERROR` and replaced by the cold-start path;
the worker never crashes on a bad snapshot.

**Trigger to revisit:** if the project scales to multiple RCA replicas, the watcher
section ownership and the snapshot protocol change. That is a D-change.

## D22. `change_correlation` is the RCA `w4` term, sourced from a K8s API watch

The fourth term of the RCA scoring formula (section 6.4) is `w4 * change_correlation`. The
data source is a single K8s API watch on `Deployment`, `StatefulSet`, `DaemonSet`,
`ConfigMap`, `Secret`, and `HorizontalPodAutoscaler` resources, scoped to the namespaces
listed in `INFRAMIND_WATCH_NAMESPACES`. The watch is run in-process by the RCA worker pod
(no separate `Deployment`).

A change event captures metadata only: the resource kind, the resource name, the service
name (canonical), the revision, the previous revision, and the change time. **No `Secret`
value is ever stored, logged, or sent to the LLM** (D9). The watcher's `Role` extends the
existing read-only `Role` from section 11.5 with `secrets` `get` / `list` / `watch` only —
no write verbs, no `pods/exec`.

The correlation algorithm uses a 30-minute pre-window
(`CHANGE_CORRELATION_PRE_WINDOW_S`, default 1800 s) before `incident.opened_at`, with
recency-weighted soft saturation. The result is a float in `[0, 1]`. The
`change_events` Postgres table is append-only (D20); no `UPDATE`, no `DELETE`.

**Trigger to revisit:** if the project ever scales to multiple RCA replicas, the watcher
becomes a separate `Deployment` with one replica. That is a D-change.

**Implemented 2026-11-20** (`rca/change_watcher.py`; until then `w4` was 0 everywhere, live
and in replay, which is why dev-11 missed 5/5). Two clarifications of the filter wording,
pinned in standard 14.2: an `autoscaling/v2` HPA has no `.spec.replicas`, so HPA scaling is a
change of `.status.desiredReplicas`; and Secrets are watched as `PartialObjectMetadata`, so the
watcher never receives `.data`: a Secret counts as changed when its `resourceVersion` moves
while its labels and annotations do not. Live recordings copy the stored change log into each
fixture (`changes.json`), and replay ranks with it (a D7-Replay extension).

## D23-Scripts. A new top-level `scripts/` directory is permitted for dev-time tooling

A top-level `scripts/` directory is permitted. It holds dev-time tooling — today the
remote-host helpers `codespace.sh`, `codespace.mk`, `remote.mk` and `lib/log.sh`. The three
pre-commit enforcement hooks of D24 were to live here but **were never written**. The
directory is **not part of the runtime**: it is excluded from the Docker image, the Python
package, the Helm chart, and the testbed manifests. It is owned by the testbed-engineer
(Rifat) by default; a different owner can be set in `CODEOWNERS`.

**Trigger to revisit:** if a non-dev-time script ever needs to land under `scripts/` (e.g.
a runtime installer), the directory's scope changes. That is a D-change.

## D24-Hooks. Three pre-commit hooks enforce the standards — **specified, not implemented**

Three pre-commit hooks are **required by this decision but have never been written**:

- **`check_imports.py`** would enforce the dependency DAG (section 1.3). Per-line
  `# noqa: dag-violation` is the documented exemption, matching the existing `noqa`
  discipline. The DAG is enforced today by `tests/unit/test_module_dag.py`, not by a hook.
- **`check_commit_message.py`** would enforce the trailer ban (section 8.2.1). D25 pins the
  shape-based rule (`<username>@users.noreply.github.com` plus a denylist of AI tool names),
  not a per-person allow-list.
- **`check_progress.py`** would enforce the PROGRESS.md row requirement (section 8.4). A
  code-touching commit must touch `docs/PROGRESS.md` in the same commit, or the most
  recent row in `PROGRESS.md` must be dated within `PROGRESS_GRACE_DAYS` (default 7).

None of the three exists in `scripts/`, and none is wired into `.pre-commit-config.yaml` or
`.github/workflows/ci.yml`. When they are written, all three run locally (first line of
defense) and in CI (second line), and the rollout is staged: each hook lands in `--simulate`
mode for one week before flipping to enforce.

**Trigger to revisit:** adding a fourth hook or weakening an existing one is a D-change.

## D25-Author. The commit author is a GitHub username, never a display name, with no AI co-authorship

The `git config user.email` field on every commit in this repo is the
author's **GitHub `noreply` email** (`<username>@users.noreply.github.com`).
The `git config user.name` field is the **local-part of that email** — the
GitHub username, lowercase, exactly as it appears on the user's GitHub
profile. The roster is not pinned here: any team member's noreply email
satisfies the rule, so adding a member, retiring one, or rotating the team
requires no change to this file or the enforcement hook. A display name in
the `name` field is rejected.

The `Co-Authored-By:` trailer form is forbidden for **any** entity other
than a verified human pair-commit by the team. AI tooling that auto-appends
`Co-Authored-By:` trailers (Claude Code, Puku-CLI, Cursor, GitHub Copilot,
Codex, JetBrains AI, and any name matching `*<bot>*`) is rejected. Both rules are
enforced by review: the `check_commit_message.py` pre-commit hook (D24) that would
verify them mechanically **has not been written**. Its rule would be a regex pattern
on the `<username>@users.noreply.github.com` shape plus a denylist of known AI tool
names, not a per-person list.

**Why:** the audit log (`docs/PROGRESS.md` "who" column, `git log --format='%an %ae'`,
GitHub's contributor graph) must agree on who wrote what. The `noreply` email
is the only identity GitHub proves; a display name can be changed in profile
settings at any time, and is not part of the noreply attestation. The
mechanical check `user.name == email_localpart` is the proof, and it scales
to any team size. The `Co-Authored-By:` rule exists because tool auto-trailers
are noise: the author is the human, the tool's role is recorded in the
commit body when it is interesting (e.g. `Reviewed by Rifat; the change
itself was authored with assistance from ...`).

**Trigger to revisit:** moving to a richer authorship model (e.g. GPG-signed
commits, SSH signing, or a different noreply attestation) is a D-change.

## D27-InProcessAlertingLlm. Alerting and the LLM explainer stay in-process

The Helm chart ships **four** Deployments — `api`, `ingestion`, `detection`,
`rca` — not the seven that a stage-per-Deployment reading of `standard 11`
section 11.2 implies. Two stages are folded into processes that already
exist:

- **Alerting** runs inside the `api` process, as `api.app`'s `AlertRouter`.
  The Alertmanager webhook *is* the alert sink, so a separate Deployment
  would have to be reachable from the api anyway; the router is
  constructed there and dispatched synchronously from the webhook handler.
- **The LLM explainer** runs inside the `rca` worker, as a synchronous
  `llm.explain()` call between ranking and evidence bundling. D1 already
  makes the LLM presentation-only, so there is no independent scaling axis
  that a separate Deployment would buy.

`ingestion` is a single Deployment carrying three containers (the
prometheus, loki, and jaeger collectors) because all three poll the same
observability-stack pods and share one failure domain, one ServiceAccount
token, and one scheduling decision.

**Why:** a Deployment is a failure domain, not a stage label. Two
Deployments that must be co-scheduled, share a ServiceAccount, and have no
independent scaling or failure requirement are one Deployment with extra
configuration. The chart that ships seven would carry two pods whose failure
is a *false* signal — a replica whose crash means nothing because its
neighbour does the same work in the same process. That inflates the
"pods healthy" reading of `kubectl get pods` with nodes that carry no
information, which is the same misread the `coverage` block in
`evaluation/report.py` exists to prevent on the numbers side.

**Trigger to revisit:** a production requirement that gives either stage an
independent lifecycle — separate LLM autoscaling because explainer latency
is the incident-response bottleneck, or alerting backpressure because a
slow sink must not hold an api worker — is a D-change. That requirement
does not exist at `kind` scale, and inventing the seam before it is needed
would be speculative.

**Amended by D28:** alerting now runs in the `rca` process next to the
explainer (the api's `AlertRouter` was constructed but never dispatched).

## D28-CompositionRoot. `inframind.main` wires RCA → LLM → alerting → storage

The deployed `rca` process runs `python -m inframind.main`, the one module
allowed to import `rca`, `llm`, `alerting` and `storage` together. It is the
RCA worker of `inframind.rca.worker` plus an injected `on_analysis` hook
(`IncidentPipeline`) that, for every ranked incident revision:

1. writes the incident, its ranked candidates and their evidence to Postgres
   (`write_incident`, D20);
2. when an alert is due (`AlertRouter.should_dispatch`: first time, severity
   escalation, or after the dedup window), calls `llm.explain` and stores
   the summary plus an `llm_summary` audit row (`record_summary`);
3. dispatches the alert and stores one `alerts` row per sink outcome plus an
   `alert` audit row (`record_alerts`).

The `rca` package still imports only `common`; `tests/unit/test_module_dag.py`
pins `main` as the only root module that may join `rca` with the post-RCA
layers. The hand-off stays in-process with no new stream key (standard
06b.4); a storage failure leaves the incident pending on the bus, so it is
redelivered, re-ranked and stored.

The explainer calls a hosted OpenAI-compatible API (Groq on the testbed:
`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`). `INFRAMIND_LLM_OLLAMA_FALLBACK`
turns the D9 local fallback off on hosts that cannot run a model; then a
missing key or a failed call degrades to the deterministic template summary.
D9's fallback stays supported and on by default.

**Why:** standard 06b.4 puts the RCA worker, the explainer and the alert
router in one process with the caller persisting the outcome, but the
module DAG (standards 01 §1.3) lets no package import all four, so nothing
ever called them together: the live pipeline ranked incidents and stored
none of them. A root module is the smallest seam that composes them without
loosening any package's edges.

**Trigger to revisit:** an LLM latency or cost profile that makes the
synchronous call hold up ranking, or a requirement for durable RCA results
across crashes (both would justify a stream key, which is a D-change).

**Amendment (2026-11-16, summary refresh):** once an incident has a stored
summary, the pipeline re-explains it, without sending an alert, when the
top-ranked service changes and once when the incident resolves. Each
`llm_summary` audit row records the `reason`, `revision` and `primary` the
summary describes. **Why:** on the live testbed one incident's ranking moved
from adservice (revisions 1-2, summarised and alerted) to frontend
(revisions 10-11), and the stored `summary_text` still named adservice: the
incident record contradicted itself. D1 is unchanged: the LLM still only
describes the ranking it is given. Cost: one extra call per change of the
top candidate plus one at resolve; no extra alerts.

## D29-PodReplacement. A new pod for an established service is an anomaly

`detection/pod_replacement.py` adds a fifth detector, `pod_replaced`. Per
service it remembers the pods its Prometheus signals came from
(`attrs.labels.pod`) and fires once, severity `warning`, when a new pod
appears for a service watched for at least `warmup_s` (300 s) while another
pod of that service was seen within `pod_ttl_s` (1800 s). It is an event rule
on a statistic the collectors already ship, with no training (D3) and no
baseline to freeze (D4).

**Why:** on the live testbed a frontend pod-kill produced no incident. The
pod was replaced within seconds; CPU and memory read lower and alert upward
only, the restart counter belongs to the old pod, and the frontend logged one
error. Four of the twelve runnable scenarios are pod-kills, so without this
signal they could only be scored as misses.

**Evidence:** on the recorded quiet-cluster fixture (3516 real samples) it
reports exactly the three frontend replacements the smoke tests caused and
nothing else; the CPU/memory detectors still report nothing there.

**Trigger to revisit:** a testbed with more than one replica per Deployment
(scaling up would then fire), or the evaluation showing it as a false-positive
source in the soak run.

## D30-CallErrorAttribution. A failing call counts against the service it called

**Status: APPROVED (user and supervisor sign-off, 2026-12-07).**

1. `detection/call_error.py` adds a sixth detector, `call_error`: the `error_spike`
   count spike, keyed by the **callee** of failing Jaeger client spans (the gRPC service in
   `operation`, `pkg.FooService/Method` -> `fooservice`, accepted only for a service already
   seen in some signal). Each anomaly records the `caller`.
2. RCA reads every `call_error` anomaly as an observed failing call `caller -> callee` and
   walks it as an edge for that incident only (never written into the `ServiceGraph`, D21),
   with full confidence (the detector fires only after `min_count` failures).
3. A candidate reached from several symptoms keeps its **deepest** depth, not its
   shallowest: failures travel callee -> caller (D2), so a service below another anomalous
   service explains it even when it is anomalous itself.

**Why:** dev-01 (cartservice pod-kill), 5 clean live repeats: InfraMind ranked frontend,
the symptom, first every time (top-1 0/5) while the `deepest_error_span` baseline scored 4/5
by following frontend's failing `CartService/GetCart` calls. cartservice emits no traces, so
the graph has no frontend -> cartservice edge, `error_spike` counted those failures against
frontend, and once a killed callee was itself a symptom the shallowest-depth rule gave it
depth 0 and it tied with its caller. With the three changes: top-1 5/5 on the same recordings.

**Risk:** tuned on one dev scenario. It must hold on the other dev scenarios before the test
split is scored once (D6); the test split has not been looked at.

**Trigger to revisit:** a dev scenario where a caller's own bug produces client errors toward
a healthy callee (the deepest-depth rule would then blame the callee).

## D31-CodespaceHost. The testbed may run in a GitHub Codespace

**Status: APPROVED (requested by the user 2026-11-27; supervisor sign-off 2026-12-07).**

The kind testbed and the compose stack may run in a GitHub Codespace instead of the dev
laptop. Nothing about InfraMind, the kind cluster (D5), the chart (D27/D28) or the scenarios
changes: the codespace runs the same `make` targets on more hardware (4 cores / 16 GB by
default, against the laptop's 8 cores / 7 GiB).

1. `.devcontainer/` (new top-level directory, this decision) defines the codespace:
   Docker-in-Docker, sshd, the Makefile's pinned kind/kubectl/helm, the venv, the inotify
   limits `bootstrap.sh` requires, and a D25 git identity.
2. `make remote-on` (laptop) forwards every other target to the codespace through
   `gh codespace ssh` (`scripts/remote.mk`, `scripts/codespace.sh`); the codespace runs the
   **pushed** branch. `make down` in remote mode also stops the codespace.
   `make codespace-ports` forwards the NodePorts so the usual localhost URLs work;
   `make codespace-fetch` copies recorded fixtures back for committing.
3. CI publishes the image to `ghcr.io/rifatbond007/inframind-core` (branch and `sha-` tags)
   after the gates pass; `make image-pull` uses it and builds locally on a miss.

**Why not D8:** D8 rules out *deploying InfraMind* to a cloud (AWS/GCP/Azure) or a VM. Here
the testbed is unchanged and kind-only; only the machine that hosts it is remote.

**Risk:** a host change between recordings changes timing and noise. A scenario's repeats
are recorded on one host, and the host is stated in the threats-to-validity paragraph.
Codespaces stop after at most 4 h without user activity, and the free quota is limited.

**Trigger to revisit:** supervisor rejects remote hosting, or a codespace recording differs
systematically from the laptop's on the same scenario.

## D-Setup. Step 0 only scaffolds the repo

Step 0 (this phase) creates the module skeletons, tooling, CI, and dev compose. No functional
ingestion, detection, RCA, LLM, alerting, or storage code lands in this phase. The K8s testbed
(kind + observability stack + Chaos Mesh) is Step 1 work and lives behind `make up`.

## Out of scope (D8, repeated here for the doc)

No cloud, no VMs, no Datadog/PagerDuty, no auto-remediation, no production scale, no DL training,
no security-fault injection. If a piece of work appears to need any of these, stop and ask.

---

## Change log (ADR-lite)

Format: **ID · date · decision · why · alternatives · status** (`proposed` / `approved by supervisor`)

### Approved

- **D-Setup** · 2026-10-05 · Step 0 only creates skeletons and tooling; no functional code in this phase. K8s testbed lives in `make up` (Step 1). docker-compose covers only Redis and PostgreSQL. Functional code lands phase by phase per `docs/PROGRESS.md`. · Why: verifiable scaffold without violating D3/D5 prematurely. · Alternatives: full stack in Step 0 (rejected). · Status: approved by the team; supervisor follow-up in next sync.

- **D21** · 2026-10-11 · The service dependency graph is a single pinned primitive called `ServiceGraph`, owned by the RCA worker (one replica), with edges `caller -> callee`, weighted by `p95_latency_ms * log(call_count)` over the last 100 samples (α = 0.1 EWMA). Cold-start seed from `RCA_GRAPH_PATH`. Live updates from the OTel / Jaeger collector over the pinned Redis stream `stream:graph-updates`. Edges age out via `GRAPH_DECAY_HALF_LIFE_S`; an edge below `GRAPH_MIN_OBSERVATIONS` is held back. Snapshot every 60 s and on `SIGTERM`; corrupt snapshot -> cold start, never a crash. · Why: the graph is consumed by the RCA walker, the PageRank baseline, the correlation severity classifier, and the LLM evidence bundler — six call sites in total. Without a pinned primitive, every consumer invents its own, and a deviation is a silent scoring bug. The single-writer / single-reader model also satisfies the D6 reproducibility contract: same `scenario_id + seed` -> same `GraphUpdate` sequence -> same in-memory graph -> same ranking. · Alternatives: (a) rebuild the graph on every incident from raw traces — rejected for hot-path latency (1–5 ms per request). (b) Reuse `stream:signals` for graph updates — rejected because `GraphUpdate` has a different shape and a different consumer lifecycle. (c) Store the live copy in Postgres — rejected because the ranker needs O(1) edge access, not a SQL round-trip. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/13-service-graph-contract.md`. · **Amended 2026-12-17:** the graph is native, not a `networkx.DiGraph` (networkx is not a dependency); the tunables are `INFRAMIND_RCA_*`, not `GRAPH_*`; `decay()` is never scheduled; and the correlation severity classifier cannot be a consumer — the DAG forbids `correlation -> rca`. See the "D2/D21/D23/D24 wording corrected" row.

- **D27-InProcessAlertingLlm** · 2026-10-21 · The Helm chart ships four Deployments (`api`, `ingestion`, `detection`, `rca`), not seven. Alerting lives in `api.app.AlertRouter`; the LLM explainer lives in `rca.worker` as a synchronous `llm.explain()` call. `ingestion` is one Deployment with three collector containers. · Why: a Deployment is a failure domain, not a stage label. Neither folded stage has an independent scaling axis (D1 makes the LLM presentation-only) nor an independent failure requirement, so separate Deployments would add two pods to `kubectl get pods` whose health carries no information — the same misread the `coverage` block prevents on the numbers side. · Alternatives: (a) ship seven Deployments as `standard 11` section 11.2 literally reads — rejected as speculative scaffolding for a requirement that does not exist at `kind` scale. (b) split the LLM into a Deployment *and* make the call asynchronous — rejected because D1 makes the summary presentation-only, so an async boundary would buy nothing and cost an extra queue. (c) run the three collectors as three Deployments — rejected because they poll the same observability pods and share a failure domain. · Status: approved by team. Trigger to revisit: independent LLM autoscaling or alerting backpressure. Cross-ref: `docs/standards/11-helm-packaging.md` sections 11.2 and 11.12.

- **D28-CompositionRoot** · 2026-11-10 · `src/inframind/main.py` is the composition root: the `rca` process (compose and Helm) runs `python -m inframind.main`, which is the RCA worker plus an injected `on_analysis` hook that stores every ranked incident revision in Postgres, calls the LLM explainer only when an alert is due, dispatches the alert, and stores the summary, the alert rows and their audit rows. Alerting moves from the api process (where its router was never dispatched) to the rca process, amending D27. The LLM is a hosted OpenAI-compatible API (Groq on the testbed) configured by the `LLM_*` contract names; `INFRAMIND_LLM_OLLAMA_FALLBACK=false` disables the D9 local fallback on hosts that cannot run a model. · Why: no package in the module DAG may import `rca`, `llm`, `alerting` and `storage` together, so the chain standard 06b.4 describes was never wired and live incidents never reached Postgres, the LLM or a sink. A single root module composes them without loosening any package edge; `test_module_dag.py` pins `main` as the only root module that may. · Alternatives: (a) a new `stream:rca-results` key consumed by the api — rejected: a D-change to the pinned streams, contradicts 06b.4, and the api still may not import `llm`. (b) widen the `rca` or `alerting` DAG edges — rejected: it would let the ranker depend on the explainer, the opposite of D1. · Status: approved by the user (Md. Rifat Hossain) 2026-11-10; supervisor review pending. Cross-ref: `docs/standards/06b-storage-and-alerting.md` §06b.4, `docs/standards/07-llm-explainer.md`.
- **D28-amendment (summary refresh)** · 2026-11-16 · An incident that already has a summary is re-explained, without an alert, when its top-ranked service changes and once on resolve; the audit row records `reason`, `revision`, `primary`. · Why: a live incident stored `primary: frontend` with a summary naming adservice (written at revision 1, never refreshed). · Alternatives: (a) re-explain every revision — rejected, one call per revision for no new information; (b) re-alert on every primary change — rejected, it defeats alert dedup; (c) keep the old summary and only flag it stale — rejected, the API would still show a wrong root cause. · Status: approved by the user (Md. Rifat Hossain) 2026-11-16; supervisor review pending.
- **D29-PodReplacement** · 2026-11-16 · A fifth detector, `pod_replaced`, fires once when a service watched for 300 s gets a new pod while a predecessor was seen within 30 min. · Why: a live frontend pod-kill produced no incident (CPU/memory alert upward only, the restart counter is the old pod's), and 4 of 12 runnable scenarios are pod-kills. · Alternatives: (a) report pod-kill misses as they are — rejected, the fault is real and visible in the data the collectors already ship; (b) a new collector query on `kube_pod_created` — rejected, the pod label on existing series carries the same fact with no ingestion change; (c) alert on CPU/memory drops — rejected, P4 ruling 13 showed drops are traffic pauses, not faults. · Status: approved by the user (Md. Rifat Hossain) 2026-11-16; supervisor review pending.
- **D30-CallErrorAttribution** · 2026-11-16 · `call_error` detector (failing client spans counted against the gRPC callee, `caller` recorded); RCA walks those observed failing calls as edges for the incident and keeps each candidate's deepest reach from any symptom. · Why: dev-01 top-1 0/5 (frontend, the symptom, every time) vs `deepest_error_span` 4/5; with D30 5/5 on the same recordings. · Alternatives: (a) collector emits a `GraphUpdate` for client spans to untraced callees — kept as a follow-up: it needs re-recording to evaluate and still leaves the depth tie; (b) a static Boutique call graph — rejected, testbed-specific knowledge in the ranker; (c) reweight the four terms — rejected, the two services tied on every term but depth. · Status: approved by the user and the supervisor 2026-12-07.
- **D2-Chaos-runtime applied** · 2026-11-16 · `testbed/helm-values/chaos-mesh.yaml`: `chaosDaemon.runtime: containerd`, `socketPath: /run/containerd/containerd.sock`, `privileged: true` (chart default), applied with `helm upgrade` only (no demo CRs). Live probe: `container-kill` on shippingservice reached `AllInjected=True`, restart count 1 -> 2, recovered. dev-02 unblocked (7 dev + 6 test runnable); its five fault-free first recordings moved to `evaluation/fixtures/no-fault-dev-02-container-kill-refused/` (never scored). test-02 and the six Stress/NetworkChaos scenarios stay blocked until each is probed live (NetworkChaos also needs host kernel modules). The unused `/var/run/docker.sock` extraMount in `testbed/kind/cluster.yaml` goes on the next cluster re-create. · Status: approved by the user (Md. Rifat Hossain) 2026-11-16.

- **D2/D21/D23/D24 wording corrected** · 2026-12-17 · D2 and D21 said the service graph is a "NetworkX `DiGraph`"; `rca/graph.py` implements it natively and `networkx` is not a dependency. D23/D24 described three `scripts/check_*.py` pre-commit hooks; none were ever written and none is wired into `.pre-commit-config.yaml` or `.github/workflows/ci.yml`. The graph tunables are `INFRAMIND_RCA_*`, not `GRAPH_*`; `ServiceGraph.decay()` is implemented but never scheduled by the worker; `seed_from_signals` is called only from tests. · Why: a documentation-drift audit found nine sites describing a library and a tooling layer that do not exist, plus env-key names no loader reads — a reader following them would install a dependency, set a key that does nothing, or expect a hook that never runs. · Alternatives: (a) leave the wording and keep it on the owner list, as the 2026-12-16 plan did — rejected because the drift is now in nine files, not one. (b) Write the three hooks — rejected as scope creep; that is a separate decision. · Status: wording only; no decision reversed, no code changed. Cross-ref: standards 06, 13, 15; `CLAUDE.md:33`; `docs/standards/README.md`.

- **D22** · 2026-10-11 · `change_correlation` is the pinned algorithm for the RCA `w4` term. Source is a single in-process K8s API watch on `Deployment`, `StatefulSet`, `DaemonSet`, `ConfigMap`, `Secret`, `HorizontalPodAutoscaler` (filtered to `.spec.template`, `.data`, `.spec.replicas` respectively), scoped to `INFRAMIND_WATCH_NAMESPACES`. Captures metadata only — **no Secret values stored**. Correlation uses a 30-minute pre-window (`CHANGE_CORRELATION_PRE_WINDOW_S`) before `incident.opened_at`, with recency-weighted soft saturation, returning a float in `[0, 1]`. The `change_events` Postgres table is append-only (D20). The watcher's `Role` extends the existing read-only `Role` (section 11.5) with `secrets` `get` / `list` / `watch` only — no write verbs, no `pods/exec`. · Why: the `w4` term is named and weighted in section 6.4 but had no algorithm. Without a pinned spec, every implementation invents its own and the D6 reproducibility contract breaks at the `w4` term. The K8s API watch (not the audit log) matches the existing read-only RBAC scope with a minimal extension. · Alternatives: (a) Watch the audit log — rejected for being more privileged than needed. (b) Poll the K8s API on a timer — rejected because polling misses bursts of changes between polls. (c) Use a sidecar — rejected because it adds a new `Deployment` with its own lifecycle for a single consumer. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/14-change-correlation.md`.

- **D23-Scripts** · 2026-10-11 · A new top-level `scripts/` directory is permitted for dev-time tooling only. Currently holds the three pre-commit enforcement hooks (D24). Excluded from the Docker image, the Python package, the Helm chart, and the testbed manifests. Owned by testbed-engineer (Rifat) by default. · Why: the hook scripts are real Python with logic that deserves version control and a README. The alternative (inline as bash in `.pre-commit-config.yaml`) is unmaintainable past ~30 lines. Section 1.6 requires a D-number for any new top-level directory; this is the number. · Alternatives: (a) Hide the hooks under `.githooks/` — rejected because hidden dev-time tooling rots. (b) Put them under an existing dir (`tools/`, `dev/`) — rejected because they are scripts, not tools, and the names are misleading. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/15-enforcement-hooks.md` section 15.3. · **Amended 2026-12-17:** the hooks were never written; `scripts/` holds only the D31 remote-host helpers. See the "D2/D21/D23/D24 wording corrected" row.

- **D24-Hooks** · 2026-10-11 · Three pre-commit hooks are required: `check_imports.py` (enforces the dependency DAG, section 1.3), `check_commit_message.py` (enforces the trailer ban, section 8.2.1), `check_progress.py` (enforces the PROGRESS.md row requirement, section 8.4). All three run locally (first line) and in CI (second line). Rollout is `--simulate` mode for one week per hook before enforcing. Per-line `# noqa: dag-violation` is the documented DAG exemption. The `Co-authored-by:` allow-list is a Python list in `check_commit_message.py` — adding a human co-author is a PR that updates the script. `PROGRESS_GRACE_DAYS` defaults to 7. · Why: the standards have failed silently in past projects because they were enforced by reviewer discipline, not by tooling. The three rules in scope here (DAG, trailers, PROGRESS.md) are the ones that have failed. · Alternatives: (a) Enforce all at once with no rollout — rejected; rollout with `--simulate` is the proven way to surface false positives without blocking the team. (b) Use a third-party hook framework (pre-commit-hooks) — rejected; the rules are InfraMind-specific. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/15-enforcement-hooks.md` sections 15.4–15.6. · **Amended 2026-12-17:** none of the three hooks exists, and the `Co-authored-by:` rule is D25's shape-based one, not a per-person allow-list. See the "D2/D21/D23/D24 wording corrected" row.

- **D25-Author** · 2026-10-10 · The commit `user.email` is the author's GitHub `noreply` email (`<username>@users.noreply.github.com`); the `user.name` is the local-part of that email — the GitHub username, lowercase, never a display name. The mechanical proof is `user.name == email_localpart`. The roster is not pinned: any team member's noreply email satisfies the rule, so joining or rotating the team requires no change to this file or the hook. No `Co-Authored-By:` trailer for any AI tool (Claude Code, Puku-CLI, Cursor, GitHub Copilot, Codex, JetBrains AI, and any `*<bot>*` pattern); the trailer form is reserved for the rare GitHub-UI-generated human pair-commit, whose email must also be a `<username>@users.noreply.github.com` from the team. · Why: the audit log (`docs/PROGRESS.md` "who" column, `git log --format='%an %ae'`, GitHub's contributor graph) must agree on who wrote what. The `noreply` email is the only identity GitHub proves; a display name is unstable and not attested by the email. Pinning a per-person allow-list would force a docs change every time the team rotates; a shape-based rule (email pattern + denylist of AI tool names) does not. Tool auto-trailers are audit-log noise: the author is the human, the tool's role goes in the body when it is interesting. · Alternatives: (a) Keep the display name and rely on the email — rejected because the `noreply` email attests only to the username. (b) Pin a per-person allow-list of `Co-authored-by:` local-parts — rejected because it forces a docs change on every team rotation. (c) Use GPG-signed commits — rejected for this capstone; the `user.name == email_localpart` check is sufficient. (d) Allow `Co-Authored-By:` for tools but mark them as such — rejected because the trailer is hard to filter downstream and the audit log gets noisier. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/08-commit-protocol.md` section 8.2.1; `.claude/agents/quality/code-reviewer.md`.

- **Std-03-service-resolution** · 2026-10-19 · The Alertmanager mapper resolves a signal's `service` from the `deployment` label, then `pod` (via `service_from_pod`), then `service`, then `job`; standard 03 §3.7 previously said `service` first. · Why: the Prometheus Operator stamps `service` with the scrape target's Service, so every pod-level alert from kube-state-metrics carries `service=kube-prometheus-stack-kube-state-metrics` (observed on the live testbed) and would blame the exporter. · Alternatives: keep `service` first and strip the exporter name (brittle, per-exporter). · Status: applied in code and standards 03/04; supervisor sign-off not required (no D-number changed).

- **P4-detection-rulings** · 2026-10-19 · Where the P4 design departs from the earlier standards and agents (full table with evidence: `docs/superpowers/specs/2026-10-19-p4-detection-design.md`): (1) frozen detectors still **score** but do not learn; (2) `freeze(service, ts)` per service; (3) Z-score window is 60 samples, `min_samples=10`; (4) `Anomaly` and the stream `Incident` live in `common/` (DAG), `detection/anomaly.py` re-exports; (5) per-metric absolute and relative std floors replace `std or 1e-9`; (6) state is per `(service, metric)` and counters are scored on their increase; (7) incident states are the surface-map set, "updating" is a `revision` bump; (8) the freeze is a renewable lease of `BASELINE_FREEZE_WINDOW`; (9) P4 ships a minimal per-service tracker because D4 needs incident state; (10) the log detector is a count spike, not a ratio (collectors send no totals); (11) env scheme `INFRAMIND_DETECTION_<DETECTOR>_<PARAM>` plus the existing `BASELINE_FREEZE_WINDOW`; (12) windows and decay use the signal's `ts`, not the wall clock; (13) resource gauges and counters alert **upward only**. · Why: each was a contradiction between the standard, the agent files, the DAG or the data; 11 and 12 follow D6; 5 and 13 are measured on 6244 recorded signals (0.8% false fires on quiet CPU with the 1e-9 floor, 6 of 6 metric anomalies were CPU drops when traffic stopped). · Alternatives: keep the standard's text (a frozen detector that goes silent, a two-sided gauge that alerts on idleness). · Status: applied in code, standards 01/05/10, `surface-map.md` and the detection/correlation agents; no D-number changed, so no supervisor sign-off is required.

- **D2-Chaos-runtime (APPROVED and applied 2026-11-16 by the user; container-kill verified, Stress/NetworkChaos not yet)** · 2026-10-19 · Run chaos-daemon with `chaosDaemon.runtime: containerd` and `socketPath: /run/containerd/containerd.sock`, and drop the `/var/run/docker.sock` `extraMounts` workaround, in `testbed/helm-values/chaos-mesh.yaml` and `testbed/kind/cluster.yaml`. · Why: with `runtime=docker` against a containerd node the daemon rejects every container id (`expected docker:// but got container`), so StressChaos and NetworkChaos never inject; only PodChaos (API-level) works, and the P1 smoke gate tests only pod-kill. NetworkChaos also needs the host kernel modules `sch_netem`, `ip_set_hash_ipport`, `ip_set_hash_net`. · Alternatives: keep the docker shim and rewrite container ids (unsupported). · Status: proposed; needs user approval, a `make chaos` re-run, and a `make smoke-testbed` check that includes a StressChaos injection. **Carried into P7 as [D26-Chaos-runtime-blocked](#d26-chaos-runtime-blocked-stressnetwork-chaos-is-blocked-podchaos-is-the-live-path): the 6 affected scenarios now ship written and marked `blocked`, and the harness refuses to score them.**

- **D7-Replay** · 2026-10-21 · The evaluation harness's reproducibility mechanism is **signal-time replay** from an NDJSON fixture (`evaluation/fixtures/<scenario>/signals.ndjson`), not a cluster-backed re-run. `runner/replay.py` re-feeds a fixture through detection → correlation → ranking and is byte-identical across repeats. The live path (`runner/live.py`) asserts a `kind-*` kubeconfig context, refuses blocked scenarios, and ships with `run_scenario` as `NotImplementedError` pending the fixture recorder. · Why: the pipeline consumes the `Signal` stream's `ts` values end-to-end (D6 property), so pinning signal time pins the whole pipeline's output. Replay is the only path that runs green on a dev box with no docker daemon; live runs become a way to *produce* fixtures, not to score them. · Alternatives: (a) wall-clock re-runs — rejected, not reproducible across hosts. (b) mocking the pipeline — rejected, does not exercise the production path. · Status: approved by team (supervisor sign-off pending next sync). Cross-ref: `docs/standards/10-evaluation.md` §10.2; `tests/integration/test_evaluation_replay.py`.

- **D26-Chaos-runtime-blocked** · 2026-10-21 · While D2-Chaos-runtime is still pending, the 6 Stress/NetworkChaos scenarios (dev-04..07, test-04..05) ship **written and marked blocked** (`status: blocked`, `# block_status: d2_chaos_runtime_docker`). The harness refuses to run them by default (exit code 3); with `--allow-blocked` it writes rows with `blocked=True` and `detected=False`, never a fabricated accuracy. The blocked marker is asserted by a test. · Why: recording the blocker as an artefact (rather than deleting the scenarios or silently scoring them zero) preserves D6's locked "≥12 distinct scenarios" promise while honouring PUKU.md's "never invent a number". · Alternatives: (a) delete the blocked scenarios — rejected, reduces dev to 4 and test to 4 scenarios and breaks the locked coverage. (b) score them as zero — rejected, fabricated number. · Status: approved by team as a P7 deliverable; the underlying D2-Chaos-runtime runtime change is still proposed. Cross-ref: `docs/standards/10-evaluation.md` §10.3; `test_blocked_scenarios_are_all_stress_or_network_chaos`.

- **D22-Impl** · 2026-11-20 · The D22 K8s change watcher is built: in-process in the `rca` process (`rca/change_watcher.py`, list-then-watch over `httpx`, no new dependency), append-only `change_events` table and `GET /change-events` (read-only), seeded back into memory on restart. The compose `rca` container joins the `kind` network with a read-only ServiceAccount kubeconfig (`make watcher-kubeconfig`). Live recordings write `changes.json` per fixture and replay passes it to the ranker; a fixture without one replays with no change events. HPA scaling = `.status.desiredReplicas`; Secrets watched metadata-only (see D22). · Why: replay of dev-11 (a frontend config change) ranked the healthy callee first on all 5 repeats because `w4` was never fed; the watcher was specified but never implemented, so live had the same gap. · Alternatives: (a) synthesise the change event from the scenario YAML in replay only (rejected: uses the scenario spec, not an observation, and the deployed system would still lack `w4`); (b) re-weight `w3`/`w4` (rejected: tuning around a missing input); (c) amend D30 to down-weight a callee with no anomaly of its own (deferred). · Status: approved by the user 2026-11-20 (full option); supervisor sign-off 2026-12-07.
- **D31-CodespaceHost** · 2026-11-27 · The testbed may run in a GitHub Codespace (`.devcontainer/`), driven from the laptop by `make remote-on` (every target forwarded over `gh codespace ssh`; `make down` also stops the codespace); CI publishes the image to `ghcr.io/rifatbond007/inframind-core`. kind, InfraMind, the chart and the scenarios are unchanged. · Why: the 7 GiB laptop is slow with the full testbed. · Alternatives: (a) a cloud VM or managed Kubernetes — rejected, D8/D5; (b) a single-process compose stack — smaller saving, the cluster dominates memory; (c) a 1-node kind cluster — changes the testbed mid-evaluation. · Status: approved by the user and the supervisor 2026-12-07.

### Proposed deviations from the July 2026 proposal (supervisor approval pending)

These are already reflected in `CLAUDE.md` and implementation docs; status moves to **approved**
when the supervisor signs off.

- **D2 (wording)** · Proposal used ambiguous “upstream”; repo locks caller→callee and walk toward callees (see [D2](#d2-dependency-graph-orientation-and-rca-walk-direction) above).
- **D5** · Online Boutique / OTel Demo instead of Sock Shop.
- **D6** · 5 runs per scenario (proposal: 3); fault-free soak; FPR = false alarms/hour on soak.
- **D7** · Stronger RCA baselines + LLM-only baseline.
- **NFR** · Throughput targets (10k logs/s, 5k spans/s) → load-test numbers on the actual machine.
- **Timeline** · Phase 9 (paper, 3–4 weeks); re-baseline dates from real start date.

---

## How a new decision lands

1. Open a `docs/` PR with a new [change log](#change-log-adr-lite) entry (date, change, trigger, sign-off).
2. Update this file if the decision is durable — give it the next `D-NN` section.
3. If the decision changes a public contract (a signal schema, an API endpoint, a scenario
   shape), update `ARCHITECTURE.md` and the relevant module's `README.md` in the same PR.
4. Decisions touching RCA, evaluation, or the testbed need supervisor sign-off before merge.

## How to read this file

Read top-to-bottom on first contact. After that, jump by ID — every other doc links by ID, never
by paraphrase.
