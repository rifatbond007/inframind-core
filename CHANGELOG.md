# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Slack alerts: set `INFRAMIND_ALERTING_SLACK_WEBHOOK_URL` to a Slack incoming webhook and each
  alert is also posted there. Off by default; the existing dedup and rate limit apply.
- `make k8lens` (and `make codespace-k8lens` from the laptop): an optional, view-only K8Lens
  dashboard for the kind cluster on http://localhost:3000.

### Security
- All remaining findings of the 2026-12-23 scan addressed; `tests/unit/test_security_regressions.py`
  has a proof per finding. In short: every size, time and count that telemetry, Kubernetes
  objects or the LLM provider can influence is bounded; NUL and lone surrogates are replaced
  before they reach Redis or Postgres; redaction is linear-time and covers quoted, prefixed and
  Basic-auth credentials and the `data:` block of a Secret; an LLM summary must name the
  top-ranked service and carry no links; closed incidents stay closed (409).
- **Breaking (testbed):** every kind and compose port is bound to `127.0.0.1` (recreate the cluster:
  `make kind-delete && make up`, which keeps the stored incidents), Grafana's admin password is generated into `.env`
  (`INFRAMIND_GRAFANA_ADMIN_PASSWORD`), and Chaos Mesh is 2.7.3 with its control server off.
- **Breaking (chart):** `REDIS_URL` and `POSTGRES_URL` moved from `config` to `secretRef`, and a
  `REDIS_URL` without a password is refused. The LLM key and webhook secret now reach the pods;
  they were stored under names the code does not read.
- **Breaking (API):** a request under an unknown host name gets 421; list ingress hosts in
  `INFRAMIND_API_ALLOWED_HOSTS`.
- `/incidents*` and `/change-events` need a login: HTTP Basic with a per-person token from
  `INFRAMIND_API_USERS`. `X-Actor` must be the authenticated user, so audit rows cannot be
  signed with another name. **Breaking** for scripts that called these routes without one.
- The Alertmanager webhook secret is generated per machine instead of committed, and the
  compose API is published on `127.0.0.1` and the `kind` gateway instead of every interface.
- The compose Redis, which has no password, is bound to `127.0.0.1` instead of every
  network interface.
- The compose Postgres no longer has a committed password or a port open to the network.
  `make credentials` (run by `make up`) writes random passwords to `.env`, `make up`
  applies them to the database (existing volumes included), the port is bound to
  `127.0.0.1`, and Grafana logs in with a SELECT-only role over the `kind` docker network.

### Fixed
- Jaeger no longer runs out of memory under load: it keeps the newest 4000 traces, with a 1Gi limit.
- `make smoke-detection` no longer depends on scrape timing: a 120 s burst with 10 clients, and every
  incident snapshot is read.
- `CODEOWNERS` names GitHub accounts that exist, so reviewers are requested automatically.
- `GET /incidents?since=` now takes a timezone-aware ISO 8601 timestamp; a naive one gives
  422. It was sent to Postgres as a string, so every filtered call failed with 503.
- `CHANGE_CORRELATION_PRE_WINDOW_S` (D22) now reaches both rankers; it was parsed and never
  used. The default stays 1800 s, so evaluation results are unchanged.
- `load_eval_params(env)` no longer reads `INFRAMIND_EVAL_SEED` from the process
  environment when a mapping is given.

### Changed
- The Makefile is about half as long. `make status` replaces the six `*-status` targets; removed:
  `test-all` (same as `test`), `smoke-rca`, `boutique-delete`, `chart-package`, `paper` (a stub).
- Behaviour-preserving refactor: shared validation (`common/validation.py`) and worker
  lifecycle (`common/lifecycle.py`) helpers, detector freeze plumbing, and candidate
  building shared by both rankers. Six unused symbols removed. Replay results are
  byte-identical to v0.1.0.
- Second cleanup pass over every module: dead code removed (three exception classes,
  `metrics.content_type`, `detection.config.cooldown_s`, `llm.config.max_retries`,
  `rca.config.max_samples`, two write-only/unused symbols, the api's `alerting_router`
  hook and `deps.get_router`), the two byte-identical bus publishers folded into one
  helper, `storage.get_incident` split into four named row builders, the api's
  `ack`/`resolve` routes folded into one `_transition`, and
  `evaluation.runner.main._run_set` split so no function exceeds ruff's C901 limit.
  Replay results are byte-identical to the pre-refactor baseline.
- Helm chart: the RBAC rules shared by both Roles and the pod-scheduling tail shared by
  all four Deployments moved into `inframind.rbacRules` / `inframind.podScheduling`.
  Six `helm template` renders across value combinations are byte-identical.
- Stale comments corrected where the code had moved on: `testbed/chaos/*.yaml` headers
  now describe what `smoke.sh` actually asserts, `smoke.sh` and standard 09 no longer
  claim the Loki gateway lacks `/ready`, `scripts/.keep` lists the real scripts, and
  `scripts/lib/log.sh` names its real consumers.
- Evaluation-package cleanup, behaviour-preserving: `ReplayInputs`, `ReplayResult`,
  `OnLLMSummary` and `live.list_blocked_reasons` removed (zero callers),
  `replay_run(on_llm_summary=...)` and its swallow-everything branch gone, `_run_one`'s
  never-passed `method` parameter dropped, the four lazy `fixture_dir_for` imports hoisted,
  `scoring.method_kind_of` (an identity map) replaced by the group key's own value,
  `report.write_summary_json` split so its warning logic is one named function, and the
  unread `EvalParams.sets` / `run_ablations` / `extra` fields removed. Those three were
  also mis-cast by `load_prefixed` — `INFRAMIND_EVAL_SETS=dev,test` produced
  `('d','e','v',',','t','e','s','t')` and `INFRAMIND_EVAL_EXTRA=a=b` raised — and standard
  10 documented two of them as working knobs. `replay_run`'s `false_positive` and the
  `ResultRow.notes` column are now documented as what they are (always `False` / never
  written for a fault replay). Replay CSVs are byte-identical.
- The evaluation replay caches each trace once per run (dev eval about 2x faster).
- 16 engineering-process skills vendored into `.claude/skills/` (MIT, agent-skills@109cdfc).

## [0.1.0] — 2026-12-15 — prototype and evaluation (P0–P8)

### Added
- Fault-free soak run (D6): `make eval-live-soak` records a 45-minute window with nothing
  injected (`evaluation/scenarios/soak/`), and `make eval-soak` scores it as false alarms
  per hour, next to the raw Alertmanager alerts in the same window, into `soak.json`.
  `--soak` was accepted before but did nothing.
- `make eval-ablation` now runs the four ablations (no-correlation, no-rca, no-llm,
  no-change-correlation) on every scored fixture and stops with exit code 7 if `no-llm`
  ever decides differently from InfraMind (D1). `--ablation` was accepted before but did
  nothing, and crashed on a missing import.
- Evaluation aggregates report `<metric>_std` (over runs) and `<metric>_ci95` (95% cluster
  bootstrap over scenarios) for top-1, top-3 and MRR (D6). `make eval-all` now includes the
  ablations, so the single test-split run carries them.
- Live incidents are stored in Postgres, explained by a hosted LLM (Groq via an
  OpenAI-compatible API) and alerted, with every LLM call and alert in the audit log (D28).
- `GET /incidents/{id}` returns `summary_text` and `alerts`.
- Grafana dashboard "InfraMind / Signals" (`testbed/obs/dashboards/`), loaded by `make obs`.
- Live evaluation recording: `make eval-live [EVAL_SET=…] [SCENARIO=<id>]` injects each
  scenario's fault on the kind testbed, confirms it took effect, reverts it, and writes one
  compressed fixture per repeat (`evaluation/fixtures/<scenario>/r<k>/`).
- Detector `pod_replaced` (D29): a pod-kill is now detected (a new pod for an established
  service). Detector `call_error` (D30): failing client calls count against the
  service they called.
- Scenarios dev-11 (frontend bad-config rollout, the caller-bug check) and test-09
  (pod-failure on productcatalogservice); first real recordings: dev-01, dev-02.
- Kubernetes change watcher (D22): rollouts, ConfigMap/Secret changes and HPA rescales
  are stored in a `change_events` table, readable at `GET /change-events`, and feed the
  change-correlation term of the RCA ranking live and in replay (`changes.json` per fixture).
- Metrics `inframind_graph_call_latency_seconds` and `inframind_call_errors_total`
  (per `caller`, `callee`): call rate, latency and failing calls of each service-graph edge.
- Grafana dashboard "InfraMind / Incidents" (incidents, root-cause ranking, evidence, LLM
  summary, change events, alerts, service graph); "InfraMind / Signals" redesigned; the
  chart's default dashboards are no longer installed.
- Recordings: dev-03, dev-08, dev-09, dev-10, dev-11; test-01, test-03, test-06, test-07,
  test-08, test-09 (r0).
- Remote testbed host (D31): `make remote-on` runs every make target in a GitHub
  Codespace (`.devcontainer/`); `make down` also stops it; `make codespace-ports`,
  `codespace-logs`, `codespace-fetch`. CI publishes the image to
  `ghcr.io/rifatbond007/inframind-core`; `make image-pull` uses it.
- Final scored evaluation run (D6) in `evaluation/results/final/` and a pre-defence results
  report (`paper/results-report.tex`) whose tables and charts are generated from it by
  `paper/tools/gen_results.py`.

### Fixed
- `make eval-live` with `--dry-run` recorded instead of printing the plan; the baseline wait
  counted signals from before a stack restart.
- `pre-commit run --all-files` rejected the multi-document watcher RBAC manifest.
- `make help` printed no targets (it read an undefined `$(MAKEFILE)`).
- `make eval-live` recorded without traffic when Boutique's load generator was off (its
  default), giving one-edge graphs (test-08, test-09 r0); it now refuses to inject unless the
  baseline holds at least 100 traced calls. New `make loadgen-on|loadgen-off|loadgen-status`.
- The LLM key named `LLM_API_KEY` in `.env.example` and Helm was never read.
- The Docker image shipped no LLM prompt template.
- Acknowledging/resolving an incident failed (`''::jsonb`), and resolved incidents could
  not be read back (`closed_at` unset).
- `make test-all` truncated the live incidents database.
- Permanent false control-plane alerts on kind; ignored Chaos Mesh values; Loki gateway
  rollout deadlock; browser console errors in the testbed UIs.
- Scenario files used Sock Shop names and Chaos Mesh actions that do not exist; they now
  match Online Boutique and are validated on load.
- The RCA process only ever handled revision 1 of each incident (bus dedup keyed on the
  incident id), so stored incidents never updated or resolved.
- Stored LLM summaries could name a different root cause than the stored ranking; the
  summary is refreshed when the top candidate changes and on resolve (D28 amendment).
- Evaluation: every repeat replayed one fixture; the D7 baselines fell back to alphabetical
  order and PageRank copied InfraMind; replay ranked over the ground-truth fault window;
  earlier faults leaked into recording baselines; a refused fault was recorded as a fault.
- Chaos Mesh ran with the docker runtime on a containerd node, so container-kill, stress
  and network faults never injected (D2-Chaos-runtime applied; container-kill verified).
- `make observe-fault` failed with the compose stack up (port 8080).

## [0.0.0] — 2026-10-05 — initial scaffold

### Added
- Repository scaffolding: tooling, CI, dev stack, module skeletons, docs.
- See `docs/PROGRESS.md` for the per-phase roadmap.
