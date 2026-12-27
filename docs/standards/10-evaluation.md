# 10. Evaluation — replay harness, baselines, ablations
> standards · Process · InfraMind. Pairs with the `run-evaluation` skill in `.claude/skills/`.
> P7 replaces the P7 *intent* with the **implemented harness**.

## 10.1 The shape

```
src/inframind/evaluation/
├── __init__.py         public surface: baselines, ablations, schema, scoring, runner
├── config.py           EvalParams, load_eval_params — INFRAMIND_EVAL_* env keys
├── schema.py           ChaosSpec, ScenarioSpec, ResultRow, FixtureMeta (all frozen)
├── scenarios.py        YAML loader, dev/test split enforcement, blocked marker, soak rules
├── soak.py             fault-free soak window: false alarms per hour -> soak.json (10.6b)
├── scoring.py          top-1 / top-3 / MRR / latency / FPR; MethodAggregate
├── ablations.py        no-correlation / no-rca / no-llm / no-change-correlation
├── report.py           write_all: CSVs + summary.json + README, refuses unprovenanceed rows
├── baselines/          six D7 baselines; Baseline protocol; BaselineInput
└── runner/
    ├── replay.py       NDJSON fixture → determinstic pipeline → ResultRow
    ├── live.py         records fixtures on kind-*: inject, revert, read the bus (10.2)
    └── main.py         CLI: --set, --soak, --ablation, --no-baselines, --allow-blocked,
                        --allow-overwrite, --live, --scenario, --dry-run (10.9)

evaluation/
├── scenarios/
│   ├── dev/            11 YAMLs (7 runnable + 4 blocked on D2-Chaos-runtime)
│   ├── test/           9 YAMLs (6 runnable + 3 blocked on D2-Chaos-runtime)
│   └── soak/           1 YAML (fault-free window; never scored for accuracy)
├── fixtures/<scenario>/r<repeat>/   live recordings, written by `make eval-live`
│   ├── signals.ndjson.gz
│   ├── graph.json
│   └── meta.json
└── results/
    ├── phase7/         the default `INFRAMIND_EVAL_RESULTS_DIR`; gitignored
    └── final/          the single scored run, git-tracked — the paper's number source
```

**The corpus is committed.** `evaluation/fixtures/` holds 17 scenario directories and 272
tracked files: the 13 runnable scenarios' repeats, the soak window, and three directories that
record *refusals* (`no-fault-dev-02-container-kill-refused`,
`no-traffic-test-08-…`, `no-traffic-test-09-…`). `evaluation/results/final/` is the scored run
(20 per-`(split, method)` CSVs + `summary.json` + `soak.json` + `README.md` + `PROVENANCE.md`);
`.gitignore` blocks `evaluation/results/*` and re-admits only `.gitkeep` and `final/`. The
`phase7/` default is where an ad-hoc run lands, and it is never committed.

The DAG permits `evaluation` to import `common`, `correlation`, `detection`, `rca`, `llm`
— never `alerting`, `storage`, or `api` (asserted by `tests/unit/test_module_dag.py`).

## 10.2 Reproducibility — replay, not wall-clock replay

The pipeline is signal-time-driven (D6 property, locked as **D7-Replay** in
`docs/decision-tree.md`): given the same `Signal` stream at the same timestamps,
detection, correlation, and ranking are deterministic. So a run is a **pure function of
a fixture**.

`runner/replay.py` exposes:

- `replay_signals(path)` — strict parse, asserts ts ordering with `itertools.pairwise`.
- `load_graph_snapshot(path)` — deserialises a `ServiceGraph` from `graph.json`.
- `compute_fault_window(onset_ts, duration_s)` — the time bounds the runner scores against.
- `replay_run(fixture_dir, *, spec, scorer, method, method_kind, run_id, seed, repeat, ...)`
  — feeds the fixture through detection → correlation → ranking, returns one
  `ResultRow`.
- `_tune_correlation(params, *, window_s)` — widens the correlation window to at least
  the `window_s` passed in, so a fixture cannot be undiagnosable just because the
  default window is shorter than the fault duration.

`runner/live.py` is the cluster path. A live run **records; it never scores**: scoring
always replays the recording, so every number is reproducible from the fixture alone.
`LiveRunner.run_scenario(spec, repeat=k, record_to=...)`:

1. Asserts the kubeconfig context starts with `kind-` (`$KUBECONFIG` or
   `testbed/.kube/config`, never `~/.kube/config`) and pins `--context` on every call.
   No flag lifts this.
2. Refuses a blocked scenario unless `allow_blocked`, and an existing fixture unless
   `overwrite`.
3. Waits until `stream:signals` holds `max(warmup_s, INFRAMIND_EVAL_BASELINE_S)` seconds
   of history (default 600 s: the detectors need 10 samples, Prometheus is polled every
   30 s).
4. At `onset_ts`, applies the CR from `build_chaos_manifest` (selector →
   `labelSelectors` in `target_namespace`, extra `chaos.spec` keys verbatim, the
   scenario's `duration` so Chaos Mesh self-recovers) in `INFRAMIND_EVAL_CHAOS_NAMESPACE`
   (`chaos-testing`), or the `config_change` (`kubectl set env`).
5. Holds `duration_s`, reverts in a `finally` (delete the CR / `kubectl rollout undo`),
   then waits `cooldown_s + INFRAMIND_EVAL_SETTLE_S` (45 s).
6. Writes `signals.ndjson.gz` (signals observed from `onset - baseline` to the end,
   sorted by `ts`, gzip with no name or time in the header so equal data gives equal bytes;
   about 45 KiB per repeat instead of 600 KiB), `graph.json` (every `GraphUpdate` up to the end folded into a fresh
   `ServiceGraph`), and `meta.json` (`recorded_live: true`, `baseline_s`).

Each D6 repeat is its own recording in `r<repeat>/`; `fixture_dir_for(spec, params,
repeat)` is the only path builder. A missing repeat is logged (`fixture_missing`) and
produces no row, so the report's coverage shows the gap instead of reusing `r0`.
Hand-written fixtures for tests live in `tests/fixtures/eval/` and are never evaluated.

**Which incidents count, and which recordings are scored.** `replay_trace` judges each
incident by its latest snapshot: one that resolved before the fault is noise
(`noise_incidents`), never a detection, so a pre-fault blip cannot become a 0 s latency.
`baseline_problem` refuses a live recording only when an incident is still open at the
fault (it would absorb the fault) or more than `PRE_FAULT_ANOMALY_LIMIT` (20) anomalies
precede it (an earlier fault). Clean baselines show 0-6 anomalies per 10 min; an earlier
fault inside one showed 60-308. A config change is confirmed only when the updated replicas
are the only ones left (`rollout_state`): a new pod that never becomes Ready leaves the old
one serving and the fault never reaches traffic.

## 10.3 Scenarios — 21 YAMLs across the sacred split

`evaluation/scenarios/dev/` (11 files, tuning) and `evaluation/scenarios/test/` (9 files,
scored once), plus `evaluation/scenarios/soak/` (1 file, never scored for accuracy). Each
YAML:

```yaml
scenario_id: dev-podchaos-01-cartservice-pod-kill
set: dev
seed: 1001
fault_type: pod_kill
target_service: cartservice
target_namespace: default
duration_s: 180
warmup_s: 60
cooldown_s: 60
expected_root_cause: cartservice
expected_affected_services: [cartservice, checkoutservice, frontend]
chaos:
  kind: PodChaos
  spec: {action: pod-kill, mode: one, selector: {label: app, value: cartservice}}
metrics_to_assert: [container_restarts_total, cpu_cores, span_latency]
repeats: 5
```

Service names, the namespace and `expected_affected_services` are Online Boutique's
(`testbed/boutique/`): the affected set is the target plus every service that reaches it
through calls, taken from the manifests' `<callee>:<port>` env vars.
`test_scenarios_match_the_online_boutique_testbed` derives that call graph and fails on any
mismatch. `metrics_to_assert` uses the logical metric names the collectors emit
(`cpu_cores`, `memory_working_set_bytes`, `container_restarts_total`, and the Jaeger
collector's `span_latency`).

Every key of `chaos.spec` other than `action`/`mode`/`selector` (`containerNames`,
`stressors`, `delay`, `direction`) is kept in `ChaosSpec.params` for the live runner. The
loader rejects a fault Chaos Mesh cannot apply (`scenarios.CHAOS_ACTIONS`): PodChaos takes
`pod-kill`/`pod-failure`/`container-kill` (the last needs `containerNames`), StressChaos
takes no `action` and needs `stressors`, and the selector must name `target_service`.

`chaos` may be omitted only when a `config_change` block describes the fault instead (the
test-06 Deployment edit); a scenario with neither is a load error. `ScenarioSpec.is_blocked` returns `True` when `status: blocked`
or `block_status: <reason>` is present in the file, and `fixture_dirname` is the
canonical subdirectory of `evaluation/fixtures/`.

A malformed scenario is a **load error at import time**, not a silent skip — a scenario
you meant to run that never loaded is worse than a crash.

### The dev/test split is enforced in code

- `scenarios.parse_scenario` rejects a file whose `set` field disagrees with the
  directory.
- `scenarios.load_set("dev")` refuses a file declaring `set: test` (and vice versa).
- `scenarios.assert_disjoint(dev, test)` is the test that makes the split sacred.
- `EvalParams(scenario_set="test")` is allowed; the harness never refuses it. What it
  refuses is **tuning on the test set** — every dev path runs on `load_set("dev")` and
  the report author must consciously choose `eval-all` or `--set test`.

### Coverage against the 12 locked scenarios (D6)

| Scenario | Fault | Chaos | Status |
|---|---|---|---|
| dev-01 | pod-kill, cartservice | PodChaos | runnable |
| dev-02 | container-kill, shippingservice | PodChaos | runnable (containerd runtime, verified live) |
| dev-03 | pod-kill, productcatalogservice | PodChaos | runnable |
| dev-04 | cpu-stress, cartservice | StressChaos | blocked — D2-Chaos-runtime |
| dev-05 | memory-stress, paymentservice | StressChaos | blocked — D2-Chaos-runtime |
| dev-06 | network delay, emailservice | NetworkChaos | blocked — D2-Chaos-runtime |
| dev-07 | network partition, cartservice | NetworkChaos | blocked — D2-Chaos-runtime |
| dev-08 | pod-kill, recommendationservice | PodChaos | runnable |
| dev-09 | pod-failure, currencyservice | PodChaos | runnable |
| dev-10 | `EXTRA_LATENCY=1s` rollout, productcatalogservice | none (`config_change`) | runnable |
| dev-11 | bad `PRODUCT_CATALOG_SERVICE_ADDR` rollout, frontend (caller bug) | none (`config_change`) | runnable |
| test-01 | pod-kill, checkoutservice | PodChaos | runnable |
| test-02 | container-kill, cartservice | PodChaos | blocked — D2-Chaos-runtime (daemon) |
| test-03 | pod-failure, paymentservice | PodChaos | runnable |
| test-04 | cpu-stress, currencyservice | StressChaos | blocked — D2-Chaos-runtime |
| test-05 | network delay, checkoutservice | NetworkChaos | blocked — D2-Chaos-runtime |
| test-06 | bad `REDIS_ADDR` rollout, cartservice | none (`config_change`) | runnable |
| test-07 | container-kill, emailservice | PodChaos | runnable |
| test-08 | bad `PRODUCT_CATALOG_SERVICE_ADDR` rollout, recommendationservice | none (`config_change`) | runnable |
| test-09 | pod-failure, productcatalogservice | PodChaos | runnable |

No `(fault_type, target_service)` pair appears in both splits
(`test_no_fault_appears_in_both_splits`). **13 of the 20 are runnable** (7 dev + 6 test), which
is what `test_d6_has_at_least_twelve_runnable_scenarios` asserts (≥12 distinct runnable
scenarios, no duplicate `(fault_type, target_service)` among them). The split counts are
pinned too: 11 dev = 7 runnable + 4 blocked, 9 test = 6 runnable + 3 blocked
(`test_dev_set_is_eleven_scenarios`, `test_test_set_is_nine_scenarios`). Since
D2-Chaos-runtime (containerd runtime, 2026-11-16) `container-kill` injects (verified live) and
dev-02 is runnable again; test-02 and the six Stress/NetworkChaos scenarios stay blocked until
each is probed live. dev-11 (a bad frontend rollout, the live D30 caller-bug check) and test-09
(`pod-failure` on productcatalogservice) were added while container-kill was refused.

**Exactly 7 files carry the blocked marker** — dev-04/05/06/07 and test-02/04/05
(`test_blocked_scenarios_all_carry_d2_chaos_runtime_docker` asserts `len(all_blocked) == 7`
and that every one carries the same `block_reason`). Each carries
`# block_status: d2_chaos_runtime_docker` and `status: blocked`. The runner **refuses** them by
default (exit code 3, message in stderr). With `--allow-blocked`, the runner still runs but
emits rows with `blocked=True` — never a fabricated accuracy.

## 10.4 ResultRow — the frozen result schema

One `ResultRow` per `(scenario_id, seed, method)`. Frozen because P9 LaTeX tables read
these fields directly and a rename becomes a paper bug.

| Field | Type | Meaning |
|---|---|---|
| `scenario_id` | str | The YAML's `scenario_id`. |
| `seed` | int | The seed that ran. ULID `run_id` ties back to the raw fixture. |
| `repeat` | int | 0..`repeats-1` for that seed. |
| `method` | str | `infra` \| baseline name \| ablation name. |
| `detected` | bool | Did an incident open within the window? |
| `top1_correct` | bool | Predicted service == `expected_root_cause`. |
| `top3_correct` | bool | Expected is in the top 3. |
| `reciprocal_rank` | float | `1/rank` of the expected service, 0.0 if absent. |
| `rank` | int | 0 if absent. |
| `detection_latency_s` | `float \| None` | Fault onset → first incident-open publish. |
| `false_positive` | bool | Incident opened during the fault-free window. |
| `scenario_set` | str | `dev` \| `test`. |
| `run_id` | str | Pinned; ties the row back to the raw fixture. |
| `expected_root_cause` | str | Carried for the report writer. |
| `predicted_root_cause` | `str \| None` | Top-ranked service or `None` if undetected. |
| `blocked` | bool | `True` when the scenario was a blocked one. |

`scoring.score(rows)` aggregates to `MethodAggregate`:

| Field | Meaning |
|---|---|
| `count` | number of `ResultRow` in the bucket |
| `top1`, `top3`, `mrr` | means over the bucket |
| `detected_rate` | `mean(detected)` |
| `median_latency_s` | `None` if all rows undetected, not 0.0 |
| `false_positive_rate` | `mean(false_positive)` |

`default_scorer(spec, seed, repeat, *, method, method_kind, run_id, detected, ranked,
detection_latency_s, false_positive, blocked)` is the seam that turns a ranked list into
a scored row.

### Spread and uncertainty (D6)

Every aggregate also carries, for `top1`, `top3` and `mrr`: `<metric>_std`, the sample
standard deviation over the runs (run `k` = every scenario's repeat `k`), and
`<metric>_ci95`, a 95% cluster-bootstrap interval that resamples whole scenarios
(10,000 resamples, fixed seed), so the five repeats of one scenario never count as five
independent samples. `scenarios` and `runs` give the coverage. A `null` means too few
runs or scenarios to compute it.

## 10.5 The six baselines (D7)

| # | Baseline | What it does | Why it is in the set |
|---|---|---|---|
| 1 | `raw_alertmanager` | Ranks the application services Alertmanager alerted on in the incident window, most alerts first. No alert: it ranks nothing (a miss). | The "what do we already have" floor. |
| 2 | `random_service` | A seeded random order of the service set; the seed is per run (`seed*1000 + repeat`). | The chance floor. Proves top-1 > chance. |
| 3 | `highest_error_service` | Ranks services by error events (Loki problem lines + Jaeger error spans) in the incident window; services with none are not ranked. | The obvious heuristic an SRE writes first. |
| 4 | `deepest_error_span` | Follows each erroring Jaeger span to its target (a failing client span points at the gRPC service it called, e.g. `hipstershop.CartService/GetCart` -> `cartservice`) and ranks by call-graph depth, then error count. | The trace-only heuristic; RCA's closest competitor. |
| 5 | `pagerank` | Runs the P5 `rank_pagerank` on the replayed incident: same symptoms, anomalies, graph and window InfraMind ranked. No incident: ranks nothing. | Proves the graph term earns its keep. |
| 6 | `llm_only` | The LLM names a root cause from evidence alone. **Not run yet:** replay calls no LLM, so the row is skipped and logged (`baseline_not_run`) until LLM answers are recorded per run. | D1's control: the LLM alone must score near chance. If it scores high, that is a finding about the evaluation, not a reason to change the code. |

Every baseline ranks from the same `ReplayTrace` as InfraMind (`replay.replay_trace`): the
same detected incident, its window (`first opened_at` to last update, never the ground-truth
fault window) and its anomalies, each counted once. Evidence-based baselines never append an
alphabetical tail of services they have no evidence for: an earlier version fell back to
alphabetical order, so four baselines all answered `adservice` and scored a free top-3 when
the root cause sorted second. With no incident, baselines read the whole recording.

`BASELINE_NAMES` is the locked tuple. `Baseline` is a `Protocol` with one method:
`rank(baseline_input, summary_text='') -> list[str]`. `BaselineInput` is frozen; an empty
service set raises `EmptyServiceSet`.

## 10.6 Ablations

| Variant | What it changes |
|---|---|
| `no-correlation` | `CorrelationParams.enabled = False`. Every anomaly is its own incident. |
| `no-rca` | Graph term zeroed; `low_confidence_multiplier` reverts to 1.0. Ranking falls back to score order. |
| `no-llm` | The summary stage is skipped. |
| `no-change-correlation` | `RCAParams.w_change_correlation = 0.0`. |

`make eval-all` includes the ablations: the test split is scored once (D6), so its
ablation rows (`no-change-correlation` only means something there) come from that same run.

`ABLATION_NAMES` is locked: `("no-correlation", "no-rca", "no-llm", "no-change-correlation")`.
Each is a one-line substitution into `replay_run`; each is unit-tested. `--ablation`
(`make eval-ablation`) replays every scored fixture once per ablation and writes one
`method_kind: ablation` row each, next to the `infra` row (`runner/main.py`
`_run_ablations`; `ranker_params_for` / `correlation_params_for` pick the parameters).

Two limits of the replay, to state with the numbers:

* `no-change-correlation` can only differ on fixtures that carry `changes.json` (recorded
  after D22). No dev fixture does, so on dev it equals `infra` by construction.
* `no-correlation` ranks every incident of the fixture together, as `infra` does, so it
  changes neither top-1 nor detection latency. What correlation buys is fewer incidents
  (and alerts) per fault, which these rows do not measure.

### The D1 invariant — `no-llm` cannot change the ranking

`no-llm` is the interesting one: the LLM is presentation-only (D1), so
**top-1 accuracy must be byte-identical with and without it.** If it is not, a code
path is leaking model output into a decision — that is a bug this ablation exists to
catch. The invariant is asserted in `tests/unit/evaluation/test_ablations.py` on a
hand-built graph + anomalies, and on every real fixture at run time: a `no-llm` row whose
decision differs from the `infra` row stops the run with exit code 7 and writes nothing.

## 10.6b The soak window — false alarms per hour (D6)

The soak set lives in `evaluation/scenarios/soak/` and is **never** part of the dev/test
accuracy numbers: `--soak` replaces `--set`, and its result goes to `soak.json`, not
`summary.json`. A soak scenario declares `set: soak` and `fault_type: none`, carries no
`chaos`, `config_change` or `expected_root_cause`, has a 30-60 min `duration_s`, and needs
one repeat; anything else is a load error.

* **Record** (`make eval-live-soak`, load generator on): the recorder applies every guard
  a fault recording does (unbroken baseline, traffic, change log) and then records the
  window **without injecting anything**. `meta.json` carries `"fault_free": true`;
  `onset_ts` is the start of the window and `window_s` its length.
* **Score** (`make eval-soak`): the signals are replayed through the **live** detection +
  correlation defaults (`detect_incidents` with `CorrelationParams()`). Not the fault
  replay's correlation window, which is widened to the scenario window: over 45 minutes
  that would merge separate false alarms into one. Every distinct incident that opens
  inside the window is a false alarm; incidents that open in the baseline before it are
  not counted (the detectors start cold there, as on every fixture).
* **Report**: `soak.json` holds the pooled `false_alarms_per_hour`, each run's incidents
  (id, opened_at, services), and, for the D7 raw-Alertmanager baseline, the distinct
  `(alertname, service)` alerts that fired in the same window.

## 10.7 EvalParams — environment

`EvalParams` honours the `INFRAMIND_EVAL_*` prefix (uses `inframind.common.config.load_prefixed`).
Every field is reachable from the environment except `seed_override`, which `load_eval_params`
maps explicitly from the shorter `INFRAMIND_EVAL_SEED`. `tests/unit/test_repo_metadata.py::test_eval_config_fields_are_all_documented_in_standard_10` keeps this table and the loader
in step — a key documented here that the loader ignores is the same silent-default bug, one
layer over.

| Variable | Default | Meaning |
|---|---|---|
| `INFRAMIND_EVAL_SCENARIO_SET` | `dev` | `dev` or `test`. |
| `INFRAMIND_EVAL_REPEATS` | 5 | D6: ≥5 runs per scenario. |
| `INFRAMIND_EVAL_SEED` | unset | Overrides the scenario's seed; bit-reproducible. |
| `INFRAMIND_EVAL_FIXTURE_DIR` | `evaluation/fixtures` | NDJSON replay corpus. |
| `INFRAMIND_EVAL_RESULTS_DIR` | `evaluation/results/phase7` | Where numbers land. The scored run points this at `evaluation/results/final`. |
| `INFRAMIND_EVAL_DETECT_WINDOW_S` | 120.0 | Grace period between fault onset and incident deadline. |
| `INFRAMIND_EVAL_ALLOW_BLOCKED` | `false` | When `false`, a blocked scenario aborts the run. |
| `INFRAMIND_EVAL_ALLOW_OVERWRITE` | `false` | When `false`, refuses to overwrite a results directory that has content. |
| `INFRAMIND_EVAL_RUN_BASELINES` | `true` | Whether the runner reports six baseline rows in addition to `infra`. |
| `INFRAMIND_EVAL_BASELINE_S` | 600.0 | Live recording only: seconds of pre-fault `stream:signals` history the fixture must carry (the detectors need 10 samples and Prometheus is polled every 30 s). |
| `INFRAMIND_EVAL_BASELINE_MAX_GAP_S` | 120.0 | Live recording only: a gap longer than this between two `stream:signals` entries ends the baseline, so stale entries from before a stack restart never count. Four Prometheus polls. |
| `INFRAMIND_EVAL_SETTLE_S` | 45.0 | Live recording only: extra seconds the recorder waits after the cooldown so the collectors publish the recovery. |
| `INFRAMIND_EVAL_CHAOS_NAMESPACE` | `chaos-testing` | Live recording only: the namespace the Chaos Mesh CRs are created in. |
| `INFRAMIND_EVAL_API_URL` | `http://localhost:8080` | Live recording only: the InfraMind API the recorder reads the K8s change log from (`GET /change-events`, D22), so a fixture carries the change events the live RCA ranked with. |
| `INFRAMIND_EVAL_INJECT_TIMEOUT_S` | 180.0 | Live recording only: how long the recorder waits for proof the fault took effect (Chaos Mesh `AllInjected`, or a new Deployment generation) before it gives up. |
| `INFRAMIND_EVAL_INJECT_POLL_S` | 2.0 | Live recording only: the poll interval for that proof. |
| `INFRAMIND_EVAL_MIN_BASELINE_GRAPH_UPDATES` | 100 | Live recording only: the traced calls (`stream:graph-updates` entries) the baseline window must hold before a fault is injected; 0 disables. Boutique's load generator is off by default, so run `make loadgen-on` about 10 min before `make eval-live`. |

## 10.8 Makefile targets

```makefile
eval:            ## Replay the dev set through InfraMind + all baselines
	$(RUN) -m inframind.evaluation.runner.main --set dev

eval-all:        ## Dev + test, baselines and ablations. The scored-once run.
	$(RUN) -m inframind.evaluation.runner.main --set all --ablation

eval-soak:       ## Score the recorded fault-free window: false alarms per hour (D6).
	$(RUN) -m inframind.evaluation.runner.main --soak

eval-ablation:   ## The four ablations.
	$(RUN) -m inframind.evaluation.runner.main --set dev --ablation
```

All four replay. `make eval-live [EVAL_SET=dev|test|all] [SCENARIO=<id>]` and
`make eval-live-soak` are the only targets that reach for `kubectl`; they record fixtures
and are run by a human against `kind-inframind` after `make up` and `make loadgen-on`.

## 10.9 The `runner.main` CLI

```
inframind.evaluation.runner.main [--set {dev|test|all}]
                                 [--soak] [--ablation] [--no-baselines]
                                 [--allow-blocked] [--allow-overwrite]
                                 [--live] [--scenario ID ...] [--dry-run]
```

**There are no `--repeat`, `--seed`, `--fixture-dir` or `--results-dir` flags.** `build_parser`
(`runner/main.py`) declares exactly the ten above. Every knob those four names suggested is an
`INFRAMIND_EVAL_*` env key instead (10.7): `INFRAMIND_EVAL_REPEATS`, `INFRAMIND_EVAL_SEED`,
`INFRAMIND_EVAL_FIXTURE_DIR`, `INFRAMIND_EVAL_RESULTS_DIR`. That is also why every Makefile
eval target is a bare `--set`/`--soak`/`--ablation` call — the overrides travel in the
environment, as the Makefile comment says.

`--live` records the missing `r<repeat>` fixtures of every selected runnable scenario and
skips blocked ones (unless `--allow-blocked`); it writes no results. `--scenario` (repeatable)
narrows any run to the named scenario ids. `--no-baselines` is the CLI twin of
`INFRAMIND_EVAL_RUN_BASELINES=false` (`run_baselines=params.run_baselines and not args.no_baselines`).
`--live` is deliberately wired to no Make target except `eval-live` / `eval-live-soak`.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | Run completed; results written. |
| 2 | Result-row validation failed (a row without `run_id` provenance). |
| 3 | A blocked scenario was present and `--allow-blocked` was not set. |
| 4 | The results directory exists and `--allow-overwrite` was not set. |
| 5 | `--live`: not a `kind-*` context, no kubectl, or a recording failed. |
| 6 | `--soak`: no soak fixture is recorded (nothing is written; record one first). |
| 7 | `--ablation`: a `no-llm` row decided differently from `infra` (D1 violated). |

`--dry-run` prints the resolved plan (per-scenario row count, baseline list, ablation list)
and exits 0 without writing anything.

## 10.10 The results directory — the "no hand-written numbers" rule

`report.write_all(rows, results_dir, *, params, allow_overwrite=False)` writes into whatever
`INFRAMIND_EVAL_RESULTS_DIR` points at (`evaluation/results/phase7` by default):

- `<results_dir>/<scenario_set>_<method>.csv` — one row per run, 18 columns in the order
  `report.CSV_COLUMNS` pins (`scenario_id`, `seed`, `repeat`, `method`, `method_kind`,
  `detected`, `top1_correct`, `top3_correct`, `reciprocal_rank`, `rank`,
  `detection_latency_s`, `false_positive`, `scenario_set`, `run_id`, `expected_root_cause`,
  `predicted_root_cause`, `blocked`, `notes`). Keep it in sync with `ResultRow.as_csv_row`.
- `<results_dir>/summary.json` — aggregates + `generated_at` + the `(scenario_id, seed)`
  provenance of every input row + a `coverage` block + the `EvalParams` echo.
- `<results_dir>/README.md` — states plainly: *"these numbers were produced by `make eval`;
  no number in this directory was written by hand."*

### Two directories, one tracked

`phase7/` is the default target of an ad-hoc run and is **gitignored**.
`evaluation/results/final/` is the **one scored run** and is **git-tracked on purpose** — it is
the paper's number source and `paper/tools/gen_results.py` reads `RESULTS =
evaluation/results/final` and nothing else. `.gitignore` blocks `evaluation/results/*` and
re-admits only `.gitkeep` and `final/`.

`final/` holds 24 files: 20 per-`(split, method)` CSVs (2 splits × 10 methods), `summary.json`,
`soak.json`, a `README.md` and a `PROVENANCE.md`. The provenance file records the date
(2026-12-07), the commit (`e3c7f48` on `dev-rifat`, clean tree), the exact commands, and the
known limits that must be reported with the numbers. **Never hand-edit a file under `final/`** —
re-run the harness instead, and expect the CSVs to differ only where the corpus changed. The
whole config in `.pre-commit-config.yaml` carries a top-level `exclude: ^evaluation/results/final/`
so no hook may rewrite the scored run's CSVs (they use `\r\n`, as Python's `csv` module does).

### The `coverage` block — the anti-misread guard

An aggregate is only meaningful against its denominator. `summary.json` therefore carries:

```json
"coverage": {
  "dev": {
    "scenario_count": 7,
    "scenarios": ["dev-config-10-...", "dev-podchaos-01-...", "..."],
    "methods": ["deepest_error_span", "highest_error_service", "infra", "..."],
    "blocked_scenarios": []
  }
}
```

plus a `warnings` list when the corpus is partial or a blocked row contributed. A bare
`top1: 1.000` over 10 rows reads like a perfect result until you notice the corpus was 2
scenarios, not 8 — `coverage` is what stops that being cited as the D6 matrix. **P9's
`results-to-latex` must prefix any aggregate with its `coverage` line.**

`prepare_dir` raises `FileExistsError` on a non-empty directory unless
`INFRAMIND_EVAL_ALLOW_OVERWRITE=1`. An evaluation run is a deliberate act.

**The rule is provenance, not absence.** P9's "never invent a number" is enforced by the fact
that a hand-written CSV would have no `run_id` provenance and `report._validate_rows` rejects
one before it reaches the directory (see 10.11) — not by shipping an empty directory. The
numbers *are* committed, in `final/`, with the commands that produced them.

## 10.11 Tests

**Unit** (`tests/unit/evaluation/`, 11 modules):

- `test_scenarios.py` — every YAML parses into a `ScenarioSpec`; malformed specs raise;
  **dev and test `scenario_id` sets are disjoint**; `assert_disjoint(dev, test)` succeeds;
  the split counts are pinned (11 dev = 7+4, 9 test = 6+3); exactly **7** files carry the
  blocked marker and all 7 carry the same reason; ≥12 runnable scenarios with no duplicate
  `(fault_type, target_service)`.
- `test_replay.py` — replay is deterministic (same fixture twice → identical ranking);
  NDJSON ts-ordering is enforced; the seed fixtures replay to top-1.
- `test_scoring.py` — top-1 / top-3 / MRR / latency / FPR on hand-computed fixtures;
  `default_scorer` is the seam.
- `test_baselines.py` — each of the six returns a valid ranking from a fixture; each
  refuses an empty service set.
- `test_baseline_inputs.py` — the frozen `BaselineInput` the six baselines rank from.
- `test_config.py` — `EvalParams` defaults and the `INFRAMIND_EVAL_*` overrides.
- `test_ablations.py` — **`no-llm` produces byte-identical ranking** (the D1 invariant).
- `test_report.py` — a results row without `run_id` provenance is rejected; overwrite is
  refused without the flag.
- `test_soak.py` — the fault-free window scores false alarms per hour, not accuracy.
- `test_live.py` — the recorder with fakeredis, a fake kubectl and a fake clock (CR shape,
  revert on interrupt, baseline wait, paging, `--live` CLI).
- `test_module_dag.py` (in `tests/unit/`, not `tests/unit/evaluation/`) — `evaluation` does
  not import `storage`, `alerting`, or `api`.

**Integration** (`tests/integration/test_evaluation_replay.py`): the full replay path over
the synthetic corpus in `tests/fixtures/eval/` with no cluster. The recorder itself is unit
-covered by `test_live.py` above, not here.

## 10.12 Hard rules

- **D6: ≥12 scenarios × 5 runs + fault-free soak.** Numbers in the paper come only from
  this matrix. 13 of the 20 scenarios are runnable today (7 dev + 6 test).
- **D6: dev/test split.** Never tune on test.
- **D7: 6 baselines.** `BASELINE_NAMES` is a frozen tuple. Adding or removing one is a
  D-change.
- **Never invent a number.** Every result is from `evaluation/results/final/` — the one
  scored run. `PROVENANCE.md` names the commands; `report._validate_rows` rejects a row with
  no `run_id`, and no pre-commit hook may rewrite the CSVs.
- **Every scenario has a `seed`.** No scenario without a seed. `seed_override` records
  the override; the row carries the actual seed used.
- **Replays are signal-time-driven.** No `datetime.utcnow()` inside correlation; no wall
  clock inside `replay_run`.

## 10.13 What is and is not committed

- **Recordings are committed.** 17 scenario directories / 272 tracked files under
  `evaluation/fixtures/`, including three that record a *refusal*
  (`no-fault-dev-02-container-kill-refused`, `no-traffic-test-08-…`, `no-traffic-test-09-…`)
  rather than a fault. `signals.ndjson` is stored gzipped (`signals.ndjson.gz`, no name or
  time in the header so equal data gives equal bytes), which is what keeps a repeat near
  45 KiB instead of 600 KiB.
- **The scored numbers are committed**, in `evaluation/results/final/` (10.10). An ad-hoc
  `phase7/` run is not.
- **The `llm_only` baseline has no rows.** Replay calls no LLM, so the row is skipped and
  logged (`baseline_not_run`) until LLM answers are recorded per run. The paper must state
  that the D7 set is five measured baselines plus one not run.
- **LaTeX / `results-to-latex`.** P9. P7 produces JSON and CSV; `paper/tools/gen_results.py`
  renders the tables and charts from `final/` alone.

## 10.14 Cross-reference

- **Skills:** `.claude/skills/run-evaluation/SKILL.md`.
- **Locked decisions:** D6 (matrix), D7 (baselines), **D7-Replay** (signal-time replay is
  the reproducibility mechanism — in `decision-tree.md`), **D2-Chaos-runtime** (chaos
  kind/containerd — in `decision-tree.md`).
- **Correlation contract:** `docs/standards/06c-correlation-contract.md`.
- **Paper writing:** `docs/standards/12-paper-writing.md` — where these numbers land.
- **Results → LaTeX:** `.claude/skills/results-to-latex/SKILL.md`.
