# `inframind.evaluation`

The P7 evaluation harness (standard 10). It scores InfraMind and the D7 baselines on recorded
fault scenarios. Scoring is **replay-only**: a fixture is fed through the pipeline as a pure
function of signal time (D6), so the same fixture and seed give the same number. The live
runner never scores; it records fixtures for replay. Scenario YAML, fixtures and results live in
the top-level `evaluation/` directory.

## Files

| File | What it holds |
|---|---|
| `config.py` | `EvalParams` and the `INFRAMIND_EVAL_*` overrides (`INFRAMIND_EVAL_SEED` overrides each scenario's seed). |
| `schema.py` | The frozen result schema (standard 10.2). |
| `scenarios.py` | Loads one YAML per fault into a validated `ScenarioSpec` (standard 10.4). |
| `scoring.py` | The metrics (standard 10.7). |
| `ablations.py` | The four ablations (standard 10.8). |
| `report.py` | Rows to CSV + JSON aggregates (standard 10.9). |
| `soak.py` | The fault-free soak window: false alarms per hour (D6). |
| `baselines/` | The six D7 baselines (`raw_alertmanager`, `random_service`, `highest_error_service`, `deepest_error_span`, `pagerank`, `llm_only`), each a pure function over a `BaselineInput` (`base.py`). |
| `runner/main.py` | The CLI: `python -m inframind.evaluation.runner.main --set dev\|all [--soak\|--ablation\|--live]`. |
| `runner/replay.py` | Feeds an NDJSON fixture through the pipeline deterministically. |
| `runner/live.py` | Injects one scenario's fault on the kind testbed and records a fixture. |

## How to run

- `make eval` (dev set), `make eval-all` (dev + test, baselines and ablations: the scored-once
  D6 run), `make eval-soak`, `make eval-ablation`. All replay; no cluster needed.
- `make eval-live` / `make eval-live-soak` are human-only: they need `make up`, refuse any
  context other than `kind-*`, and **record** fixtures under `evaluation/fixtures/` rather than
  score.

## Hard limits

- `evaluation` may import only `common`, `correlation`, `detection`, `rca` and `llm`
  (standard 01 §1.3, enforced by `tests/unit/test_module_dag.py`).
- Never tune on the test split (D6).
