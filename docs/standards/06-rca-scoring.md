# 6. RCA scoring — graph, traversal, ranker, evidence
> standards · Python conventions · InfraMind. Pairs with the `rca-scoring` skill in `.claude/skills/rca-scoring/SKILL.md`. This file is the rationale.

## 6.1 What the RCA stage does

The RCA stage is the **core contribution**. It takes a set of `Anomaly` objects and a
service-call graph, and emits a **ranked list of candidate root-cause services**, each with
an **evidence bundle**. The ranking is deterministic. The LLM only summarises the evidence;
it never picks the root cause. D1.

## 6.2 The graph (D2)

- **Library:** none. `ServiceGraph` (`rca/graph.py`) is a native directed multi-graph with
  per-edge EWMA state; `networkx` is not a dependency. Standard 13 is the contract.
- **Edges:** `caller -> callee`. Edge weight is an EWMA (α = 0.1) of
  `latency_ms * log1p(observations + 1)`, computed on update — standard 13.2. The graph is
  built from Jaeger span parent-child relationships and updated as new traces arrive.
- **Failure propagation:** `callee -> caller`. A failing `redis` (callee) impacts `frontend`
  (caller).
- **RCA walk direction:** start at the **symptom** service (the service whose `Anomaly` we
  are explaining) and walk **toward its callees** — that is, into the graph in the direction
  the failure propagated. D2.

The orientation rule is the single most-violated convention in the project. When you write
"upstream", define which way you mean. The standard is "toward the callee".

## 6.3 The walk

`rca/traversal.py`:

```python
def walk_toward_callees(
    graph: ServiceGraph,
    symptom: str,
    *,
    max_depth: int | None = None,
    params: RCAParams | None = None,
    extra_edges: Mapping[str, frozenset[str]] | None = None,
) -> list[Candidate]:
    """Return the walkable services reachable from `symptom` along `caller -> callee` edges."""
```

- **Bounded.** `max_depth` defaults to `params.max_depth` (4) when `None`.
- **Returns `Candidate`, not `str`.** Each one carries `(service, depth, path)`, where `path`
  is the services traversed to reach it, symptom-first — `rank.py` needs the path to compute
  the graph-confidence downweight (standard 13.2).
- **The symptom is included** as the depth-0 candidate, so "the symptom is its own cause" is
  a visible outcome rather than a silent omission.
- **Only walkable edges are traversed** (`graph.is_walkable`): an edge below
  `INFRAMIND_RCA_MIN_OBSERVATIONS` is invisible. Cycles terminate via the visited set.
- **`extra_edges`** (caller -> callees) are calls the incident itself observed failing (D30).
  They are walkable for this walk only and never written into the graph.
- **Ordering** is `(depth, service)`, so the result is deterministic.

Two different types are both called `Candidate`: `traversal.Candidate` is the walk's frozen
dataclass (`service`, `depth`, `path`), and `evidence.Candidate` is the ranker's output model
(`id`, `service`, `score`, `depth`, `change_correlation`, `confidence`, `evidence`). The
rankers return the second; the first never leaves the RCA package.

The walk is bounded. A `max_depth=4` default is a starting point; tune on the dev split.

## 6.4 The default scoring formula

```
score(s) = w1 * anomaly_severity
        + w2 * earliest_onset
        + w3 * downstream_depth
        + w4 * change_correlation
```

| Term | What it measures | Range |
|---|---|---|
| `anomaly_severity` | Sum of detector scores for `s` in the incident window, weighted by severity band (critical 1.0 > warning 0.75 > info 0.5), squashed through `x / (1 + x)` so many weak anomalies do not beat one decisive one. | [0, 1) |
| `earliest_onset` | `1 / (1 + minutes since the first `Anomaly` on `s`)`. Earlier onset = higher score; 0.0 with no anomalies. | (0, 1] |
| `downstream_depth` | How far below a symptom `s` sits along `caller -> callee` edges, normalised by `max_depth`. **Deeper = higher** (a callee that is also anomalous is more likely the origin, D2). A candidate reached from several symptoms keeps its **deepest** reach (D30), so an anomalous callee of another symptom is not flattened to depth 0. Edges the incident observed failing (`call_error` anomalies' `caller`, D30) are walkable for that incident with full confidence. | [0, 1] |
| `change_correlation` | Recency-weighted soft-saturated score over the K8s changes to `s` in the window (standard 14.7), not a binary. 0.0 with no relevant change. | [0, 1] |

The four `w` weights sum to 1; tune on the dev split. The raw weighted sum is then scaled by
the graph confidence of the path that reached the candidate (standard 13.2), so a cold-start
topology cannot win on structure alone.

## 6.5 The PageRank variant

The MicroRCA-style alternative is personalised PageRank seeded by anomaly scores, implemented
natively as power iteration in `rca/rank_pagerank.py` (no `networkx` dependency):

- With probability `alpha` (`INFRAMIND_RCA_PAGERANK_ALPHA`, default 0.85) the walker follows an
  outgoing edge; with probability `1 - alpha` it teleports to a service drawn from the
  per-service anomaly score. Dangling nodes redistribute their mass uniformly (MicroRCA's trick).
- The walker is restricted to **walkable** edges — the same confidence threshold the walk uses —
  so a cold-start graph cannot cheat the variant either. It reuses `walk_toward_callees` to find
  the reachable set, so the variant sees the same bounded depth as the formula ranker.
- It returns ranked `Candidate`s, like `rank_candidates`, not a bare score dict. Its `score` is
  the PageRank value (the vector sums to 1 over the reachable services), and it breaks ties by
  service name, not by `tiebreak_seed`.

The default ranker (`rank.py`) and the variant (`rank_pagerank.py`) are reported side by side in
the paper. InfraMind's headline number is the **default formula**; the PageRank variant is a
sensitivity analysis.

## 6.6 The evidence bundle

`build_evidence` (`rca/evidence.py`) assembles one `Evidence` per proof item during the walk
(D15: bundled **before** ranking, so the ranker scores against the bundle the LLM summarises).
An `Evidence` is a frozen pydantic model with five fields:

| Field | Meaning |
|---|---|
| `id` | ULID. The citation handle: every LLM claim must name one (D1 + the validator in section 7). |
| `kind` | `metric` \| `log_ref` \| `trace` \| `change` \| `baseline`. |
| `summary` | One line, written by the bundler — e.g. `zscore fired on cartservice (score=4.20)`. |
| `ref` | Pointer back to the source: the anomaly's `signal_id`, its `id` for a baseline, or the changed `resource`. |
| `weight` | How much the item moved the candidate's score (`>= 0`). |

What the ranker actually attaches:

| `kind` | One per | Source |
|---|---|---|
| `metric` | anomaly in the incident window | `ref = anomaly.signal_id`, `weight = anomaly.score` |
| `baseline` | anomaly whose detector keeps a baseline | `ref = anomaly.id`, `weight = anomaly.score * 0.5`. Event detectors (`pod_replaced`) get none — citing a baseline that does not exist would be an invented number. |
| `change` | K8s change to `s` in the window | `ref = change.resource`, `weight = 1.0` |

`log_ref` and `trace` are valid kinds but no producer emits them today. Ordering is
deterministic — anomalies by `(ts, id)`, then changes by `(occurred_at, resource)` — and the
bundle is capped at `max_log_lines * 2` items (`build_evidence`'s `max_log_lines`, default 10).

The bundle is what the LLM summarises. Every claim the LLM makes must cite an evidence id
from the bundle (D1 + the validator in section 7).

## 6.7 Reproducibility

The same `(graph, anomaly_set)` produces the same score, regardless of the LLM version:

- **No `random.random()`** in the ranker. Ties are broken by
  `RCAParams.tiebreak_seed` (`INFRAMIND_RCA_TIEBREAK_SEED`, default 0), hashed with
  `blake2b(f"{seed}:{service}")` — a hash, not a seeded PRNG, so it holds across Python
  versions. `tests/unit/rca/test_rank.py` walks the module's AST to prove the ranker calls
  neither `utcnow` nor anything from `random`.
- **No current-time leakage.** The ranker reads `incident.opened_at` and
  `incident.closed_at`. It does not call `utcnow()`.
- **The scenario's `seed`** (D6, required on every YAML) pins the run id and the random
  baseline's draw; it does **not** reach the ranker's tie-break, which reads only
  `INFRAMIND_RCA_TIEBREAK_SEED`. The replay passes `RCAParams()` unchanged
  (`runner/replay.py:replay_run`), so a ranking is reproducible from
  `(scenario_id, seed, fixture)` because the fixture is frozen — not because the seed is
  threaded into the ranker.
- **The PageRank variant breaks ties by service name**, not by `tiebreak_seed`
  (`rank_pagerank.py`), so its order is reproducible for the same reason and by the same
  mechanism.

## 6.8 Tests

```
tests/unit/rca/test_graph_apply.py
tests/unit/rca/test_graph_snapshot.py
tests/unit/rca/test_walk.py
tests/unit/rca/test_rank.py
tests/unit/rca/test_evidence.py
tests/unit/rca/test_change_correlation.py
tests/unit/rca/test_change_watcher.py
tests/unit/rca/test_config.py
tests/unit/rca/test_worker.py
tests/integration/test_evaluation_replay.py
tests/integration/test_change_watcher_live.py
```

- `test_graph_apply.py` — `apply_update` weights, the min-observations gate, `decay()` pruning,
  `seed_from_signals`, and the defensive rejects.
- `test_graph_snapshot.py` — snapshot round-trip; missing, corrupt and wrong-shape snapshots all
  cold-start without raising.
- `test_walk.py` — `max_depth` truncation works; cycles don't loop; the walk never moves toward
  callers; the path is recorded; the default depth is pinned at 4.
- `test_rank.py` — a frozen `Incident` produces a frozen ranking and byte-stable scores, the term
  ranges hold (severity below 1), a cold graph lands in the low-confidence band, ties break
  deterministically, every candidate carries evidence, an observed failing call ranks the callee
  above its caller (D30), and the ranker's AST contains no `utcnow` or `random` call. Bumping the
  ranker deliberately breaks the test, which is the point — reviewers see the diff in the PR.
- `test_evidence.py` — `scored_candidate` carries the bundle's evidence and the three scores.
- `test_change_correlation.py` — the `w4` recency weighting and soft saturation (standard 14.7),
  including the worked example and the no-Secret-value field set.
- `test_config.py` — the change pre-window env contract (unprefixed only).
- `test_change_watcher.py` — the K8s watch that feeds `w4` (D22).
- `test_worker.py` — `analyse()`, the graph-update handler, the two pinned consumers, the
  `on_analysis` hook, and a republished `GraphUpdate` folding once.
- `test_evaluation_replay.py` — recorded fixtures replayed end to end, no cluster; ranking is scored.

## 6.9 Hard rules

- **D1: ranking is deterministic.** The LLM does not pick. A reviewer who spots an
  LLM-influenced score rejects the PR.
- **D2: edges are `caller -> callee`; the walk is toward callees.** Anyone writing
  "upstream" without defining it is wrong.
- **No `utcnow()` in the ranker.** Time comes from the incident.
- **Tune on dev, report on test.** D6.
- **No DL in the ranker.** D3.

## 6.10 Cross-reference

- **Skill:** `.claude/skills/rca-scoring/SKILL.md`.
- **Locked decisions:** D1 (deterministic ranking), D2 (graph orientation), D3 (no DL),
  D6 (reproducibility from scenario id + seed), D15 (evidence bundled before ranking).
- **The next stage:** `llm/` summarises the bundle. The validator in section 7 enforces that
  every claim cites a real evidence id.
- **Evaluation:** `10-evaluation.md` — how the ranker is scored against the 6 baselines (D7).
