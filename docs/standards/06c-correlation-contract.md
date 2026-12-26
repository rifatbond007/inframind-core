# 06c. Correlation contract — incidents, fingerprints, dedup, state machine
> standards · Process · InfraMind. Pairs with `05-add-detector.md` (the detector side) and the
> `add-detector` skill in `.claude/skills/add-detector/SKILL.md`. **There is no `incident-tracker`
> skill** — `.claude/skills/` has 34 entries and none of them covers correlation; the prose here
> is the contract. P7 makes it explicit so the evaluation harness can replay against it.

## 06c.1 Scope

This file pins the **correlation stage** as a contract: what an `Incident` is, how its
`fingerprint` is built, how deduplication works, and the state machine. The detector side
is in `05-add-detector.md`; this file is about the unit that detector output feeds into and
that alerting reads from.

```
Signal → Anomaly ──► IncidentTracker ──► Incident (published to bus / recorded by P6)
                       │
                       │  correlation.window_s   group cohesion
                       │  correlation.cooldown_s when to call it resolved
                       │  correlation.max_age_s  hard ceiling
                       └─► BaselineFreezeCoordinator  (D4: detector baselines freeze, not the graph)
```

The last arrow is worth spelling out because the diagram used to say "graph freezes": D4 freezes
**detector baselines**, never the service graph. `BaselineFreezeCoordinator`
(`detection/freeze.py`) holds one renewable lease per service and fans `freeze` / `unfreeze` out to
the fixed detector list it was built with. The RCA graph (`rca/graph.py`) has no freeze concept at
all — and it could not, because `correlation` may not import `rca` (standards 01 section 1.3).

## 06c.2 The `Incident` value

`Incident` is the **only** thing correlation publishes. Everything downstream — alerting,
storage, the evaluation harness — reads from this shape (`src/inframind/common/incident.py`).
Frozen because P7's `ResultRow.run_id` references `Incident.id` and the paper cites the
schema:

| Field | Type | Origin | Meaning |
|---|---|---|---|
| `id` | ULID (26 chars) | `tracker._open` | Stable for the lifetime of one opening; **fresh on every re-open**. |
| `revision` | int, `ge=1` | `_snapshot` counter | Starts at 1, increments on each publish. |
| `state` | `open` \| `acknowledged` \| `resolved` \| `expired` | state machine | The lifecycle position. |
| `opened_at` | tz-aware UTC datetime | first anomaly's `ts` | The signal time the incident was first seen. |
| `updated_at` | tz-aware UTC datetime | the publishing tick's signal time | The `at` passed to `_snapshot`. |
| `closed_at` | tz-aware UTC datetime \| None | the publishing tick that resolved/expired | A model validator requires it **iff** `state` is terminal. |
| `title` | str | derived | `"<first_service>: <first_detector> anomaly"`, plus `" (+N services)"` when `N > 0`. |
| `services` | `list[str]`, sorted, `min_length=1` | derived | The services in the incident; canonicalised and `unknown` dropped by a validator. |
| `signals` | `list[str]` | signal ids that corroborated | Source-of-truth for "what evidence backed this". |
| `anomalies` | `list[Anomaly]` | the retained window | Capped per detector, then overall (06c.5). |
| `severity` | `Severity` | `_classify` | WARNING by default, CRITICAL under rules in 06c.6. |
| `fingerprint` | str, 8–64 lower hex | `correlation.fingerprint` | Stable for the lifetime of an opening (06c.3). The producer emits 16 hex; the validator accepts the wider range. |

The model is `frozen=True, extra="forbid"`, so a consumer cannot smuggle a field onto the wire.
RCA outputs (candidates, summary, alerts) are **not** on this model — they are added downstream
and reconciled in standard 06b.

The contract: `id` is the *opening* identity; `fingerprint` is the *cohesion* identity.
Both are present so P7 can replay the opening and the suppression separately.

## 06c.3 The fingerprint

A fault that flaps inside the same `window_s` bucket must not produce two pages. The
fingerprint is built once at opening and never changes:

```
fingerprint = sha256(f"{normalise_service(first_service)}|{bucket}").hexdigest()[:16]
where bucket = int(opened_at.timestamp() // window_s) * int(window_s)
```

- `first_service` is the **opening** service — the service on the anomaly that opened the
  incident. A growing service set never moves the fingerprint.
- `window_s` is the same field the tracker uses for cohesion. The fingerprint is therefore
  comparable within one config and meaningless across configs that change `window_s`. Note the
  bucket is `int(...)`-truncated, so a non-integer `window_s` is floored before it multiplies:
  `window_s=300.7` buckets on 300 s.
- `normalise_service` collapses kebab/underscore variants so `cartservice` and
  `cart-service` open with the same fingerprint.

**Why not the ULID?** ULIDs are time-ordered within a millisecond but not bucket-aligned.
Flapping faults need a bucket-aligned key, not a clock-aligned one.

## 06c.4 Joining an existing incident

`choose_incident(active, anomaly.service, anomaly.ts, window_s)` (`correlation/window.py`)
is the cohesion rule. An anomaly joins an *active* (open or acknowledged) record iff:

1. its service is already in `record.service_set`, **or**
2. its `ts` is within `window_s` of the record's `last_anomaly_ts`.

Condition 1 is checked **first**, and only if no record holds the service is condition 2
consulted — so "same service" always beats "nearby in time". Within either list the winner is
`max(..., key=last_anomaly_ts)`. There is **no** secondary tie-break on `opened_at` or `id`: an
exact `last_anomaly_ts` tie resolves to the first element of the candidate sequence, which is
`list(self._active.values())` — dict insertion order, i.e. open order. That is still
deterministic for a given replay (insertion order is a function of signal time, not of wall
time), so the P7 contract holds: same fixture → same joined record → same `revision` history.
It is a weaker guarantee than a total order on `(last_anomaly_ts, opened_at, id)`; if a future
change needs one, it belongs in `window.choose_incident`, not in prose.

If no active record matches, `on_anomaly` calls `_open` and publishes the first snapshot.

## 06c.5 Retention

`_retain` keeps the **newest** `max_per_detector=10` anomalies of each detector, then the
newest `max_anomalies=50` overall. The same idea caps `signals` at `max_signals=200`. The
per-detector pass is what stops one noisy detector from evicting the others' evidence; the
overall pass is a hard ceiling on the snapshot size.

The two stages are applied in that order, and the second one is not detector-aware: if the
per-detector pass keeps more than 50 anomalies in total, the overall cap drops the oldest
across all detectors, which can again evict a quiet detector's oldest anomaly. In practice
six detectors × 10 = 60, so a fully saturated incident can exceed 50 and the cap bites.

All three caps are `IncidentTracker.__init__` keyword arguments, **not** `CorrelationParams`
fields — they are not env-tunable. Only `cooldown_s` has an explicit constructor override, and
`correlation/worker.py:137` builds the tracker as
`IncidentTracker(engine.coordinator, load_correlation_params())`, so a live run uses the
constructor defaults for all three caps.

`_release` only unfreezes a service when **no other active record** still includes it
— the `BaselineFreezeCoordinator` (D4) sees the per-service union (`tracker.open_services`),
not the per-record view.

## 06c.6 Severity classification

`_classify(record)` returns:

- `CRITICAL` if **any** of:
  - the record's current severity is `CRITICAL`,
  - the worst retained anomaly is `CRITICAL`,
  - `len(service_set) >= critical_services` (default 3),
  - `anomaly_count >= critical_anomalies` (default **20**).
- `WARNING` otherwise, unless the opening severity was `INFO`, in which case stay `INFO`.

The `critical_anomalies` default is **20**, pinned by
`tests/unit/correlation/test_config.py::test_defaults_match_the_design`
(`correlation/config.py:critical_anomalies`). It was 5 in an earlier draft; the recorded dev
scenarios fire far more than 5 anomalies per incident, so 5 classified nearly every incident
CRITICAL and made the severity signal useless. Both thresholds are
`INFRAMIND_CORRELATION_CRITICAL_SERVICES` / `INFRAMIND_CORRELATION_CRITICAL_ANOMALIES`.

`anomaly_count` is the **lifetime** count of anomalies folded into the record, not
`len(record.anomalies)` — the retained list is capped (06c.5), so a long incident keeps
escalating after its evidence window has been trimmed. Note the count is not reset when an
incident is re-published.

Graph-distance weighting (P5) refines this for ranking, but the **classification** is
deliberately conservative: alerting escalates on the correlation view, not on the graph
view. `correlation` cannot read the graph in any case (standards 01 section 1.3).

## 06c.7 The state machine

`correlation/state_machine.py` is a five-row transition table, not a free-form diagram:

```python
_TRANSITIONS = {
    ("open", "acknowledge"): "acknowledged",
    ("open", "resolve"): "resolved",
    ("open", "expire"): "expired",
    ("acknowledged", "resolve"): "resolved",
    ("acknowledged", "expire"): "expired",
}
```

```
              acknowledge
        open ──────────────► acknowledged
         │  │                  │  │
  resolve│  │expire    resolve │  │ expire
         ▼  ▼                  ▼  ▼
      resolved  expired     resolved  expired
```

There is **no** `resolved → acknowledged` or `expired → anything` edge: both terminal states
are absorbing. An earlier version of this diagram drew `resolved ◄─► acknowledged`; no such
transition exists and `transition()` raises `InvalidTransition` for it. Terminal states are
therefore reached exactly once and never left.

`is_active(state)` is `True` for `open` and `acknowledged`; `is_terminal(state)` is `True` for
`resolved` and `expired`. An anomaly from a service already in an active record never opens a
*new* record — it attaches to the existing one. A signal from such a service attaches via
`attach_signal` and may never publish a new snapshot on its own.

`tick(now)` walks the active records in `(opened_at, id)` order and applies, per record:
`expire` when `now - opened_at >= max_age_s` (checked **first**, so a long-silent old incident
expires rather than resolves), else `resolve` when `now - last_anomaly_ts >= cooldown_s`, else
renew the freeze and publish if due. A terminal record is snapshotted, deleted from `_active`
and released in that same iteration. Because `max_age_s` is tested before `cooldown_s`, an
incident that has been quiet for longer than `cooldown_s` **and** older than `max_age_s`
expires — it does not resolve.

An anomaly already older than `cooldown_s` opens nothing: the same tick would resolve its incident.
An incident lists at most 50 services, and a late anomaly never moves `updated_at` before
`opened_at`. The worker drops signals more than 120 s ahead of the clock, and the detection engine
ignores Jaeger and Loki events more than an hour behind the newest signal. Once Prometheus has
reported any pod, a Jaeger signal counts only for a service that has pods
(`INFRAMIND_DETECTION_KNOWN_WORKLOADS_ONLY=false` turns that off).

## 06c.8 Publishing cadence

`on_anomaly` returns a snapshot (else `[]`) when **any** of these hold:

- the anomaly opened the incident,
- a severity *raise* (`_RANK[after] > _RANK[before]` — WARNING → CRITICAL, INFO → WARNING,
  INFO → CRITICAL),
- a **new service** joining the record,
- `_due`: the record is `dirty` **and** has published at least once **and**
  `now - last_published_at >= update_interval_s` (default 30 s).

`tick` publishes on an `expire` / `resolve` transition, and otherwise only when `_due`.
`acknowledge` publishes whenever the record is `open` (it returns `[]` for an unknown id or an
already-acknowledged one). `attach_signal` never publishes — it only marks the record dirty,
so the id surfaces in the next `_due` snapshot.

`dirty` is set by `_add` (every anomaly) and by `attach_signal`; `_snapshot` clears it. So
"dirty **and** `last_published_at is not None`" means: evidence changed since the last publish
*and* there is a last publish to measure the interval from. A brand-new record always publishes
through the `open` path, so the `last_published_at is None` guard never suppresses an opening.

Anything not on this list is silent. The cadence is the rate absorber (D6 property):
the bus does not see one event per anomaly, it sees one event per *state change or
interval*. The deterministic cadence is what makes `replay_run` reproducible: the
publish ticks are a function of signal time, not of wall time.

`INFRAMIND_CORRELATION_ENABLED=false` is the D7 `no-correlation` ablation: `on_anomaly` then
skips `choose_incident` entirely, so every anomaly opens its own incident.

## 06c.9 P7 consequences

- A run is reproducible from `(scenario_id, seed)` **iff** all times flowing through the
  tracker are signal times. The harness asserts this: every anomaly's `ts` is the signal's
  `ts`, every `tick` is the fixture's `ts` for the corresponding tick.
- `run_id` carries the fingerprint idea forward: the harness's `ResultRow.run_id`
  references the incident timeline by `(scenario_id, seed, repeat, method)`.
- The fault-free soak run (`make eval-soak`) measures false-positive rate from the same
  contract: any incident opened during a fault-free window is a false positive, by
  definition.

## 06c.10 Hard rules

- **Never** remove a service from `record.service_set` while an incident is active (D4) — the
  freeze is per-service and the set only grows. An earlier version of this rule said "never
  mutate `record.services`", which the code contradicts: `_add` does exactly
  `record.service_set.add(anomaly.service)` and 06c.8 lists "a new service joining" as a
  publish trigger. Adding is the contract; removing is not.
- **Never** recompute a fingerprint — if you need a fresh one, re-open the incident.
- **Never** `tick` on wall time inside correlation — use the signal's `ts`. The one deliberate
  exception is `CorrelationWorker.tick_idle`, which ticks with the injected `clock` **only while
  the newest signal's `ts` is within `live_window_s` (default 600 s) of it**, so a live stream
  that goes quiet still resolves its incidents and a replay of old signals never does.
- **Never** publish an incident whose `id` is a new ULID after `resolve`/`expire` — the
  record is gone.
- **Never** import `rca` from `correlation`. The DAG (standards 01 section 1.3) allows
  `common <- detection/ingestion <- correlation`; the graph is not available to this stage.

## 06c.11 Cross-reference

- **Implementation:** `src/inframind/correlation/{tracker,window,fingerprint,state_machine,config}.py`.
- **Incident value:** `src/inframind/common/incident.py`.
- **Freeze:** `src/inframind/detection/freeze.py` — `BaselineFreezeCoordinator`, standard 05
  section 5.7.
- **P7 harness:** `src/inframind/evaluation/runner/replay.py` — the deterministic replay
  caller that exercises this contract.
- **Tests:** `tests/unit/correlation/test_config.py` (the pinned defaults, including
  `critical_anomalies=20`), `test_tracker.py`, `test_worker.py`, `test_window.py`,
  `test_fingerprint.py`, `test_state_machine.py`.
