# `inframind.rca`

Graph-guided, deterministic root cause analysis. **Core contribution.**

## Components (P5 — implemented)

- `config.py` — `RCAParams` + `load_rca_params()` (env keys `INFRAMIND_RCA_*`).
- `graph.py` — `ServiceGraph` per D21 / standard 13. EWMA α=`INFRAMIND_RCA_EWMA_ALPHA`
  (default 0.1, unbounded), min-observations gate `INFRAMIND_RCA_MIN_OBSERVATIONS`
  (default 3), snapshot-on-disk every `INFRAMIND_RCA_SNAPSHOT_INTERVAL_S` (no `networkx`
  dep — implemented natively). `decay()` is implemented and unit-tested but nothing
  schedules it; `seed_from_signals` is called only from tests.
- `traversal.py` — bounded BFS walk from the symptom **toward its callees** (D2).
- `evidence.py` — bundles the proof-of-cause per candidate before ranking (D15).
- `rank.py` — weighted score formula `w1*severity + w2*earliest + w3*depth + w4*change` (standard 06.4).
- `rank_pagerank.py` — MicroRCA-style personalised PageRank sensitivity analysis (standard 06.5).
- `change_correlation.py` — K8s change correlation as the `w4` term (D22 / standard 14).
- `change_watcher.py` — the in-process K8s list-then-watch that turns rollouts and config
  changes into `ChangeEvent`s for `w4` (D22, standard 14); `inframind.main` builds and runs it.
- `worker.py` — `RCAWorker` consuming `stream:graph-updates` + `stream:incidents` via
  `TypedStreamConsumer`. Runs the live `analyse()` pipeline; emits ranked candidates.

Run with ``python -m inframind.rca.worker``.

## Hard rules

- Edges go `caller → callee`. Failures propagate `callee → caller`. We walk from symptom **toward callees**. Never say "upstream" without defining it (D2).
- RCA is deterministic. LLM only summarizes (D1).
- No `networkx` dependency — the graph + PageRank are implemented natively. Adding a new runtime dep needs a PR justification (CONTRIBUTING).
- PageRank is a sensitivity analysis, **not** the headline number. The weighted ranker identifies the root cause; PageRank ranks mid-graph hubs and will diverge from it (test_worker's divergence test pins this).

## Owner

Prome — RCA, LLM, alerting, storage.
