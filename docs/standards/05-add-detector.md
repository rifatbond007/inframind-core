# 5. Add a detector — Z-score / EWMA / error spike / latency / pod replacement / call error
> standards · Python conventions · InfraMind. Pairs with the `add-detector` skill in `.claude/skills/add-detector/SKILL.md`. This file is the rationale and the worked Z-score example. The design behind it, with the evidence for every default, is `docs/superpowers/specs/2026-10-19-p4-detection-design.md`.

## 5.1 The shape every detector has

```
src/inframind/detection/<detector>.py
```

```python
from inframind.common.anomaly import Anomaly
from inframind.common.signal import Signal


class <Name>Detector:
    """Statistical <method> detector. Stateful per service."""

    name = "<detector>"

    def __init__(self, params: <Name>Params | None = None) -> None: ...
    def update(self, signal: Signal) -> Anomaly | None: ...
    def freeze(self, service: str, ts: datetime) -> None: ...
    def unfreeze(self, service: str) -> None: ...
    def is_frozen(self, service: str) -> bool: ...
```

A detector is a long-lived object that owns per-service state: rolling windows, EWMA
coefficients, or whatever the algorithm needs. The protocol is `detection/base.py:Detector`; the
**six** implementations are `zscore.py`, `ewma.py`, `error_spike.py`, `latency_regression.py`,
`pod_replacement.py` (D29) and `call_error.py` (D30), run together by `DetectionEngine`
(`engine.py:DetectionEngine.default`), which is the only entry point the correlation worker calls.

`Detector` is a `typing.Protocol` with a `name: str` class attribute and the four methods above —
structural, so a detector does not have to subclass anything. Five of the six get the freeze trio
from `base.FreezeMixin`; `CallErrorDetector` delegates it to the `ErrorSpikeDetector` it wraps.
`DetectionEngine.default` evaluates them in the fixed order `zscore, ewma, error_spike,
latency_regression, pod_replaced, call_error` — the order matters for D6, because one signal can
fire several detectors and the resulting anomaly list is what correlation groups.

## 5.2 Four methods, three responsibilities

- **`update(signal) -> Anomaly | None`** — incremental. Called for every signal; each detector
  ignores the signals it does not model. Returns `None` most of the time and an `Anomaly` when it
  fires.
- **`freeze(service, ts)`** — called when an incident opens on a service (D4). The detector
  stops *learning* that service's baseline. It **keeps scoring** against the frozen baseline.
- **`unfreeze(service)`** — called when the incident resolves. Learning resumes.
- **`is_frozen(service) -> bool`** — the read side, used by the detector itself to decide whether
  to learn and to stamp `attrs["frozen"]`.

A detector gets the freeze trio by subclassing `base.FreezeMixin` and holding a `FrozenServices`
in `self._frozen`; it only has to check `self._frozen.is_frozen(service)` before learning.
`PodReplacementDetector` is the exception in spirit — it has no baseline to stop learning, so the
mixin only records the flag it reports in `attrs`.

The freeze/unfreeze lifecycle is what makes the system correct under a sustained fault. Without
it the fault slowly becomes "normal" and the detector silently stops firing. A test pins that
failure (`tests/unit/detection/test_engine.py::test_unfrozen_detectors_absorb_a_sustained_fault`)
so nobody mistakes it for a feature.

## 5.3 The state discipline

- **State is per service**, and for metrics per `(service, metric)`: one service has CPU, memory
  and restart series with different noise floors, and a shared window would let one metric
  silence another. A global window is wrong for the same reason across services.
- **State is in-memory.** A restart loses the rolling window. That is acceptable: the next window
  fills in `interval * min_samples` seconds (about 5 minutes at the 30 s poll).
- **State is private.** No module outside `detection/` touches a detector's state.
- **Time is the signal's own `ts`**, never the wall clock, so replaying recorded signals gives
  the same anomalies as the live run (D6).
- **A redelivered signal is a no-op.** The bus is at-least-once, so each detector carries its own
  guard: `base.LastSeen` keyed by `(service, metric)` for `zscore` / `ewma`, by `service` for
  `latency_regression`; a bounded signal-id set (`_MAX_SEEN_IDS = 20_000`, oldest evicted) for
  `error_spike` and therefore `call_error`; and the pod set itself for `pod_replaced`.
- **Noise floors.** A flat series has a standard deviation near zero, so any wiggle would score
  enormous. The divisor is `max(std, abs_floor, rel_floor * |mean|)` with a per-metric profile in
  `detection/config.py`. On the recorded quiet CPU history, the bare near-zero fallback that earlier
  drafts of this standard used false-fires on 0.8% of samples; the profile gives 0%.
- **Direction.** Resource gauges (`cpu_cores`, `memory_working_set_bytes`) and counters alert
  upward only; a service going idle when traffic stops is not a fault. Unprofiled metrics are
  two-sided. The profile lives in `_PROFILES`; an unlisted metric gets `_DEFAULT_PROFILE`
  (`abs_floor=0.0`, `rel_floor=0.10`, two-sided).
- **Counters** (`*_total`) are scored on their per-sample increase; a decrease is a reset (the
  pod was replaced) and counts as zero, and the **first** sample of a counter returns `None`
  because there is no previous value to difference against.

## 5.4 Worked example: the Z-score detector

The real code is `src/inframind/detection/zscore.py`; this is its core.

```python
def update(self, signal: Signal) -> Anomaly | None:
    # base.metric_sample: a Prometheus metric only, the redelivery guard (LastSeen), and for a
    # counter the per-sample increase rather than the running total (CounterDeltas)
    sample = metric_sample(signal, self._seen, self._counters)
    if sample is None:
        return None
    key, metric, value = sample
    window = self._windows.setdefault(key, deque(maxlen=self._params.window))
    anomaly = self._score(signal, metric, value, window)   # always scored, even when frozen
    if not self._frozen.is_frozen(signal.service):         # D4: a frozen baseline does not learn
        window.append(value)
    return anomaly
```

`_score` needs `min_samples` held, computes `z = (value - mean) / effective_std(std, mean, profile)`,
and returns `None` when `abs(z) < threshold` — or when `z < 0` on an `"up"` metric. Otherwise it
returns an `Anomaly` whose `attrs` carry `metric`, `value`, `mean`, `std`, `window`, `threshold`
and `frozen`. Note `std` in `attrs` is the **floored divisor**, not the raw window standard
deviation; the severity is `CRITICAL` for a counter or at `abs(z) >= 1.5 * threshold`, else
`WARNING`.

## 5.5 The six detectors and their defaults

| Detector | Signal | Algorithm | Defaults (`INFRAMIND_DETECTION_<NAME>_<PARAM>`) |
|---|---|---|---|
| `zscore` | Prometheus metric | rolling Z-score per `(service, metric)` | `window=60` samples, `threshold=3.0`, `min_samples=10` |
| `ewma` | Prometheus metric | exponentially weighted mean and variance | `alpha=0.3`, `sigma_k=3.0`, `min_samples=10` |
| `error_spike` | Loki warning/error lines, Jaeger error spans | event count in a sliding window against a rolling baseline | `window_s=300`, `min_count=3`, `k=3.0`, `baseline_windows=12` |
| `latency_regression` | Jaeger `span_latency` polls | p95 against the rolling median, breach must persist | `window=60`, `regression_pct=50`, `min_delta_ms=10`, `min_spans=10`, `consecutive=2`, `min_samples=10` |
| `pod_replaced` (D29) | any Prometheus metric's `labels.pod` | a new pod for a service watched `warmup_s`, with a predecessor seen within `pod_ttl_s` | `warmup_s=300`, `pod_ttl_s=1800`, `score=5.0` |
| `call_error` (D30) | Jaeger **client** error spans, keyed by the gRPC callee in `operation` (`pkg.FooService/M` -> `fooservice`), only for a service already seen | the `error_spike` count spike, per callee; each anomaly records `caller` | reuses `ErrorSpikeParams`, so `INFRAMIND_DETECTION_CALL_ERROR_<PARAM>` |

The `<NAME>` in the env key is the detector's `name` attribute upper-cased — `pod_replaced` is
`INFRAMIND_DETECTION_POD_REPLACED_*`, not `POD_REPLACEMENT_*`, even though its params class is
`PodReplacementParams`. `call_error` has no params class of its own; `DetectionEngine.default`
loads `ErrorSpikeParams` under the `call_error` prefix.

- **EWMA vs Z-score.** EWMA has no window edge and follows recent level shifts; with `alpha=0.3`
  its memory is about three samples, so it is not a slow-ramp detector (a test says so). It seeds
  the first sample of a series as the mean with `var=0, n=1` and returns `None` for it.
- **Error spike is a count, not a ratio.** The collectors publish only problem lines and never
  totals, so there is no denominator. Events seen while a service is frozen stay out of the
  baseline, so a long fault cannot raise its own bar. An *error event* is a Loki problem line
  (`source=LOKI, type=LOG`) or a Jaeger trace carrying a `span_id`; the score is
  `count / max(baseline, 1.0)`, so it is a ratio to a floored baseline, never a rate.
- **Latency persistence.** Real Boutique frontend p95 is bursty (median 16 ms, isolated spikes
  of 75 ms to 5 s). On recorded data a single breaching poll fires on 16% of polls, two in a row
  on 2%. Polls with fewer than `min_spans` spans are noise and are neither scored nor learned.
  The breach is `p95 > median * (1 + regression_pct/100) and p95 - median >= min_delta_ms`, so a
  tiny absolute regression on a tiny median never fires; the score is `p95 / max(median, 0.001)`.
- **Pod replacement (D29).** A killed or failed pod is replaced within seconds: CPU/memory read
  lower (they alert upward only), the restart counter belongs to the old pod, and a stateless
  service may log nothing. The new pod name is the evidence. On the recorded quiet-cluster
  fixture it finds exactly the three real frontend pod-kills and nothing else; a collection gap
  that expires every pod is relearned, not reported. Scaling up also fires (one replica on the
  testbed, so a new pod means a replacement). Severity is always `warning`, and the score is the
  fixed `score` param (5.0), not a statistic.
- **Call errors (D30).** On the testbed four services emit no traces of their own (cartservice,
  adservice, shippingservice, emailservice), so a failure in one of them is only visible in its
  callers' **client** spans. `error_spike` counts that span against the caller, which is why
  dev-01 ranked frontend — the symptom — first (top-1 0/5) while the `deepest_error_span`
  baseline scored 4/5. `call_error` re-keys the same count spike by the gRPC callee and records
  `caller`, which the RCA ranker walks as an observed failing edge (standard 06 section 6.3).
  It only accepts a callee it has already seen as some signal's `service`, so an unrelated
  operation name cannot invent a service, and it never attributes a self-call.
- **Severity** is coarse and set by each detector: Z-score/EWMA `critical` at 1.5x the threshold
  (always for a counter), error spike `critical` at twice `min_count`, latency `critical` at 3x
  the median, pod replacement always `warning`. Correlation refines it (standard 06c section
  06c.6).

## 5.6 The `Anomaly` shape

```python
class Anomaly(BaseModel):      # src/inframind/common/anomaly.py, frozen, extra="forbid"
    id: str                    # ULID, default_factory=new_ulid
    ts: datetime               # observation time of the source signal (tz-aware UTC)
    detector: str              # the detector's `name`: zscore | ewma | error_spike |
                               # latency_regression | pod_replaced | call_error
    service: str               # canonical lower-kebab, `unknown` rejected
    signal_id: str             # back-reference to the source Signal
    score: float               # raw detector score (signed z, residual in sigmas, count/baseline,
                               # ratio, or the fixed pod_replaced score); inf/nan rejected
    severity: Severity         # info | warning | critical
    attrs: dict[str, Any]      # detector-specific context, JSON-safe; always includes "frozen"
```

`detector` is a **plain `str`**, not a `Literal` — an earlier draft of this file listed the four
original values, and the model never enforced any of them. Adding a detector therefore needs no
change to `common/anomaly.py`; what pins the set is `DetectionEngine.default` and
`tests/unit/test_repo_metadata.py::test_detection_agent_matches_the_code`, which asserts the
detection agent's table has exactly six rows and that each file exists.

`attrs` is validated by `common/validation.py:json_safe_attrs`, so a detector cannot put a
non-JSON value (a `datetime`, a `set`, a `bytes`) in there and have it reach the bus.

It lives in `common/anomaly.py`, not in `detection/`, because the RCA stage may import only
`common` and receives anomalies inside `Incident`s on `stream:incidents` (standards 01 section 1.3).
`detection/anomaly.py` re-exports it so `from inframind.detection.anomaly import Anomaly` works.
`id` and `ts` are additions to the earlier draft: MTTD and windowing need the observation time.

## 5.7 The freeze discipline (D4)

- The incident tracker calls `coordinator.freeze(service, ts)` when it opens an incident and
  **renews** it on every further anomaly and on every `tick`. `BaselineFreezeCoordinator`
  (`detection/freeze.py`) fans the call out to every detector it was built with.
- The freeze is a **lease** of `BASELINE_FREEZE_WINDOW` seconds (default 300), stored as a
  per-service deadline `ts + lease`. While anomalies keep arriving the lease keeps renewing, so a
  live incident stays frozen for as long as it fires.
- If nothing renews it (the tracker went away), `BaselineFreezeCoordinator.expire(now)` releases
  it. `DetectionEngine.process` calls `expire(signal.ts)` **before** any detector scores the
  signal, so the release is decided by signal time, not the wall clock. That is the safety net D4
  describes as the "decay window".
- `unfreeze(service)` is called when the incident resolves after `cooldown_s` of quiet, or
  expires at `max_age_s` — but only for services no other active incident still holds
  (`tracker._release`).
- A frozen detector **keeps scoring** and so keeps emitting `Anomaly` objects; it just stops
  learning. A sustained fault therefore keeps firing, which is the point. Every anomaly carries
  `attrs["frozen"]` so a reader can tell which side of the freeze it was scored on.
- Known limitation: the sample that triggers the first anomaly is scored before the freeze
  applies, so it is learned once. The effect is one sample in a 60-sample window.

## 5.8 Tuning protocol

- **Dev split is for tuning.** Thresholds are chosen on `evaluation/scenarios/dev/`. The
  optimisation target is the F1 / MTTD trade-off the team agrees on.
- **Test split is for the report.** Numbers in the paper come from `evaluation/scenarios/test/`
  only. Tuning on the test set is a paper-disqualifying error.
- The defaults above are starting values grounded in recorded signals, not tuned results. The
  split is locked at the start of P7 and never re-shuffled. Standard 10 section 10.3 owns the
  counts and the `blocked` marker.

## 5.9 Tests

```
tests/unit/detection/test_base.py               # LastSeen, CounterDeltas, effective_std, metric_sample
tests/unit/detection/test_zscore.py             # synthetic series with a known spike
tests/unit/detection/test_ewma.py
tests/unit/detection/test_error_spike.py
tests/unit/detection/test_latency_regression.py
tests/unit/detection/test_pod_replacement.py    # D29
tests/unit/detection/test_call_error.py         # D30
tests/unit/detection/test_engine.py             # the six-detector order, the freeze fan-out
tests/unit/detection/test_freeze.py             # BaselineFreezeCoordinator leases
tests/unit/detection/test_config.py             # profiles, load_params, BASELINE_FREEZE_WINDOW
tests/unit/detection/test_replay.py             # recorded real signals, quiet and spiked
tests/unit/correlation/test_tracker.py          # incident lifecycle and the freeze it drives
tests/unit/correlation/test_worker.py           # signals in, incidents out
make smoke-detection                            # the live P4 gate
```

- Each detector unit test feeds a synthetic series with a known spike and asserts the detector
  fires with the expected score, stays quiet on the baseline and on a flat series, ignores a
  redelivered signal, and keeps scoring without learning while frozen.
- `test_engine.py` pins the evaluation order and the freeze fan-out, and carries
  `test_unfrozen_detectors_absorb_a_sustained_fault` — the D4 regression guard.
- `test_replay.py` replays 3516 real CPU/memory samples (`tests/fixtures/README.md`) and asserts
  no metric anomalies; it fails if the Z-score goes two-sided again or the std floor is lost.
  It is a regression guard, not an accuracy claim.
- `make smoke-detection` runs the collectors and the worker against the live testbed, applies a
  burst of load to the frontend, and checks that an incident opens within 60 s (`MTTD_S` in
  `testbed/smoke_detection.py`), the later anomalies are scored against one constant frozen
  baseline, and the incident resolves. It writes to its own incidents stream, so the real
  streams and consumer groups are left alone.
- Fault injection for the evaluation uses Chaos Mesh. `D2-Chaos-runtime` was **applied** on
  2026-11-16 (`chaosDaemon.runtime: containerd`, `socketPath: /run/containerd/containerd.sock`),
  so `container-kill` is live; the six Stress/NetworkChaos scenarios stay `blocked` until each is
  probed (standard 10, D26).

## 5.10 Hard rules

- **State is per service** (per `(service, metric)` for metrics). No global rolling windows.
- **Freeze on incident open, unfreeze on resolve; keep scoring while frozen.** D4. A detector that
  ignores freeze, or that stops firing under a freeze, is broken even if it scores well on dev.
- **Tune on dev, report on test.** D6. The two splits are sacred.
- **No DL in the detector.** D3. Statistical only.
- **Tunable parameters via env vars** `INFRAMIND_DETECTION_<DETECTOR>_<PARAM>` (upper case),
  loaded by `detection/config.py:load_params`; a bad value raises `ValueError` naming the
  variable. The freeze lease is `BASELINE_FREEZE_WINDOW` (unprefixed, read by
  `detection/config.py:freeze_window_s`); the incident cooldown is
  `INFRAMIND_CORRELATION_COOLDOWN_S`.
- **Use the signal's `ts`, never `datetime.utcnow()`.**
- **A detector may import only `common` and `detection`.** `detection` must never import
  `correlation`, `rca`, `llm`, `alerting`, `storage` or `api` (standards 01 section 1.3,
  `tests/unit/test_module_dag.py`).

## 5.11 The incident tracker and the worker (P4b)

`correlation/tracker.py` (`IncidentTracker`) turns anomalies into `Incident`s. It is **not**
one-incident-per-service any more: an anomaly joins an active incident when its service is
already in it or when it lands within `window_s` of that incident's last anomaly, so one burst
that lifts CPU on six services opens one incident, not six. The first anomaly freezes the
service, every later one renews the lease, and the incident resolves after `cooldown_s` of
signal-time quiet (or expires at `max_age_s`), which unfreezes the services no other active
incident still holds.

It publishes on open, on a severity raise, on a **new service** joining, on an
acknowledge/resolve/expire transition, and otherwise at most once per `update_interval_s` when
the evidence changed; `revision` counts publishes. The full contract — the fingerprint, the join
rule, retention, the state machine — is `06c-correlation-contract.md`.

`correlation/worker.py` consumes `stream:signals`, runs `DetectionEngine` and the tracker, and
publishes to `stream:incidents` (`python -m inframind.correlation.worker`). Alertmanager signals
are corroboration only: they attach to an active incident and never open one, because D7 keeps
raw alerts as the baseline InfraMind must beat.

## 5.12 Cross-reference

- **Skill:** `.claude/skills/add-detector/SKILL.md`.
- **Locked decisions:** D3 (no DL), D4 (baseline freeze), D6 (dev/test split), D29 (pod
  replacement), D30 (call errors). Rulings on where this standard changed:
  `docs/decision-tree.md`, entry `P4-detection-rulings`.
- **Next stage:** `06c-correlation-contract.md` — the `Incident` value, the fingerprint, the
  join rule, the state machine and the publishing cadence.
- **Evaluation:** `10-evaluation.md` — MTTD is the time from fault injection to the first
  `Anomaly.ts`.
