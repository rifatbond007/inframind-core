# Repository layout

```
inframind/
├── pyproject.toml              # Python package + tool config (ruff, mypy, pytest)
├── Makefile                    # developer entry point (install, lint, test, up, ...)
├── Dockerfile                  # multi-stage image for InfraMind services
├── docker-compose.yml          # local stack: Redis, Postgres, api, detection, rca, 3 ingestion collectors
├── docker-compose.override.yml.example
├── .env.example                # template for local secrets (real .env is gitignored)
├── .pre-commit-config.yaml     # local CI hooks (ruff, format, hygiene checks)
├── .editorconfig
├── .gitignore
├── LICENSE                     # MIT
├── README.md                   # top-level overview + quickstart
├── CHANGELOG.md                # per-version change log
├── CLAUDE.md                   # PROJECT MEMORY — read this first
│
├── src/inframind/              # the Python package (installed via `pip install -e`)
│   ├── __init__.py             # version, package docstring
│   ├── main.py                 # composition root (D28): RCA + LLM + alerting + storage
│   ├── metrics.py              # the eight Prometheus metrics (standard 11.6)
│   ├── common/                 # shared utils, signal schema, config
│   ├── ingestion/              # collectors: Prometheus, Loki, Jaeger
│   ├── detection/              # Z-score, EWMA, error spike, latency regression, pod replacement, call errors
│   ├── correlation/            # sliding window, dedup, state machine
│   ├── rca/                    # dependency graph, ranking, evidence (CORE)
│   ├── llm/                    # prompts, validator, evidence grounding
│   ├── alerting/               # routing, dedup, payload
│   ├── storage/                # Postgres incident store + audit log
│   ├── api/                    # FastAPI surface (incl. the Alertmanager webhook)
│   └── evaluation/             # Phase 7: runner, baselines, scoring, ablations, soak
│
├── tests/                      # test code (mirrors src layout)
│   ├── unit/                   # fast, no external deps (CI runs these)
│   ├── integration/            # needs Redis/Postgres
│   └── e2e/                    # needs the K8s testbed
│
├── evaluation/                 # Phase 7 data (code is in src/inframind/evaluation/)
│   ├── scenarios/              # YAML per scenario (dev/, test/, soak/)
│   ├── fixtures/               # recorded live runs that replay scores
│   └── results/                # generated scores / reports
│
├── testbed/                    # Phase 1: kind cluster, observability, Boutique, Chaos Mesh
│   ├── README.md               # bring-up procedure, secrets, the P1 -> P2 live gates
│   ├── kind/                   # cluster.yaml, bootstrap.sh, watcher-kubeconfig.sh, watcher-rbac.yaml
│   ├── obs/                    # install.sh (4 charts + Alloy), jaeger-nodeports.yaml, dashboards/
│   ├── boutique/               # vendored Online Boutique v0.10.7: base/, patches/, kustomization.yaml
│   ├── helm-values/            # kube-prometheus-stack, loki, jaeger, alloy, chaos-mesh
│   ├── chaos/                  # install.sh + the five baseline chaos CRs + patches/
│   ├── smoke.sh                # the six-check P1 -> P2 gate (standard 09.2)
│   ├── smoke_ingestion.py      # the P3 live gate (standard 04.6)
│   ├── smoke_detection.py      # the P4 live gate (standard 05.9)
│   ├── observe_fault.sh        # fault observation helper
│   └── observe_fault_report.py
│
├── deploy/                     # Phase 8: how to package InfraMind itself
│   └── helm/inframind/         # Helm chart for the InfraMind stack
│
├── docs/                       # human-readable documentation
│   ├── PROGRESS.md             # phase checklist + session log
│   ├── ARCHITECTURE.md         # five-stage pipeline diagram
│   ├── REPO_LAYOUT.md          # this file
│   ├── CONTRIBUTING.md         # branch / commit / PR rules
│   ├── decision-tree.md        # locked decisions + change log (WHAT, WHY, ADR-lite)
│   ├── surface-map.md          # signals-in / incidents-out / env keys / upstream contract
│   ├── standards/              # engineering conventions handbook (15 numbered files, 06b, 06c + README)
│   │   ├── README.md           #   precedence, scope, glossary, every-rule-on-one-screen
│   │   ├── 01-project-structure.md
│   │   ├── 02-python-standards.md
│   │   ├── 03-signal-schema.md
│   │   ├── 04-add-collector.md
│   │   ├── 05-add-detector.md
│   │   ├── 06-rca-scoring.md
│   │   ├── 06b-storage-and-alerting.md
│   │   ├── 06c-correlation-contract.md
│   │   ├── 07-llm-explainer.md
│   │   ├── 08-commit-protocol.md
│   │   ├── 09-testbed-ops.md
│   │   ├── 10-evaluation.md
│   │   ├── 11-helm-packaging.md
│   │   ├── 12-paper-writing.md
│   │   ├── 13-service-graph-contract.md
│   │   ├── 14-change-correlation.md
│   │   └── 15-enforcement-hooks.md
│   └── proposal.pdf            # original BSc capstone proposal (reference)
│
├── paper/                      # Phase 9: LaTeX source, generated tables/figures, tools/
├── scripts/                    # dev-time only (D23-Scripts, D31): remote.mk, codespace.mk,
│                               # codespace.sh, lib/log.sh, .keep — no check_*.py hooks exist
├── data/                       # runtime state, gitignored (RCA graph snapshot service-graph.json)
├── .devcontainer/              # GitHub Codespace definition (D31)
├── .claude/                    # agent definitions and skills
│
└── .github/                    # GitHub-side config
    ├── workflows/ci.yml        # five jobs: lint, test, dockerfile-lint, helm-lint, image-publish
    ├── CODEOWNERS              # auto-request review per directory
    └── PULL_REQUEST_TEMPLATE.md
```

## What each top-level directory is for

- **`src/inframind/`** — the only place functional code lives. Installed via `pip install -e .`.
- **`tests/`** — mirrors `src/inframind/`. CI runs `tests/unit/`. Integration and e2e are opt-in locally.
- **`evaluation/`** — built in Phase 7. Drives Chaos Mesh, scores InfraMind's output.
- **`testbed/`** — built in Phase 1. Provisions the kind cluster and observability stack.
- **`deploy/`** — built in Phase 8. Helm chart for InfraMind itself.
- **`docs/`** — internal documentation. The proposal PDF is here for reference only.
- **`paper/`** — Phase 9, in progress. `results-report.tex` plus `sections/`, and `tables/` /
  `figures/` generated by `paper/tools/gen_results.py`. There is no `.bib` file yet.
- **`scripts/`** — dev-time only, never in the image, the package, the chart or the testbed.

## What is intentionally not in this repo

- Real secrets / `.env` / kubeconfigs / large datasets.
- Generated artifacts under `evaluation/results/` — **with one exception**: `final/` is tracked
  on purpose, because it is the paper's number source (24 files: 20 per-`(split, method)` CSVs,
  `summary.json`, `soak.json`, `README.md`, `PROVENANCE.md`). `.gitignore` blocks
  `evaluation/results/*` and re-admits only `.gitkeep` and `final/`; a `phase7/` run is never
  committed.
- Build output from `paper/` (LaTeX aux/bbl/etc).
- `data/` — the RCA graph snapshot is generated at runtime and gitignored.
