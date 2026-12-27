# 1. Project structure — repo layout, modules, ownership
> standards · Python conventions · InfraMind. Pairs with [`CLAUDE.md`](../../CLAUDE.md) (rules) and [`../decision-tree.md`](../decision-tree.md) (why). This file says where the code lives.

## 1.1 The shape

```
inframind/
├── src/inframind/             # the only place functional code lives
│   ├── common/                # Signal schema, config, logging, stream keys
│   ├── ingestion/             # pull collectors: Prometheus, Loki, Jaeger
│   ├── detection/             # Z-score, EWMA, error spike, latency, pod_replaced, call_error
│   ├── correlation/           # sliding window, dedup, incident state machine
│   ├── rca/                   # graph, traversal, ranker, evidence bundler  (CORE)
│   ├── llm/                   # prompts, validator, redaction, Ollama fallback
│   ├── alerting/              # routing, dedup, payload
│   ├── storage/               # Postgres incident store + audit log
│   ├── api/                   # FastAPI surface — Alertmanager webhook + /incidents
│   ├── evaluation/            # runner, baselines, scoring, ablations, soak  (P7)
│   ├── metrics.py             # the Prometheus metric definitions every stage records into
│   └── main.py                # the D28 composition root the `rca` container runs
│
├── tests/                     # mirrors src layout
│   ├── unit/                  # fast, no external deps (CI runs these)
│   ├── integration/           # needs Redis / Postgres / an LLM backend
│   └── e2e/                   # needs the K8s testbed
│
├── evaluation/                # scenarios, recorded fixtures, results — data, not code
├── testbed/                   # kind + Helm + Chaos Mesh + Online Boutique
├── deploy/                    # Dockerfile + Helm chart for InfraMind itself
├── docs/                      # human-readable docs (this set lives under docs/standards/)
├── paper/                     # LaTeX source
├── scripts/                   # dev-time tooling (D23-Scripts): remote.mk, codespace.sh, lib/
└── .claude/                   # 19 agents + 32 skills (the AI team)
```

**The split to keep straight:** the evaluation *code* is `src/inframind/evaluation/`; the
top-level `evaluation/` directory holds only **data** — `scenarios/` (YAML), `fixtures/`
(recordings) and `results/` (CSVs + JSON). `src/inframind/evaluation/runner/main.py` reads the
first and writes the third.

## 1.2 The rule: one stage, one directory, one owner

```
+---------------------+----------------+-------------------------------------+
| Subpackage          | Pipeline stage | Owner (per CLAUDE.md)               |
+---------------------+----------------+-------------------------------------+
| common/             | Source signal / shared substrate | team       |
| ingestion/          | Stage 1 — collect signals | Moneem                     |
| detection/          | Stage 2a — statistical anomaly detection | Moneem       |
| correlation/        | Stage 2b — group anomalies into incidents | Moneem     |
| rca/                | Stage 3 — graph + ranking + evidence | Prome              |
| llm/                | Stage 4a — summarise evidence | Prome                     |
| alerting/           | Stage 4b — dedup + route + send | Prome                   |
| storage/            | Stage 5 — persist + audit | Prome                         |
| api/                | API gateway — webhook + read API | Prome                  |
| evaluation/         | The P7 harness — measures the pipeline | Rifat        |
+---------------------+----------------+-------------------------------------+
```

**The rule.** A new subpackage is created only when a new pipeline stage appears. A new file in
an existing subpackage is owned by the stage's owner.

## 1.3 Inter-module dependency rules

These are enforced by `tests/unit/test_module_dag.py` — 108 tests over the real source tree, one
per file, driven by its `ALLOWED` and `ROOT_ALLOWED` tables. The test parses each file's AST, so
it catches an import that only exists on a rarely-taken branch.

- **`common/` imports nothing from InfraMind.** It depends only on third-party libraries.
- **`ingestion/` depends on `common/`.** It must not depend on `detection/` or anything downstream.
- **`detection/` depends on `common/`.** It must not depend on `correlation/` or `rca/`.
- **`correlation/` depends on `common/`, `detection/`.** It must not depend on `rca/` — which is
  why the severity classifier cannot read the graph (standard 06c section 06c.6).
- **`rca/` depends on `common/`.** It must not depend on `llm/`, `alerting/`, `storage/`, `api/`.
- **`llm/` depends on `common/`, `rca/`.** It must not depend on `alerting/`, `storage/`, `api/`.
- **`alerting/` depends on `common/`, `rca/`, `llm/`.** It must not depend on `storage/`, `api/`.
- **`storage/` depends on `common/`, `correlation/`, `rca/`.** It must not depend on `alerting/`, `api/`.
- **`api/` depends on `common/`, `storage/`, `alerting/`.** It is the only module that imports
  FastAPI (`test_only_api_imports_fastapi`).
- **`evaluation/` depends on `common/`, `correlation/`, `detection/`, `rca/`, `llm/`.** It may
  **not** reach `alerting`, `storage` or `api` — the harness measures the contribution, not the
  plumbing.
- **Root modules** (`src/inframind/*.py`) sit outside the package table and have their own:
  `__init__.py` imports nothing, `metrics.py` depends on `common/`, and `main.py` (the D28
  composition root) depends on `common/`, `rca/`, `llm/`, `alerting/`, `storage/`. `main` is the
  only module anywhere that may hold the full post-RCA chain
  (`test_only_the_composition_root_joins_rca_with_llm_alerting_or_storage`).

Two coverage tests keep the tables honest: `test_every_source_package_is_covered_by_the_table`
and `test_every_root_module_is_covered_by_the_table` fail the moment a new directory or root
module appears without an `ALLOWED` entry.

The dependency graph is a DAG. There are no cycles. A reviewer must reject any PR that introduces
one.

## 1.4 What lives in `common/`

Only the things that every other stage genuinely needs:

| Module | Purpose |
|---|---|
| `signal.py` | The `Signal` Pydantic model (section 3), `Severity`, `Source`, `normalise_service`, `UNKNOWN_SERVICE`. |
| `config.py` | Dataclass env helpers: `load_prefixed` builds a layer's tunables from `INFRAMIND_<LAYER>_<FIELD>`, `_seconds` reads a duration (`surface-map.md`). |
| `logging.py` | The structured JSON logger. Used by every module. |
| `stream_keys.py` | The pinned Redis stream key names. Single source for `stream:signals`, `stream:incidents` **and `stream:graph-updates`**. Renaming one is a D-change (D21). |
| `exceptions.py` | The domain exception hierarchy (`InfraMindError`, `BusError`; each stage subclasses `InfraMindError`). |
| `time.py` | The `utcnow()` helper. Every collector and detector uses it; never `datetime.utcnow()` directly. |
| `ids.py` | The ULID generator. Every `Signal.id`, `Incident.id`, `Candidate.id`. |
| `bus.py` | Redis Streams `publish`, `publish_graph_update`, `publish_incident`, the generic `TypedStreamConsumer` and the `SignalConsumer` that subclasses it for `Signal`. |
| `http.py` | `get_json`: a GET with a byte budget and an overall deadline, for the collectors and the change watcher. |
| `graph_update.py` | The `GraphUpdate` call-edge sample on `stream:graph-updates` (D21). |
| `anomaly.py` | The `Anomaly` wire model (standard 05 section 5.6). |
| `incident.py` | The `Incident` wire model on `stream:incidents` (surface-map "Incidents out"), `IncidentState`. |
| `collector_state.py` | Cursor and seen-key state that survives a collector restart. |
| `redact.py` | Secret/PII redaction applied before text reaches the bus or an LLM (D9). |
| `validation.py` | Timestamp and attrs field checks shared by the wire models (`Signal`, `Anomaly`, `Incident`, `GraphUpdate`, RCA models). |
| `api_users.py` | `load_api_users`: the API logins (`INFRAMIND_API_USERS`), read by the API and the evaluation recorder. |
| `lifecycle.py` | Process plumbing every worker shares: `stop_on_signals`, `wait_or_stop`, `poll_until_stopped`, `redis_url`. |

Every `common/*.py` module must appear in this table —
`tests/unit/test_repo_metadata.py::test_common_modules_are_all_listed_in_the_structure_standard`
fails when a new one does not.

`bus.py` deserves the one clarifying note: `TypedStreamConsumer` is the base and does all the
work (XAUTOCLAIM reclaim, XREADGROUP, dedup, poison-ACK, leave-errors-pending).
`SignalConsumer` only pins the model to `Signal` and the stream to `stream:signals`; the RCA
worker builds a `TypedStreamConsumer` directly for `GraphUpdate` and for `Incident`. The dedup
identity is per-model (`_dedup_identity`): `id` for a `Signal`, `id@revision` for an `Incident`
(so a republish is not mistaken for a redelivery), and `caller|callee|observed_at` for a
`GraphUpdate`, which has no id at all.

If you find yourself reaching for a third-party utility, ask: would this be useful to every
stage? If yes, it belongs here. If no, it belongs in the stage that needs it.

## 1.5 The agent team vs the code

The `.claude/` tree holds **19 agents** that ship the project. They are not part of the runtime —
the deployed code is deterministic. Hard rule:

- **No agent runtime in the deployed code.** The agents are dev-time collaborators. They do not
  appear in the production image. The deployment footprint is `src/inframind/` plus its
  dependencies.
- **No "agent router" inside `src/inframind/api/`.** The API is a FastAPI app with deterministic
  handlers, not an LLM-driven controller.

The agents produce the code; the code does the work.

## 1.6 Hard rules

- **No new top-level directory without a D-number.** Anything that wants `benchmarks/`,
  `models/`, `notebooks/` at the repo root needs a new entry in `docs/decision-tree.md` (change
  log) and supervisor sign-off. Two exist today: `scripts/` (D23-Scripts, dev-time tooling only —
  it holds the D31 remote-host helpers `remote.mk`, `codespace.mk`, `codespace.sh` and `lib/`,
  and is excluded from the Docker image, the Python package and the Helm chart) and `data/`
  (the gitignored runtime directory the RCA graph snapshot defaults to).
- **The dependency DAG is a hard rule.** If you need an upstream dependency that creates a cycle,
  fix the design — do not relax the rule.
- **No secrets in the repo.** `.env.example` carries placeholder values. The real `.env` is
  gitignored. `.gitignore` blocks `kubeconfig*`, `*.kubeconfig`, `*.pem`, `*.key`.
- **No DL training in code.** D3. Statistical detectors only.
- **Non-Python files the code reads at runtime must be listed in
  `[tool.setuptools.package-data]`**, or they are missing from the Docker image. Pinned by
  `tests/unit/test_packaging.py`.

## 1.7 What never goes in code

| Forbidden | Why | Use instead |
|---|---|---|
| `print()` for logging | Breaks structured logging. | `inframind.common.logging.get_logger(__name__)`. |
| `assert` for input validation | Stripped under `-O`. | Pydantic validators or explicit `if ... raise`. |
| Bare `except:` | Catches `KeyboardInterrupt` and `SystemExit`. | Catch a specific exception; log; re-raise or handle. |
| `except Exception` without re-raising | Swallows bugs. | Catch, log, re-raise, or convert to a domain exception. |
| `# noqa` without a reason | Hides lint failures. | Fix the lint failure, or add a comment explaining the exception. |
| Magic numbers without a name | Untraceable. | A module-level constant in `common/config.py` or a per-module constants block. |

## 1.8 Cross-reference

- **Locked decisions:** `docs/decision-tree.md` — D-Setup, D2, D3, D8, D20, D21 (stream keys and
  the graph owner), D23-Scripts (`scripts/`), D27 (four Deployments), D28 (`main.py` as the
  composition root).
- **Skill:** none — this is a structural doc, not a procedure.
- **Per-agent ownership:** `CLAUDE.md` — Team table (the source of truth for who owns what).
- **Repo layout reference:** `docs/REPO_LAYOUT.md` — directory tree with one-line purpose.
- **Pipeline shape:** `docs/ARCHITECTURE.md` — five-stage diagram.
- **Enforcement:** `tests/unit/test_module_dag.py` (the DAG), `tests/unit/test_repo_metadata.py`
  (the `common/` table, the docs needles), `tests/unit/test_packaging.py` (package data).
