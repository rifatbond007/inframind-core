# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# InfraMind — Project Memory (read this first, every session)

**InfraMind**: Kubernetes multi-signal incident detection + graph-guided root cause analysis (RCA).
BSc capstone, BAIUST CSE. Supervisor: Golam Moktader Nayeem. Goal: working prototype -> evaluation -> thesis report -> research paper.

One-line behaviour: when a fault hits a Kubernetes microservice app, InfraMind says **which service is the root cause, with evidence**, and sends one deduplicated alert.

## Language policy
- Talk to the user in the language they write (Bangla/Banglish is fine).
- Code, comments, commit messages, docs, paper: **English only**.

## Team
| Member | Primary area |
|---|---|
| Md. Rifat Hossain | testbed (kind + observability stack), chaos engineering (Chaos Mesh), evaluation harness, deployment/packaging |
| Abdullah All Moneem | ingestion (Prometheus/Loki/Jaeger/Alertmanager collectors), detection (Z-score/EWMA/error spike), correlation (windowing, dedup, state machine) |
| Rayhan Islam Prome | RCA (graph + ranking + change correlation), LLM explainer (prompts, validator, redaction), alerting (routing, dedup, sinks), storage (Postgres + audit log) |
Everyone writes paper sections. Supervisor (Golam Moktader Nayeem) reviews before any submission.

## Architecture (5 stages)
Ingestion (Prometheus, Loki, Jaeger/OTLP, Alertmanager webhook -> Redis Streams) ->
Correlation + Detection (normalize, time-window, Z-score/EWMA, incident assembler) ->
RCA (dependency graph, evidence aggregator, change correlation, ranking) ->
Explanation + Alerting (LLM summary, dedup, severity router, payload) ->
Storage (PostgreSQL incidents + audit log).

## Locked design decisions (change only via docs/decision-tree.md change log + user approval)
- D1. **RCA is deterministic.** The LLM only summarizes evidence. It never picks the root cause.
- D2. Dependency graph is the native `ServiceGraph` in `rca/graph.py` (no NetworkX) with edges **caller -> callee**. Failures propagate callee -> caller, so RCA starts at the symptom service and walks **toward its callees**. Never say "upstream" without defining it.
- D3. Detection is statistical (Z-score, EWMA, percentile, error-rate spike). No deep learning training (out of scope).
- D4. Baselines freeze while an incident is open (otherwise the fault becomes "normal").
- D5. Test app: Online Boutique (or OpenTelemetry Demo). Not Sock Shop (weak tracing). Cluster: kind only.
- D6. Evaluation: >=12 distinct scenarios, **5 runs each**, mean ± std + 95% CI, a **fault-free soak run** (30-60 min) for false alarms, dev/test split for weight tuning.
- D7. Baselines: raw Alertmanager (standard kube-prometheus-stack rules, not strawman), random, highest-error-service, deepest-erroring-span, PageRank (MicroRCA-style), LLM-only.
- D8. Out of scope: cloud (AWS/GCP/Azure), VMs, Datadog/PagerDuty, ELK, auto-remediation, production scale, DL training, security faults.
- D9. Redact secrets/PII before any text goes to an LLM. Support a local-LLM fallback (Ollama).

## Repo layout
src/inframind/{common,ingestion,detection,correlation,rca,llm,alerting,storage,api}/
tests/{unit,integration,e2e}/ · evaluation/{scenarios,fixtures,results}/
testbed/{kind,helm-values,chaos}/ · deploy/helm/inframind/ · docs/ · paper/ · .claude/

## Commands
Python >=3.11, venv at `.venv`. Makefile uses `python3 -m <tool>`, so activate the venv first.
- `make help` lists every target. CI (`.github/workflows/ci.yml`) runs ruff check/format on `src tests`, `mypy src`, unit `pytest`, a blocking hadolint (as of P8) and a helm lint/package job, so `make lint` + `make test` mirror it.
- Setup: `make install` (editable + dev extras), `make precommit`.
- Gates: `make lint` (ruff check + ruff format --check + `mypy src`), `make format` (auto-fix), `make test` (pytest, config in `pyproject.toml`), `make test-all` (`-m ""`). There is no default marker filter, so `make test` (and CI) also collects `tests/integration/`; each integration test skips when its backend is unreachable, which makes a bare-machine run effectively unit-only. Use `-m "not integration"` for a strict unit run. `make test-all` is currently the same as `make test`, and `tests/e2e/` holds only a README.
- Single test: `python3 -m pytest tests/unit/common/test_bus.py::test_name -q`.
- Integration tests (`tests/integration/`, marker `integration`) need real backends: the compose Redis (`make up` or `docker compose up -d redis`), Postgres (`test_storage_postgres.py`, which runs in a separate `<db>_test` database so it never wipes the live incidents), and an LLM backend (`test_llm_ollama.py`, `test_llm_openai.py`). Each skips when its backend is unreachable.
- Testbed (kind-only; context `kind-inframind`, kubeconfig written to `testbed/.kube/config`, never `~/.kube`): `make up` chains `credentials -> kind -> obs -> boutique -> chaos -> watcher-kubeconfig -> docker compose up` (`watcher-kubeconfig` writes the read-only kubeconfig the compose `rca` change watcher uses, D22); `make down` deletes the cluster and compose volumes; `make smoke-testbed` is the P1 gate (6 checks); per-piece `make kind|obs|boutique|chaos[-status|-delete]`; `make k8lens` (laptop with the cluster in the codespace: `make codespace-k8lens`) starts an optional view-only dashboard on `127.0.0.1:3000`. Tool and chart versions are pinned in Makefile variables; do not bump without re-running smoke.
- Ingestion (P3): run a collector with `python -m inframind.ingestion.{prometheus,loki,jaeger}` and the Alertmanager webhook with `python -m inframind.api.app` (needs `INFRAMIND_ALERT_WEBHOOK_SECRET`; port 8080 is what the in-cluster Alertmanager targets). `make smoke-ingestion` is the live P3 gate (needs `make up`; it pauses the compose `api` while it binds :8080 and restarts it after); `make observe-fault [CHAOS_CR=…]` prints a before/during/after timeline around one chaos fault. Check signals with `docker exec inframind-redis redis-cli XLEN stream:signals` (the host has no `redis-cli`).
- Detection (P4): `python -m inframind.correlation.worker` runs the "Detection + Correlation" stage (`stream:signals` to `stream:incidents`). `make smoke-detection` is the live P4 gate (about 8 minutes, needs `make up`). Detector tunables: `INFRAMIND_DETECTION_<DETECTOR>_<PARAM>`; freeze lease `BASELINE_FREEZE_WINDOW`; incident cooldown `INFRAMIND_CORRELATION_COOLDOWN_S`.
- RCA + LLM + alerting + storage (D28): `python -m inframind.main` is what the `rca` container runs; `python -m inframind.rca.worker` ranks only and stores nothing (debugging). `make smoke-rca` is the fast RCA unit gate (no Redis).
- LLM: an OpenAI-compatible hosted API, Groq on the testbed. Set `LLM_API_KEY` in the gitignored `.env` (compose reads it); `LLM_BASE_URL`/`LLM_MODEL` pick the provider. `INFRAMIND_LLM_OLLAMA_FALLBACK=false` (the compose and Helm default) never tries a local model: without a key every summary is the deterministic template. Read stored incidents with `curl -u "$(sed -n 's/^INFRAMIND_API_USERS=//p' .env | cut -d, -f1)" localhost:8080/incidents/<id>` (includes `summary_text` and `alerts`).
- Evaluation (P7, replay-only): `make eval` (dev set, 5 repeats, InfraMind + 6 baselines), `make eval-all` (dev + test with baselines and ablations, the scored-once D6 run; aggregates carry std over runs and a 95% cluster-bootstrap CI), `make eval-soak` (scores the recorded fault-free soak window, `evaluation/scenarios/soak/`: false alarms per hour into `soak.json`, never into the dev/test accuracy; record it once with `make eval-live-soak`, load generator on), `make eval-ablation` (asserts the D1 no-LLM invariant). All wrap `python -m inframind.evaluation.runner.main --set dev|all [--soak|--ablation|--live]`. `make eval-live [EVAL_SET=…] [SCENARIO=<id>]` is human-only, needs `make up`, refuses any context other than `kind-*`, and **records** fixtures (one per repeat, `evaluation/fixtures/<scenario>/r<k>/`) rather than scoring; replay scores them. Hand-written test fixtures live in `tests/fixtures/eval/` and are never evaluated.
- D26 / D2-Chaos-runtime: chaos-daemon runs with the containerd runtime (applied 2026-11-16); `container-kill` verified live, so dev-02 runs. Still `status: blocked` until each is probed live: Stress/NetworkChaos dev-04..07, test-04..05, and test-02. The runner exits 3 on blocked scenarios unless `--allow-blocked`, which writes `blocked=True` rows, never a score. The recorder only records a fault it can confirm took effect; a recording marked `"fault_injected": false` is never scored. Boutique's load generator is 0 replicas by default: `make loadgen-on` about 10 min before `make eval-live`, which refuses to inject with fewer than `min_baseline_graph_updates` (100) traced calls in the baseline (without traffic a fixture's graph has 1 edge, not 5).
- Packaging (P8): `make image` (`inframind:dev`), `make hadolint`, `make chart-lint` (renders to `/tmp/inframind-rendered.yaml`), `make up-app` (image -> kind load -> helm install), `make app-status`, `make helm-uninstall`. `make paper` is still a stub (P9).
- Host needs `fs.inotify.max_user_instances >= 512` for kind (`bootstrap.sh` fails fast otherwise). Dev box is ~7 GiB: the slim 1-control-plane/1-worker profile is the default.
- Remote host (D31): `make remote-on` makes every other target run in a GitHub Codespace (`.devcontainer/`, `scripts/remote.mk`, `scripts/codespace.sh`; needs `gh auth refresh -s codespace`); the codespace runs the pushed branch, `make down` also stops it, `make codespace-ports` / `codespace-logs` / `codespace-fetch` work from the laptop, `make remote-off` undoes it. While remote mode is on (`.inframind-remote.mk` exists), `make lint` / `make test` check the **pushed** branch, not uncommitted laptop changes: gate local work with the direct `python3 -m ruff|mypy|pytest` commands instead. Inside a codespace (`CODESPACES=true`) the Makefile runs normally. CI publishes the image to `ghcr.io/rifatbond007/inframind-core`; `make image-pull` uses it.

## Code architecture (what spans files)
- **Stage handoff is the Redis bus, never direct calls.** Streams are pinned in `common/stream_keys.py` (`stream:signals`, `stream:incidents`, `stream:graph-updates`); renaming one is a D-change. Redis is a length-capped conduit, Postgres is the source of truth (D20). Only Alertmanager ingress is HTTP (API webhook); all other ingestion is collector pull.
- **`common/` is the shared kernel**: `Signal` (frozen pydantic, ULID id, tz-aware UTC `ts` only, lower-kebab `service`, extra fields forbidden), `bus.py`, `ids.py`, `time.py` (use `utcnow()`, never `datetime.utcnow()`), `logging.py` (JSON), `exceptions.py`, `graph_update.py` (`GraphUpdate`, the call edge on `stream:graph-updates`), `collector_state.py` (restart-safe cursors and seen-keys), `redact.py` (secret/PII redaction, D9), `config.py` (dataclass env helpers: `load_prefixed`, `_seconds`), `validation.py` (shared timestamp/attrs validators), `lifecycle.py` (`stop_on_signals`, `wait_or_stop`, `poll_until_stopped`, `redis_url`). Signal shape: `docs/standards/03-signal-schema.md` + the code. `service_from_pod` maps pod names to services: ReplicaSet/StatefulSet suffixes are stripped, DaemonSet and static control-plane pods are kept whole.
- **Bus semantics (`common/bus.py`)**: at-least-once delivery. `publish` XADDs with approximate MAXLEN and silently drops signals whose service is `unknown`. `SignalConsumer` uses consumer groups + XAUTOCLAIM redelivery and a per-group dedup key keyed by `Signal.id`, written after handler success and before ACK. Handler errors leave the entry pending; poison messages are ACKed. Handlers must tolerate a rare double run.
- **Module dependency DAG is a hard rule** (standards 01 section 1.3): `common <- ingestion/detection <- correlation`; `rca` depends only on `common`; `llm` -> `common, rca`; `alerting` -> `common, rca, llm`; `storage` -> `common, correlation, rca`; `api` -> `common, storage, alerting` and is the only importer of FastAPI; `evaluation` -> `common, correlation, detection, rca, llm`. `rca` must never import `llm/alerting/storage/api`. Root modules have their own table: `main` (the D28 composition root) is the only module that may join `rca` with `llm`/`alerting`/`storage`. Enforced by `tests/unit/test_module_dag.py`. No new top-level repo directory without a D-number.
- **Ingestion**: three pull collectors in `ingestion/` (Prometheus per-pod series, Loki warning/error lines, Jaeger spans + `GraphUpdate`), each with a pure mapping function, `poll_once`/`run`, and `runner.run_collector` as entrypoint. A collector must never publish twice and never lose one: cursor + seen-set in `CollectorState`, key marked only after a successful publish, free text redacted before truncation. The Alertmanager webhook is `POST /webhooks/alertmanager` in `api/alertmanager.py` (only `api/` imports FastAPI); it resolves `service` from `deployment`, then `pod`, then `service`, then `job`, because the Prometheus Operator stamps `service` with the exporter's Service.
- **Detection (D3/D4)**: `DetectionEngine` runs six per-service detectors (Z-score, EWMA, error-count spike, p95 regression, pod replacement (D29: a new pod name for an established service), and call errors (D30: failing client spans counted against the gRPC callee, with the `caller` recorded)). RCA walks those observed failing calls as edges and keeps each candidate's deepest reach from any symptom (D30). Baselines freeze while an incident is open, but frozen detectors **keep scoring** (the freeze is a renewable lease), time is the signal's `ts`, a redelivered signal is a no-op, and resource gauges alert upward only. `Anomaly` and the stream `Incident` live in `common/`. `IncidentTracker` groups anomalies across services into incidents (time window, fingerprint dedup, state machine; standard 06c) and renews each open incident's freeze lease once per tick.
- **RCA ownership of the graph (D21/D22)**: `ServiceGraph` lives in the RCA worker; the OTel/Jaeger collector emits `GraphUpdate` on `stream:graph-updates` and never mutates the graph. Change correlation (`w4`) comes from an in-process K8s API watch with a 30-min pre-window. Details: `docs/standards/13-*.md`, `14-*.md`.
- **Testbed**: Online Boutique v0.10.7 vendored under `testbed/boutique/base` and customised only via `testbed/boutique/patches/` (kustomize). adservice, cartservice, shippingservice and emailservice emit no traces, so the service graph is partial. Chaos CRs in `testbed/chaos/` must pass server-side dry-run.
- **Deployment shape (D27, amended by D28)**: the Helm chart (`deploy/helm/inframind`) ships four Deployments: `api` (`inframind.api.app`, reads incidents back from Postgres), `ingestion` (one pod, three collector containers), `detection` (`inframind.correlation.worker`), `rca` (`inframind.main`). The LLM explainer and the alert router both run in the `rca` process.
- **The post-RCA chain is in-process, not a stream (D28, standard 06b.4)**: `RCAWorker` takes an `on_analysis` hook; `inframind.main.IncidentPipeline` stores every incident revision (`write_incident`), calls the LLM when `AlertRouter.should_dispatch` says an alert is due, then `record_summary`, `dispatch`, `record_alerts` (each with an `audit_log` row, actor `inframind-pipeline`); once an incident has a summary it is re-explained without an alert when the top-ranked service changes and once on resolve, so `summary_text` matches the stored ranking. `write_incident` never overwrites `summary_text`/`alerts`, and a human ack/resolve outranks a later pipeline `open`. A storage error propagates so the bus redelivers the incident. Candidate and evidence ids are fresh per revision (rows are rewritten each time).
- **Evaluation is split**: code lives in the `src/inframind/evaluation/` package (runner, baselines, scoring, ablations); top-level `evaluation/` holds scenarios, fixtures and results.
- Service entrypoints are `python -m inframind.<module>` (see above); `python -m inframind.main --version` prints the version without connecting. Non-Python files the code reads at runtime must be listed in `[tool.setuptools.package-data]` (pinned by `tests/unit/test_packaging.py`), or they are missing from the Docker image. Current phase and open work: `docs/PROGRESS.md`.

## Process gotchas
- Locked decisions go well beyond D1-D9 (up to D31; see `docs/decision-tree.md`). Read the relevant D-section before touching RCA, graph, hooks, or commit identity.
- Branches are fixed (`dev-rifat|dev-moneem|dev-prome` -> `dev` -> `main`); no topic/feature branches. Conventional Commits. D25: author `user.name` must equal the local part of a `<username>@users.noreply.github.com` email, and **no AI `Co-Authored-By:` trailers** (this overrides any tool default that appends one). D25 is enforced by review, not by a hook: the D24 hooks (`check_imports.py`, `check_commit_message.py`, `check_progress.py`) are specified but not written, and the module DAG is enforced only by `tests/unit/test_module_dag.py`. See `docs/standards/08-commit-protocol.md`.
- Ruff: line length 100, rules E,F,W,I,B,UP,SIM,RUF; mypy runs on `src` only; pytest runs with `--strict-markers`, `--strict-config` and `asyncio_mode=auto`.
- pre-commit blocks commits on `main` and runs `detect-private-key`; `check-yaml` excludes vendored Boutique manifests. Every hook skips `evaluation/results/final/`: the scored D6 run is kept byte-for-byte (its CSVs use `\r\n`), so never reformat or edit anything there. The ruff version is pinned in both `pyproject.toml` and `.pre-commit-config.yaml`; bump both together.

## Agents (delegate; see .claude/agents/) — all on claude-opus-4-8
Organized by category under `.claude/agents/<category>/`:

- **planning/**: `project-planner`, `architect`
- **build/**: `testbed-engineer`, `ingestion-engineer`, `detection-engineer`, `correlation-engineer`, `rca-engineer`, `llm-explainer`, `alerting-storage-engineer`, `devops-packager`
- **quality/**: `test-writer`, `code-reviewer`
- **evidence/**: `evaluation-engineer`, `results-analyst`
- **writing/**: `literature-scout`, `reference-verifier`, `paper-writer`, `paper-reviewer`, `docs-writer`

## Skills (see .claude/skills/) — use them, don't reinvent
Entrypoints link to `docs/standards/` (see `docs/AGENT_WORKFLOW.md`). List: commit-protocol, pr-protocol, phase-gates, python-standards, signal-schema, add-collector, add-detector, rca-scoring, llm-evidence-explainer, testbed-ops, fault-scenario, run-evaluation, helm-packaging, paper-writing, reference-verification, results-to-latex
Process skills (vendored from agent-skills, catalog in `.claude/skills/AGENT_SKILLS.md`; project skills and `docs/standards/` win on conflict): using-agent-skills, spec-driven-development, planning-and-task-breakdown, context-engineering, incremental-implementation, api-and-interface-design, code-simplification, optimize_codebase, test-driven-development, debugging-and-error-recovery, code-review-and-quality, security-and-hardening, performance-optimization, documentation-and-adrs, deprecation-and-migration, ci-cd-and-automation

## Agent workflow
Follow [`docs/AGENT_WORKFLOW.md`](docs/AGENT_WORKFLOW.md): read progress, pick one agent, load its skill, work on `dev-rifat` / `dev-moneem` / `dev-prome`, gates green, then commit. Skills point at `docs/standards/`. Phase checklists: `phase-gates` skill.

## Definition of Done (any task)
1. Code + type hints + docstrings on public functions. 2. Unit tests written and passing. 3. `make lint` clean.
4. docs/PROGRESS.md updated. 5. Committed per `commit-protocol`. 6. For anything touching RCA/eval: reproducible from a scenario id + seed.

## Hard rules
- Never commit secrets, `.env`, kubeconfigs, or datasets >5 MB. Never `--no-verify`, never force-push, never push to `main` directly.
- kubectl/helm only against `kind-*` contexts.
- Never invent a number, citation, or result. Paper numbers come only from `evaluation/results/`.
- Do not expand scope beyond D8. If a task needs it, stop and ask.
- Before big work, read `docs/PROGRESS.md` and `docs/decision-tree.md`. After work, update `docs/PROGRESS.md`.
- When unsure about a requirement, ask one focused question instead of guessing.
