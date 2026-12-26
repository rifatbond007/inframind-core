# 13. Service graph contract — the canonical primitive for RCA
> standards · Architecture · InfraMind. Pairs with the `rca-scoring` skill in `.claude/skills/rca-scoring/SKILL.md` (uses the graph) and the `add-collector` skill (builds the graph from Jaeger spans). This file is the rationale and the wire shape. D21.

## 13.1 What the service graph is

A `ServiceGraph` is a directed graph of the microservices in the system-under-test. It is the single source of truth for "which service calls which service" and is consumed by the RCA walker, the PageRank variant, and the evaluation harness. The same graph is used at training time (dev split) and at report time (test split), so the per-scenario reproducibility contract (D6) holds.

Without a pinned primitive, every consumer invents its own — and a deviation is a silent scoring bug. This standard fixes the shape, the storage, and the update protocol so no consumer has to re-decide it.

## 13.2 Shape

```python
# Interface only — implementation lives in src/inframind/rca/graph.py (P5).

class ServiceGraph:
    def __init__(self, seed_path: Path | str | None = None, *, params: RCAParams | None = None) -> None: ...
    def apply_update(self, update: GraphUpdate) -> None: ...
    def successors(self, service: str) -> list[str]: ...
    def predecessors(self, service: str) -> list[str]: ...
    def edge_weight(self, caller: str, callee: str) -> float: ...
    def edge_confidence(self, caller: str, callee: str) -> float: ...
    def is_walkable(self, caller: str, callee: str) -> bool: ...
    def snapshot(self) -> dict: ...
    def persist(self) -> None: ...

# Implemented as a frozen pydantic model in src/inframind/common/graph_update.py (not a
# dataclass), like Signal, so it validates on the wire: canonical names, no self-loop, aware UTC.
class GraphUpdate(BaseModel):
    caller: str           # canonical service name (lower-kebab)
    callee: str           # canonical service name (lower-kebab)
    latency_ms: float     # what the caller observed: its client span's duration (network + callee),
                          # else the callee span's; finite and >= 0
    observed_at: datetime
```

- **Nodes:** canonical service names, normalised via `re.sub(r"[^a-z0-9-]", "-", name.lower())` — the same rule the `Signal.service` field uses (section 3.4). Two collectors observing the same microservice MUST agree on the spelling.
- **Edges:** `caller -> callee`. The direction matches D2. An edge `(a, b)` means "service `a` called service `b` in the observation window."
- **Edge weight:** `p95_latency_ms * log(call_count)`, an exponentially weighted moving average with α = 0.1 (`INFRAMIND_RCA_EWMA_ALPHA`). The EWMA is **unbounded** — every sample folds into the running average, so no window of "the last N samples" exists. Computed on update, not on read.
- **Per-edge metadata:** `confidence` in `[0, 1]`, from `edge_confidence`. An edge observed fewer than `INFRAMIND_RCA_MIN_OBSERVATIONS` (default 3) times contributes zero confidence; the ranker downweights low-confidence edges by `INFRAMIND_RCA_LOW_CONFIDENCE_MULTIPLIER` (default 0.1).
- **Per-graph metadata:** `updated_at` (UTC), `version` (monotonic int, bumped on every apply).

## 13.3 Storage — pinned

- **Authoritative live copy:** in-memory in the **RCA worker** (`src/inframind/rca/graph.py`). Single writer, single reader. The RCA stage is the only consumer on the request path.
- **Cold-start seed:** `data/service-graph.json` on disk. The path is pinned by `RCA_GRAPH_PATH` (already named in `docs/surface-map.md` environment keys). Default `data/service-graph.json`. `data/` is gitignored, so a generated snapshot is never committed; a recording carries its own copy as `evaluation/fixtures/<scenario>/r<k>/graph.json` instead.
- **Live updates:** the **Jaeger collector** (`src/inframind/ingestion/jaeger.py`) emits a `GraphUpdate` event on the pinned Redis stream `stream:graph-updates`. It is the only emitter — there is no separate OTel collector. The RCA worker consumes the stream, applies updates, and acks. **No synchronous write back to disk** on every update — disk snapshot is on a separate timer (section 13.6).
- **Replication:** none. There is exactly one RCA worker. If the project ever scales to multiple RCA replicas, the contract changes — that is a D-change.

### Why the RCA worker owns the live copy

1. **Hot-path latency.** The RCA walk + PageRank variant run on every incident. A graph lookup must be O(1) node/edge access. Round-tripping to Redis on the hot path adds 1–5 ms per request; failure to find a node in Redis blocks the ranker.
2. **Reproducibility (D6).** A frozen `(graph, anomaly_set)` produces a frozen ranking. Given the same `scenario_id + seed`, the Jaeger collector emits the same `GraphUpdate` sequence, the RCA worker rebuilds the same graph, and the ranker produces the same output.
3. **Write contention.** Ingestion is the only writer (via `stream:graph-updates`); RCA is the only reader. If both shared a Redis hash, every update would acquire a lock. The single-writer / single-reader in-memory copy sidesteps this.

### Why a separate stream key

The existing `stream:signals` carries `Signal` objects. A `GraphUpdate` is structurally different (no `attrs`, no `severity`, no `trace_id`) and has a different consumer lifecycle (one consumer — the RCA worker — vs. many for signals). Reusing `stream:signals` would couple the collector's edge emission rate to the detection cadence. `stream:graph-updates` is a new pinned key — D21.

## 13.4 Update protocol

```
[Jaeger collector]                        [graph stream]                   [RCA worker]
   |                                            |                                |
   | observes span (parent=X, child=Y)          |                                |
   |-------------------------------------------->| GraphUpdate {x->y, weight}    |
   |                                            |------------------------------->|
   |                                            |                                | fold the sample into the
   |                                            |                                | edge's EWMA, bump version.
```

**Rules:**

- The Jaeger collector emits one `GraphUpdate` per observed cross-service parent-child span pair (`trace_to_outputs`), published per trace inside one poll rather than batched at a separate flush. The poll interval is `JAEGER_INTERVAL_S` (default 30 s). A trace is marked seen only after all of its updates and signals publish, so a bus outage retries the trace instead of losing it.
- The RCA worker consumes the stream, updates its in-memory graph, and acks. No synchronous disk write on every update.
- **Edge weight is an exponentially weighted moving average** with α = 0.1 (`INFRAMIND_RCA_EWMA_ALPHA`), unbounded: there is no "last N samples" window. Each sample is `latency_ms * log1p(observations + 1)`, so a frequently-called edge dominates a rarely-called one.
- **Edges age out after a day.** The worker's `snapshot_loop` calls `ServiceGraph.prune()`, which
  drops an edge not observed for `INFRAMIND_RCA_EDGE_TTL_S` (86400 s). The graph also holds at most
  `INFRAMIND_RCA_MAX_EDGES` (5000) edges, evicting the longest-unseen, and one walk visits at most
  `INFRAMIND_RCA_MAX_WALK_SERVICES` (500) services, so invented service names can neither fill the
  graph nor stall a ranking.
- **`decay()` is still not called.** It removes an edge after ten idle minutes, which would drop
  the edge to a callee that is down: the one RCA needs. Only `test_graph_apply.py` uses it.
- **No edge is added on a single observation.** An edge must be observed at least `INFRAMIND_RCA_MIN_OBSERVATIONS` (default 3) times before it is added to the graph. Before that, the samples are counted toward the threshold but the ranker sees no edge (`is_walkable` is `False`).
- **A redelivered update is folded once.** `TypedStreamConsumer` dedups a `GraphUpdate` on `caller|callee|observed_at`, so a trace the collector republishes after a crash does not double-count.

## 13.5 Cold start

When the RCA worker boots with no `data/service-graph.json`:

1. `ServiceGraph._load_snapshot` logs `WARN graph_cold_start_no_seed` with `path=...` and returns. **The graph starts empty** — no edge, walkable or otherwise.
2. The first incidents are ranked against a graph with no topology, so every walk returns only the depth-0 symptom candidate and the `downstream_depth` term is 0 for everyone. A ranking is still produced; it just has nothing structural to say.
3. As `GraphUpdate` events arrive, an edge becomes visible to the walk once it has `INFRAMIND_RCA_MIN_OBSERVATIONS` samples (section 13.4), and the graph becomes authoritative after a few minutes of warm traffic.

### Stub seeding — implemented but never invoked

`ServiceGraph.seed_from_signals(service_pairs)` builds zero-confidence stub edges from a
`(caller, callee)` pair list: a stub is **walkable** (so a cold graph still has shape) but
carries `confidence = 0` and `observations = 0`, so the ranker downweights its structural term
by `INFRAMIND_RCA_LOW_CONFIDENCE_MULTIPLIER`. **Nothing in `src/` calls it** — its only callers
are `tests/unit/rca/test_graph_apply.py`, `test_walk.py` and `test_rank.py`. The worker boots via
`ServiceGraph(seed_path=graph_path, params=params)` and never derives pairs from `stream:signals`,
so the "stub graph from co-occurrences" step this standard used to describe does not run in a
live deployment. Wiring it would be a behaviour change, not a doc fix.

**Implication:** the first fault after a fresh `make up` produces a ranking with no graph
structure behind it. That is acceptable for the capstone; the paper notes it as a "warm-up
caveat" in section 5 (Experimental Setup). It is not written to any CSV — no artefact records it.

## 13.6 Disk snapshot

- **Trigger:** every 60 s (`INFRAMIND_RCA_SNAPSHOT_INTERVAL_S`, the env spelling of `RCAParams.snapshot_interval_s`) OR on `SIGTERM` (graceful shutdown — Helm sends SIGTERM on `helm uninstall` and on pod-termination grace). The worker's only periodic task is `snapshot_loop`.
- **Format:** the dict `snapshot()` returns — `{"edges": [{"caller", "callee", "weight", "observations", "stub", "last_observed_at"}, ...], "callers": {callee: [callers]}}`, edges sorted by `(caller, callee)`, written with `json.dumps(..., indent=2)`. It is the same shape a replay fixture carries as `graph.json`, so a recording and a live snapshot are interchangeable.
- **Path:** `RCA_GRAPH_PATH` — unprefixed, read by `rca/worker.py`. Default `data/service-graph.json`. Parent directory is created if absent. `data/` is gitignored, so a generated snapshot is never committed.
- **What is NOT snapshotted:** `updated_at` and `version` (recomputed on load).
- **Restore on boot:** the file is loaded if it exists. If the file is missing or unparseable, the worker logs `ERROR graph_snapshot_unreadable` and proceeds with the cold-start path. **The worker never crashes on a bad snapshot** — that would amplify an InfraMind-internal fault into a pod-restart loop.

## 13.7 Failure modes

| Failure | Behaviour |
|---|---|
| Jaeger collector crashes | No new `GraphUpdate` events. Existing edges stay as they are — nothing ages them out (section 13.4). Rankings continue on stale data. |
| RCA worker crashes mid-update | The last on-disk snapshot is the truth. On restart, the worker loads from disk. In-flight updates not yet snapshotted are lost; the collector republishes the traces it never marked seen, so they return on the next poll. |
| `data/service-graph.json` is corrupt | Log `ERROR graph_snapshot_unreadable`. Start with an empty graph (section 13.5). |
| `stream:graph-updates` is full | Redis `MAXLEN approx 100_000` (same as `stream:signals`). Old events are trimmed, so a restarted worker may rebuild fewer edges than it had. |
| Two RCA workers accidentally run (replica count misconfig) | Both load the same on-disk snapshot and apply updates independently. Last writer wins on the next snapshot. This is a configuration error, not a correctness issue — Helm `replicas: 1` for the RCA `Deployment`. |

## 13.8 Reproducibility contract (D6)

For the same `scenario_id + seed`:

- The Jaeger collector's `GraphUpdate` emission is deterministic from the seed.
- The RCA worker rebuilds the same in-memory graph from those updates.
- The ranker produces the same output.

The on-disk snapshot is a runtime artefact, not part of the reproducibility contract. The graph
version is carried on `IncidentAnalysis.graph_version` and logged as `rca_incident_analysed`; no
result CSV records it, and `evaluation/results/final/<split>_<method>.csv` has no graph column.
What a replay does pin is the snapshot itself: a fixture's `graph.json` is loaded verbatim by
`evaluation/runner/replay.py:load_graph_snapshot`, so the graph is frozen per recording.

## 13.9 Tests

```
tests/unit/rca/test_graph_apply.py
    # an edge below INFRAMIND_RCA_MIN_OBSERVATIONS is not walkable
    # the weight is an EWMA, not a raw accumulation
    # decay() prunes an edge idle for 2 * half_life, and reduces weight before pruning
    # seed_from_signals stub edges survive decay but keep confidence 0
    # defensive paths reject self-loops and unknown services

tests/unit/rca/test_graph_snapshot.py
    # snapshot -> reload round-trip preserves walkability and weights
    # missing, corrupt, and wrong-shape snapshots all cold-start without raising
    # updated_at and version are not persisted

tests/unit/rca/test_worker.py
    # apply_graph_update folds into the worker-owned graph
    # a republished GraphUpdate is folded once (caller|callee|observed_at identity)
    # both consumers are wired to the pinned stream keys and models
```

There is no live collector -> stream -> worker integration test. The closest coverage is
`tests/integration/test_jaeger_e2e.py`, which polls a real Jaeger and asserts the published
`GraphUpdate`s are well-formed and never duplicated — it does not run the RCA worker.

## 13.10 Hard rules

- **D2 — edges are `caller -> callee`.** Anyone writing "upstream" without defining which direction is wrong.
- **D21 — one RCA worker.** Helm `replicas: 1`. Replicas > 1 is a D-change.
- **D21 — `stream:graph-updates` is pinned.** Renaming the stream key is a D-change and breaks every running deployment.
- **D21 — live graph lives in the RCA worker.** No other module holds a graph copy. Detection reads `Signal`; correlation reads `Anomaly`; only RCA reads the graph.
- **D6 — reproducibility.** Same `scenario_id + seed` produces the same graph. A replay freezes it as the fixture's `graph.json`.
- **No DL in the graph builder.** Edge weights are computed from latency and call count, not learned. D3.
- **No Secret values reach the graph.** The Jaeger collector does not emit Secret contents in `GraphUpdate`. D9.

## 13.11 Cross-reference

- **Locked decision:** `docs/decision-tree.md` — D2 (graph orientation), D6 (reproducibility), D21 (this standard).
- **Consumers:** `06-rca-scoring.md` (the ranker and the PageRank variant — both read `is_walkable` / `edge_confidence`); `src/inframind/evaluation/` (the replay loads a fixture's `graph.json`, and `runner/main.py` walks `successors` / `predecessors` for the `deepest_error_span` baseline). The LLM does **not** read the graph: it summarises the evidence bundle the ranker already produced.
- **Producers:** `04-add-collector.md` — specifically the Jaeger collector (`src/inframind/ingestion/jaeger.py`), which is the only emitter.
- **Persistence:** `RCA_GRAPH_PATH` — listed in `docs/surface-map.md` environment keys.
- **Skill:** `.claude/skills/rca-scoring/SKILL.md` (procedural entrypoint).
