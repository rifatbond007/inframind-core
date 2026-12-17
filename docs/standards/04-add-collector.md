# 4. Add a collector — Prometheus / Loki / Jaeger / Alertmanager
> standards · Python conventions · InfraMind. Pairs with the `add-collector` skill in `.claude/skills/add-collector/SKILL.md`. This file is the rationale and the worked example. The three pull collectors live in `src/inframind/ingestion/`; the Alertmanager webhook is the only push ingress and lives in `src/inframind/api/alertmanager.py` (section 4.10).

## 4.1 The shape every pull collector has

```
src/inframind/ingestion/<backend>.py
```

```python
from __future__ import annotations

class <Backend>Collector:
    """Polls <backend> on an interval and publishes new observations to the bus."""

    def __init__(
        self,
        client: httpx.AsyncClient,      # base_url is the backend, see runner.py
        redis: Redis,
        *,
        interval_s: int = 30,
        stream: str = stream_keys.SIGNALS,
        state: State | None = None,     # only where the backend needs it; see below
        clock: Callable[[], datetime] = utcnow,
    ) -> None: ...

    async def poll_once(self) -> int: ...        # one pass; returns the number published
    async def run(self, stop: asyncio.Event) -> None: ...   # poll until `stop` is set


def <row|entry|trace>_to_signal(...) -> Signal | None: ...   # pure mapping, module level


async def amain() -> None:
    await run_collector(
        lambda client, redis, interval_s: <Backend>Collector(client, redis, interval_s=interval_s),
        url_env="<BACKEND>_URL", default_url="http://localhost:3xxxx",
        interval_env="<BACKEND>_INTERVAL_S",
        timeout_s=15.0,     # optional; the httpx client timeout
    )
```

`ingestion/runner.py` (`run_collector`) builds the clients from the environment (`<BACKEND>_URL`,
`<BACKEND>_INTERVAL_S`, `REDIS_URL`), configures logging, starts the worker metrics endpoint,
installs the SIGINT/SIGTERM handlers (unless a `stop` event is passed in, which is what a test
does) and closes both clients on every exit path, including a collector crash. A collector module
must not repeat that code. The `build` callable takes `(client, redis, interval_s)` and returns
anything satisfying the `Collector` protocol — a class with `async def run(self, stop)`.

**The template is a shape, not a contract.** Two things vary by backend, and both are load-bearing:

- **The mapping function's name and return type.** `row_to_signal` (Prometheus) and
  `entry_to_signal` (Loki) return `Signal | None`. Jaeger's `trace_to_outputs` returns a
  `TraceOutputs` dataclass — `updates: list[GraphUpdate]`, `errors: list[Signal]`,
  `server_spans: list[(service, duration_ms, is_error)]` — because one trace yields graph samples
  *and* signals, and the p95 latency signal is assembled in `_publish_stats` from the spans
  accumulated across the whole poll.
- **The keyword-only extras.** `PrometheusCollector` takes `queries: tuple[MetricQuery, …]`;
  `LokiCollector` takes `query`, `initial_lookback_s`, `overlap_s`, `limit`;
  `JaegerCollector` takes `settle_s`, `overlap_s`, `initial_lookback_s`, `limit` and **two** stream
  keys (`signals_stream`, `graph_stream`).

**`state` is not universal.** Only the two collectors whose backend returns an unbounded,
overlapping window take it: `LokiCollector` and `JaegerCollector`, both defaulting to
`MemoryState()` and both wired to `CollectorState(redis, "<backend>")` in their `amain`.
`PrometheusCollector` has **no** `state` parameter — it dedups with an in-process
`dict[(metric, pod), datetime]` cursor (`_cursor`), which is enough because a `query_range` over
`[now - 2*interval, now]` returns the same sample timestamps every poll. That cursor is pruned to
`_CURSOR_TTL_INTERVALS` (10) intervals. So "every collector takes `state`" is false; write the
collector the backend needs, not the template.

## 4.2 Three responsibilities, three places

- **The mapping function** (`row_to_signal`, `entry_to_signal`, `trace_to_outputs`) is pure: it
  takes the backend's shape and returns `Signal`(s), or `None` for an observation that is not a
  signal. It never touches the network, so its tests need no mocks. The Loki and Jaeger mappers
  are where classification and redaction live, which is why they stay pure: `classify_line`
  decides whether a line is a `warning` or an `error` at all (a `debug` JSON line that merely
  mentions "error" is dropped, because an explicit level key always wins), and the Jaeger mapper
  drops spans whose process has no `serviceName` and ignores the exporter's own
  `opentelemetry.proto.*` self-instrumentation spans.
- **`poll_once()`** queries, maps and publishes one pass. It catches at the network boundary
  (`httpx.HTTPError`, `ValueError` from bad JSON or a non-`success` status, `KeyError` /
  `TypeError` from an unexpected body), logs with context, and returns the count. Prometheus runs
  several queries per pass, so **one failing query must not block the others** — it logs
  `prometheus_query_failed` and `continue`s. Loki and Jaeger issue one query per pass and return
  `0` on failure.
- **`run(stop)`** loops `poll_once()` until `stop` is set and never raises on backend or bus
  failures. It is `common.lifecycle.poll_until_stopped(poll_once, stop, interval_s)`; the loop
  itself belongs in `common/`, not in each collector. It logs `collector_started` with the backend
  name and interval before the first poll.

A collector imports only from `common/` (and its own package). It never calls `detection`.

## 4.3 Publishing and not republishing

Publish with `inframind.common.bus.publish(redis, signal, stream=…)`; it XADDs one field named
`data` with an approximate `MAXLEN`, returns `None` for a signal whose service is `unknown`, and
raises `BusError` when Redis rejects the write. The Jaeger collector also uses
`publish_graph_update` for `stream:graph-updates` (D21). Never call `xadd` directly. A collector
always passes `stream=` explicitly, because the integration tests publish into a throwaway key.

The bus consumer deduplicates on `Signal.id`, but a pull collector re-reads an overlap behind its
cursor to absorb backend delay, and a fresh `Signal` gets a fresh id. So the collector must itself
avoid republishing. Where the backend needs it, keep a cursor and a set of already-published keys
in a `State` (`common/collector_state.py`): `CollectorState` is Redis-backed and namespaced by
collector name (`cursor:<name>`, `seen:<name>:<key>`, every key with a 3600 s TTL, because Redis is
a conduit, D20); `MemoryState` is the process-local fallback, bounded at 50 000 keys. **Mark a key
only after its publish succeeded**, and hold the cursor back when the bus failed, so a Redis
outage retries instead of losing data. Give the production collector
`CollectorState(redis, "<backend>")` so a restart does not replay.

How each backend gets there:

| Backend | Dedup identity | Overlap |
|---|---|---|
| Prometheus | in-process `_cursor[(metric, pod)] -> datetime`; a sample whose `ts` is not newer than the last published is skipped | none needed — the `query_range` window `[now - 2*interval, now]` returns the same sample timestamps every poll |
| Loki | seen key `pod:ts_ns:blake2b(line, digest_size=8)` | `overlap_s` (10 s) behind the newest entry seen, after an `initial_lookback_s` (60 s) first poll |
| Jaeger | seen key = the trace id | `overlap_s` (30 s) behind the cursor, after an `initial_lookback_s` (120 s) first poll; traces are read only after a `settle_s` (10 s) delay because the spans of one trace arrive over time |

The two `State` collectors load the cursor lazily on their first poll (`_cursor_loaded`) and save
it only when the pass completed, so a bus outage leaves the cursor where it was. Jaeger goes
further and marks each trace seen **after** publishing that trace whole — at worst one trace's
graph updates are duplicated on the next poll, never lost. Prometheus advances its cursor per
signal, and only after `publish` returned without raising; a `BusError` returns `0` for that row
and leaves the cursor untouched.

## 4.4 Worked example: the Prometheus collector

Online Boutique's services are gRPC and expose no per-service request metrics, so the queries in
`ingestion/prometheus.py` are per-pod cAdvisor and kube-state-metrics series, scoped to
`_NAMESPACE` and excluding the `POD` and empty-container series:

```python
DEFAULT_QUERIES: tuple[MetricQuery, ...] = (
    MetricQuery(
        "cpu_cores",
        f'sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{{namespace="{_NAMESPACE}",'
        'container!="",container!="POD"}[1m]))',
    ),
    MetricQuery(
        "memory_working_set_bytes",
        f'sum by (namespace, pod) (container_memory_working_set_bytes{{namespace="{_NAMESPACE}",'
        'container!="",container!="POD"}})',
    ),
    MetricQuery(
        "container_restarts_total",
        f'sum by (namespace, pod) (kube_pod_container_status_restarts_total{{namespace="{_NAMESPACE}"}})',
    ),
)
```

`row_to_signal` maps the latest sample of each series (see standard 03 section 3.6) and
`PrometheusCollector.poll_once` publishes it, skipping any sample not newer than the last one
published for that `(metric, pod)` pair. Request errors and latency come from Loki and Jaeger
instead.

## 4.5 The collector discipline (and why)

- **One collector per backend.** Multiple collectors for the same backend are merged into one
  with an internal list of queries or services, because retries and back-off are easier to
  coordinate when one loop owns them.
- **Pull, not push** — for Prometheus, Loki and Jaeger. The Alertmanager webhook is the only push
  ingress (Alertmanager has no pull API worth using).
- **The mapping is pure.** If it touches the network its test is harder to write and the
  contract blurs.
- **The loop catches at the network boundary.** The process is meant to run forever.
- **Redact before the bus.** Free text (log messages, span status descriptions, alert
  annotations) goes through `common.redact` and is truncated *after* redaction, so a cut token
  cannot leak a fragment (D9). Store a truncated message, never the raw payload.
- **Quiet backends are normal.** Kubelet probes keep producing traces and logs; a collector test
  must never assert "a second poll publishes nothing" against a live backend, only "nothing is
  published twice".

## 4.6 Tests

```
tests/unit/ingestion/test_<backend>.py        # mapping + the poll loop
tests/unit/ingestion/test_runner.py           # the shared run_collector wrapper
tests/unit/api/test_alertmanager.py           # the push ingress (section 4.10)
tests/integration/test_<backend>_e2e.py       # live backend; skips when unreachable
```

- The unit test feeds fixture payloads to the mapping function and drives `poll_once` through
  `httpx.MockTransport` with fakeredis's `FakeAsyncRedis`. Use realistic fixtures: pod suffixes
  come from Kubernetes' alphabet (`jfpxt`, not `abcde`) — the real tests use
  `frontend-7d9f8c6b5-jfpxt` and `cartservice-7848b87fc5-g2rgx`.
- The integration test runs the collector against the live testbed into throwaway streams
  (`stream:test-<uuid4().hex>`) and `redis.delete`s them afterwards. It carries
  `pytestmark = pytest.mark.integration` and self-skips when Redis or the backend is unreachable,
  so a plain `pytest -q` is safe.
- `make smoke-ingestion` is the P3 gate across all four paths — Prometheus, Loki, Jaeger and the
  Alertmanager webhook (see `testbed/README.md` section 4). It needs the testbed up (`make up`)
  and **port 8080 free**, because the in-cluster Alertmanager receiver posts to the host on 8080;
  the target therefore stops the compose `api` container for the run and restarts it afterwards,
  pass or fail. `testbed/smoke_ingestion.py` starts the API and all three collectors, drives
  traffic through the frontend including one uniquely tagged failing request, sends one synthetic
  alert through the *real* Alertmanager, then judges five pieces of evidence on the real pinned
  streams: metric signals for at least 6 distinct services (`prometheus`), a `frontend` error with
  `grpc_code=NotFound` carrying the run id (`loki`), graph updates for the three expected edges
  (`jaeger-edges`), an error span with a 32-hex `trace_id` (`jaeger-error`), and the synthetic
  alert arriving as a `frontend` Alertmanager signal (`alertmanager`).

## 4.7 Smoke check

```bash
# 1. Run a collector (the venv must have the package installed: `make install`)
PROM_INTERVAL_S=10 python -m inframind.ingestion.prometheus     # Ctrl+C stops it cleanly

# 2. Confirm signals are landing (the host has no redis-cli; use the compose container)
docker exec inframind-redis redis-cli XLEN stream:signals
docker exec inframind-redis redis-cli XREVRANGE stream:signals + - COUNT 1
```

Every collector reads three env keys: its own `<BACKEND>_URL` and `<BACKEND>_INTERVAL_S` (default
`DEFAULT_INTERVAL_S = 30` in `runner.py`), plus the shared `REDIS_URL`. `REDIS_URL` is the one key
a collector never reads directly — `run_collector` resolves it through `common.lifecycle.redis_url`.

| Collector | Module | Default URL (testbed NodePort) | Env keys | `timeout_s` |
|---|---|---|---|---|
| Prometheus | `inframind.ingestion.prometheus` | `http://localhost:30090` | `PROMETHEUS_URL`, `PROM_INTERVAL_S` | 10.0 |
| Loki | `inframind.ingestion.loki` | `http://localhost:30100` | `LOKI_URL`, `LOKI_INTERVAL_S` | 15.0 |
| Jaeger | `inframind.ingestion.jaeger` | `http://localhost:30686` | `JAEGER_URL`, `JAEGER_INTERVAL_S` | 20.0 |

The interval key is **not** uniformly named: Prometheus uses the short `PROM_INTERVAL_S`, not
`PROMETHEUS_INTERVAL_S`. Copy the key from this table rather than deriving it from the module name.

## 4.8 Hard rules

- **Mapping first, bus second.** No raw backend objects cross the ingestion boundary.
- **Never publish twice, never lose one.** Cursor plus seen-set, marked after a successful
  publish.
- **Catch at the network boundary, not inside the mapping function.**
- **No DL deps.** A collector that needs `pandas` or `numpy` is wrong.
- **No secrets or PII on the bus.** Redact free text before it leaves the collector.
- **A collector imports only `common/` and its own package.** `runner.py` is the only place that
  reads `REDIS_URL`, configures logging or starts the metrics endpoint; a collector module that
  repeats any of it is wrong.

## 4.9 Cross-reference

- **Skill:** `.claude/skills/add-collector/SKILL.md`.
- **Locked decisions:** D9 (redaction), D20 (bus is conduit, store is truth), D21 (graph updates).
- **Contract:** `03-signal-schema.md` and `13-service-graph-contract.md`.
- **Testbed:** `09-testbed-ops.md` — the testbed the live tests and `make smoke-ingestion` run
  against; `testbed/README.md` section 4 lists the P3 checks.
- **Enforcement:** `tests/unit/test_module_dag.py` (a collector may not import `detection` or
  anything downstream), `tests/unit/test_repo_metadata.py` (the ingestion agent's table may only
  name collector modules that exist).

## 4.10 The Alertmanager webhook (the push ingress)

FastAPI may only be imported by `api/` (standard 01 section 1.3), so the route and its pure mapper
live together in `src/inframind/api/alertmanager.py`: `POST /webhooks/alertmanager` calls
`alerts_to_signals(payload, request_id=…, ingested_at=…)` and publishes with `bus.publish`.
Mapping rules and the reason `service` is resolved from `pod` before the `service` label are in
standard 03 section 3.7.

The route is ordered **authenticate → bound → map → publish**, and each step has its own status
code:

1. `_authorised` compares the `Authorization: Bearer <secret>` token against
   `request.app.state.webhook_secret` (set from `INFRAMIND_ALERT_WEBHOOK_SECRET`) with
   `hmac.compare_digest`. A failure is **401**.
2. `_read_body` refuses a body over `MAX_BODY_BYTES` (1 MiB) with **413** — on a declared
   `content-length` it refuses before reading, and it counts the streamed chunks otherwise, so an
   oversized body is never buffered in full.
3. `alerts_to_signals` raises `ValueError` for a body that is not a JSON object, a payload with no
   `alerts` list, a group of more than `MAX_ALERTS` (1000), or an alert that fails `Signal`
   validation. Any of those is **422**.
4. A `BusError` during publish is **503**, so Alertmanager retries.

The response is `{"accepted": n, "dropped": m}`: `publish` returns `None` for a signal whose
service resolved to `unknown` (the always-firing `Watchdog`), and the route counts those as
dropped rather than failing the request. The mapper stamps `request_id` from the `x-request-id`
header (or a fresh `uuid4().hex`) and `ingested_at` from `common.time.utcnow()`.

`create_app` (`src/inframind/api/app.py`) raises `ValueError` when the webhook secret is empty, so
the process fails at startup rather than serving an unauthenticated ingress. The compose `api`
container and `python -m inframind.api.app` both go through `main()`, which serves on
`INFRAMIND_API_HOST:INFRAMIND_API_PORT` (default `0.0.0.0:8080`) and includes the alertmanager,
incidents and change-events routers. The in-cluster receiver that posts to
`http://KIND_HOST_GATEWAY:8080/webhooks/alertmanager` is configured in
`testbed/helm-values/kube-prometheus-stack.yaml`.
