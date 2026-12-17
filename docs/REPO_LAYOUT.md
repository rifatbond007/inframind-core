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
├── testbed/                    # Phase 1: kind cluster, Helm values, Chaos Mesh
│   ├── kind/                   # kind config + bootstrap script
│   ├── helm-values/            # kube-prometheus-stack, Loki, Jaeger, Online Boutique
│   └── chaos/                  # Chaos Mesh CRs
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
├── paper/                      # Phase 9: LaTeX source, figures, bibliography
├── scripts/                    # remote-host helpers (D31: remote.mk, codespace.sh, lib/)
├── data/                       # runtime state, gitignored (RCA graph snapshot service-graph.json)
├── .devcontainer/              # GitHub Codespace definition (D31)
├── .claude/                    # agent definitions and skills
│
└── .github/                    # GitHub-side config
    ├── workflows/ci.yml        # lint + test on every push and PR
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
- **`paper/`** — built in Phase 9. LaTeX, figures, references.

## What is intentionally not in this repo

- Real secrets / `.env` / kubeconfigs / large datasets.
- Generated artifacts under `evaluation/results/` (committed only as `.gitkeep`).
- Build output from `paper/` (LaTeX aux/bbl/etc).
