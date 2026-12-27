# Skills-driven refactor — Design

Status: written by the agent at the user's request ("run the 16 skills step by step and
refactor"); assumptions below are the agent's, not user-approved decisions. No locked decision
(D1-D31) changes. Nothing is committed by the agent; the owner reviews and commits per D25.

## Objective

Make `src/inframind/` easier to read, review and extend **without changing what it does**, by
running the 16 vendored process skills (`.claude/skills/AGENT_SKILLS.md`) in lifecycle order and
acting on their verified findings. Users of the result are the three team members and the
reviewers of the thesis code: success is a smaller, more uniform codebase with the same
evaluation numbers.

Assumptions:

1. Behaviour-preserving. Every replayed result file in `evaluation/results` would be
   byte-identical (checked against a pre-refactor replay in a scratch directory; only
   `generated_at` may differ).
2. Review skills (security, performance, API, deprecation, CI) report first. A real defect is
   fixed only with a regression test; a fix that changes observable behaviour, a CI change, a new
   dependency, a schema change or a removal of public API is listed for the owner instead.
3. The module DAG (`tests/unit/test_module_dag.py`) and the stream names are untouched.

## Commands

```
source .venv/bin/activate
python3 -m ruff check src tests && python3 -m ruff format --check src tests
python3 -m mypy src
python3 -m pytest -q -p no:cacheprovider                  # unit (CI set)
docker compose up -d redis postgres && python3 -m pytest -q -m ""   # + integration
INFRAMIND_EVAL_RESULTS_DIR=<tmp>/all python -m inframind.evaluation.runner.main --set all --allow-blocked
INFRAMIND_EVAL_RESULTS_DIR=<tmp>/abl python -m inframind.evaluation.runner.main --set all --ablation --allow-blocked
diff -r -I '"generated_at"' <before> <after>
```

`make lint` / `make test` are the same gates; with `make remote-on` active they run in the
codespace, so the refactor runs them locally.

## Project structure

Unchanged: `src/inframind/<stage>/`, `tests/{unit,integration,e2e}/`, `docs/standards/`. New
shared helpers go into the lowest package every caller may import (`common/` for wire-model
checks, `detection/base.py` for detector plumbing, `rca/evidence.py` for candidate building).

## Code style

Standard 02 (ruff E,F,W,I,B,UP,SIM,RUF, line 100, docstrings on public functions). A shared rule
keeps its caller-specific message as a parameter, so errors read exactly as before:

```python
@field_validator("ts")
@classmethod
def _ts_is_aware_utc(cls, v: datetime) -> datetime:
    return as_aware_utc(v, "ts must be timezone-aware")
```

## Testing strategy

Existing suite is the safety net (1090 unit, 1110 with Redis + Postgres). New helpers and every
fixed defect get a direct unit test (`test-driven-development`: red first for defects). The
replay diff is the end-to-end check for anything that touches detection, correlation, RCA or
evaluation.

## Boundaries

- Always: gates green after every slice; replay diff after any slice touching the pipeline;
  update the package README / standard when a module or helper is added.
- Ask first: behaviour changes, CI workflow or pre-commit edits, new dependencies, Postgres
  schema, removing public functions, Helm chart changes.
- Never: change a locked decision, rename a stream, touch `evaluation/results/`, commit, push.

## Success criteria

1. Every skill in the catalog has been applied and its outcome recorded in the plan
   (`docs/superpowers/plans/2026-12-16-skills-refactor.md`).
2. Gates green; replay results identical to the pre-refactor run.
3. No function in `src/` above cyclomatic complexity 12; no duplicated validation or detector
   plumbing left.
4. Owner-decision items are listed with evidence, not silently applied.

## Open questions

Owner decisions surfaced by the review skills are listed at the end of the plan.
