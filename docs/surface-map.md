# Surface map — InfraMind

> **Derived, and hand-kept.** What InfraMind holds — the signal contracts in, the incident
> payload out, the environment keys, the upstream services, the storage schema. It **cites
> [`decision-tree.md`](decision-tree.md) and decides nothing.** Where this file disagrees with
> shipped code, **the code is right** — fix the transcription.
>
> This is the Python/Kubernetes surface, not a web app. There are no routes and no cookies;
> there are **signals**, **incidents**, **candidates**, and **alerts**.

---

## Stage contracts at a glance

The pipeline has five stages. The contract between each pair is fixed; a stage implementation
can be swapped without changing the contract on either side.

| From | To | Stream / API | Shape |
|---|---|---|---|
| External (Prometheus, Loki, Jaeger, Alertmanager) | Ingestion | HTTP pull (PromQL / query_range / OTLP) + Alertmanager webhook | `Signal` (Pydantic, see D-`common`) |
| Ingestion | Detection + Correlation | Redis Streams (`stream:signals`) | `Signal` |
| Detection + Correlation | RCA | Redis Streams (`stream:incidents`) | `Incident` |
| RCA | LLM + Alerting | in-process (function call) | `Incident`, `Candidate[]` with `Evidence` |
| LLM + Alerting | Storage | Postgres `INSERT` (incidents, evidence, alerts, audit) | `IncidentRow`, `AlertRow` |
| Storage | API | FastAPI (`/incidents`, `/incidents/{id}`, `/healthz`, `/metrics`) | `Incident` JSON |
| External | API | `GET` | `Incident` JSON |

> **Bus names are pinned.** Renaming a Redis stream key is a D-change and breaks every running
> deployment. See `src/inframind/common/stream_keys.py` for the single source.

---

## Signals in

Every collector emits a `Signal`. The schema is in `src/inframind/common/signal.py` (D-`common`).
A short version, so this file stays the surface map:

```python
class Signal(BaseModel):  # frozen, extra="forbid"
    id: str                  # ULID, set when the signal is created
    ts: datetime             # when it was OBSERVED (tz-aware UTC), never when we ingested it
    source: Source           # prometheus | loki | jaeger | otel | alertmanager
    type: SignalType         # metric | log | trace | alert
    service: str             # canonical lower-kebab; "unknown" is dropped by the bus
    severity: Severity       # info | warning | critical (coarse; the detector refines it)
    trace_id: str | None     # W3C, 32 lowercase hex
    attrs: dict[str, Any]    # JSON-serialisable detail; "ingested_at" lives here
```

**Three things are pinned:**

1. **`ts` is observation time, not ingestion time.** Detectors use `ts`. The collector records
   `attrs["ingested_at"]` so we can see lag.
2. **There is no raw payload.** Collectors keep a truncated, redacted `message` or description,
   never the backend's raw object (`common/redact.py`, D9).
3. **Decimals stay strings in the wire format.** Floats are fine for metrics; monetary or
   capacity-shaped values are strings until they cross the storage boundary.

Call edges travel on a separate stream: `GraphUpdate{caller, callee, latency_ms, observed_at}`
(`common/graph_update.py`) on `stream:graph-updates`, consumed only by the RCA worker (D21).

### Source-specific notes

- **Prometheus** — pulled by `query_range`: per-pod CPU, working-set memory and container
  restarts from cAdvisor and kube-state-metrics (Boutique exposes no per-service request
  metrics). `service` is derived from the pod name.
- **Loki** — pulled by LogQL `query_range`. Only warning/error lines become signals; `message`
  is redacted and truncated to 500 characters, and gRPC `code = X` is kept as `grpc_code`.
- **Jaeger** — pulled by the Jaeger HTTP API (`/api/traces`). Per poll: a `GraphUpdate` per
  cross-service parent->child span pair (latency is the caller's client-span duration, so network delay between services stays visible), a `TRACE` signal per error span, and one
  `span_latency` signal per service (p95 of server spans).
- **Alertmanager** — pushed by webhook to `POST /webhooks/alertmanager`
  (`src/inframind/api/alertmanager.py`). It is the only ingress that is **not** a pull.

## Anomalies and the incident stream

Detection turns signals into `Anomaly` objects (`src/inframind/common/anomaly.py`) and the
correlation worker publishes `Incident` snapshots to `stream:incidents`
(`src/inframind/common/incident.py`). Both live in `common/` because RCA imports only `common`.

```python
class Anomaly(BaseModel):  # frozen, extra="forbid"
    id: str                  # ULID
    ts: datetime             # observation time of the source signal (tz-aware UTC)
    detector: str            # a plain str, fed by six detectors: "zscore" | "ewma" |
                             # "error_spike" | "latency_regression" | "pod_replaced" | "call_error"
    service: str             # canonical lower-kebab
    signal_id: str           # the signal that fired
    score: float             # raw detector score; allow_inf_nan=False
    severity: Severity       # info | warning | critical
    attrs: dict[str, Any]    # detector context; always has "frozen"

class Incident(BaseModel):   # the snapshot on stream:incidents, before RCA
    id: str; revision: int   # a republish of the same id bumps revision (it counts publishes)
    state: Literal["open", "acknowledged", "resolved", "expired"]
    opened_at: datetime; updated_at: datetime; closed_at: datetime | None
    title: str; services: list[str]; signals: list[str]   # signal ids, newest 200
    anomalies: list[Anomaly]                              # newest 10 per detector, at most 50
    severity: Severity
    fingerprint: str          # REQUIRED: 8-64 lower-case hex; groups the same incident across
                              # republishes and indexes the `incidents` table
```

**`fingerprint` and `revision` are both required on the stream**, not optional. `revision` is
`Field(ge=1)` — it counts publishes, so a republish of the same `id` is a new revision of the same
incident, which is what the bus consumer's `id@revision` dedup identity keys on. `fingerprint`
must match `^[0-9a-f]{8,64}$`; a mismatch raises rather than being silently dropped. Two
cross-field rules are enforced by a model validator: `closed_at` is **required** when `state` is
`resolved` or `expired`, and **must be empty** otherwise. `services` is normalised and sorted, and
must hold at least one known service — an all-`unknown` list raises.

"Updating" is not a state. The `Incident` below is the stored/API shape: RCA adds `candidates`,
`primary`, `summary` and `alerts` downstream; they are not on the stream.

## Incidents out

An incident is what the world sees. A `Candidate` is one possible root cause with its evidence.
An `Alert` is the final message we send.

**There is no single "incidents out" model.** The API does not return one object with
`candidates` / `primary` / `summary` / `alerts` inline — it returns
`storage.incidents.IncidentDetail`, a frozen dataclass assembled by `get_incident`:

```python
@dataclass(frozen=True)
class IncidentDetail:
    incident: Incident                       # the same stream model, unchanged
    primary: Candidate | None                # the chosen root cause
    candidates: list[Candidate]             # ranked, with rank
    evidence_by_candidate: dict[str, list[Evidence]]
    summary_text: str | None = None          # LLM summary, post-validation
    alerts: list[AlertRecord] = field(default_factory=list)   # newest first
```

So `Incident` never grows RCA fields; the composition happens one layer up, in storage. The
`Candidate` and `Evidence` below are `rca/evidence.py` — the real models, not a narrower
transcription.

```python
class Candidate(BaseModel):  # frozen, extra="forbid" — rca/evidence.py
    id: str                      # ULID; the handle the LLM must cite (D1)
    service: str                 # require_known_service: "unknown" raises
    score: float                 # the ranking score (deterministic, see D15)
    depth: int                   # >= 0; graph distance from the symptom
    change_correlation: float    # in [0, 1]; the D22 change term
    confidence: float            # in [0, 1]
    evidence: list["Evidence"]   # the bundle used to score it

class Evidence(BaseModel):  # frozen, extra="forbid"
    id: str                      # ULID; the citation handle
    kind: Literal["metric", "log_ref", "trace", "change", "baseline"]
    summary: str                 # one line, written by the collector
    ref: str                     # pointer back to the source signal id
    weight: float                # >= 0.0; how much this evidence moved the score

@dataclass(frozen=True)
class AlertRecord:  # storage/incidents.py — one row of the `alerts` table
    id: str
    channel: str                 # see the four ChannelName values below
    severity: str
    sink_status: str             # "delivered" | "queued" | "failed"
    sent_at: object              # asyncpg datetime; the API serialises it
    payload: dict[str, Any]      # the rendered, redacted, deduped payload
```

`candidates` in Postgres carries the same full P5 shape plus a `rank` column
(`UNIQUE (incident_id, rank)`, which is what makes the ranking total and the
delete-then-reinsert resync idempotent).

**`channel` has four values, not two.** `alerting/sinks/types.py` declares
`ChannelName = Literal["console", "webhook", "slack", "email"]`, and the `alerts` table's CHECK
constraint allows all four. Only **`console` and `webhook` have sinks today**
(`alerting/sinks/console.py`, `alerting/sinks/webhook.py`); `slack` and `email` are reserved
names with no implementation, so a row can name a channel that nothing can deliver to. The router
only ever dispatches `console` (when `console_enabled`) and `webhook` (when `webhook_url` is set).

**The wire shape of an alert is the alert's problem, not the schema's.** The renderer is in
`inframind/alerting/payload.py`. Routing by severity is in `inframind.alerting.router`.

---

## Environment keys

No central settings object: each layer reads its own keys. Tunables are frozen dataclasses
built by `load_prefixed` in `src/inframind/common/config.py` from `INFRAMIND_<LAYER>_<FIELD>`
overrides (`INFRAMIND_DETECTION_<DETECTOR>_*`, `INFRAMIND_CORRELATION_*`, `INFRAMIND_RCA_*`,
`INFRAMIND_LLM_*`, `INFRAMIND_ALERTING_*`, `INFRAMIND_STORAGE_*`, `INFRAMIND_EVAL_*`; defaults
in each layer's `config.py`). An override that cannot be cast raises `ValueError`. Every key
has a default; none is checked at boot. The unprefixed keys:

| Key | Required | Default | Purpose |
|---|---|---|---|
| `REDIS_URL` | no | `redis://localhost:6379/0` | Streams + dedup keys |
| `POSTGRES_URL` | no | `postgresql://inframind:inframind@localhost:5432/inframind` | Incident store. Compose builds its own DSN from `POSTGRES_PASSWORD` |
| `POSTGRES_PASSWORD` | for compose | — | Owner password, generated into `.env` by `make credentials` |
| `INFRAMIND_GRAFANA_DB_PASSWORD` | for `make obs` | — | Password of the SELECT-only role `inframind_grafana`, generated the same way |
| `LLM_PROVIDER` | no | `OPENAI` | `OPENAI` or `OLLAMA` (overrides `INFRAMIND_LLM_PROVIDER`) |
| `LLM_API_KEY` | for the hosted LLM | — | `OPENAI_API_KEY` is accepted when empty. Redacted before any log line |
| `LLM_BASE_URL` | no | `https://api.openai.com/v1` | OpenAI-compatible endpoint (Groq on the testbed) |
| `LLM_MODEL` | no | `gpt-4o-mini` | Model name |
| `LLM_TIMEOUT_S` | no | `15.0` | seconds per LLM request |
| `INFRAMIND_LLM_OLLAMA_BASE_URL` | when provider is `OLLAMA` | `http://localhost:11434` | Local fallback |
| `INFRAMIND_LLM_OLLAMA_FALLBACK` | no | `true` (compose and Helm set `false`) | `false` never tries a local model; no key means the template summary |
| `INFRAMIND_ALERT_WEBHOOK_SECRET` | for the webhook | empty | Bearer token `POST /webhooks/alertmanager` checks |
| `INFRAMIND_API_USERS` | for `/incidents`, `/change-events` | empty (routes closed) | API logins, `<github_username>:<token>[,...]`, generated by `make credentials` |
| `INFRAMIND_KIND_GATEWAY` | no | `127.0.0.1` | Second address compose publishes the API on, written by `make up` |
| `INFRAMIND_API_HOST` / `INFRAMIND_API_PORT` | no | `0.0.0.0` / `8080` | API bind address |
| `METRICS_PORT` | no | `9100` | worker `/metrics` port |
| `INFRAMIND_LOG_LEVEL` | no | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `PROMETHEUS_URL` / `LOKI_URL` / `JAEGER_URL` | no | `http://localhost:30090` / `:30100` / `:30686` | collector backends |
| `PROM_INTERVAL_S` / `LOKI_INTERVAL_S` / `JAEGER_INTERVAL_S` | no | `30` | collector poll interval, seconds |
| `BASELINE_FREEZE_WINDOW` | no | `300` | seconds — D4 freeze lease; renewed on every anomaly, so it only expires if the tracker stops renewing |
| `INFRAMIND_CORRELATION_COOLDOWN_S` | no | `120` | seconds of signal-time quiet before an incident resolves |
| `INFRAMIND_DETECTION_<DETECTOR>_<PARAM>` | no | see standard 05 §5.5 | per-detector tunables, e.g. `INFRAMIND_DETECTION_ZSCORE_THRESHOLD` |
| `DETECTION_CONCURRENCY` | no | — | **not implemented**: one worker (YAGNI) |
| `RCA_GRAPH_PATH` | no | `data/service-graph.json` | Built by the testbed engineer. **Unprefixed** — `rca/worker.py` and `main.py` both read this exact name, so the chart's `INFRAMIND_RCA_GRAPH_PATH` is inert (standard 11 §11.3) |
| `CHANGE_CORRELATION_PRE_WINDOW_S` | no | `1800` | seconds before `opened_at` a K8s change still counts (`w4`, standard 14) |
| `INFRAMIND_RCA_CHANGE_CORRELATION_PRE_WINDOW_S` | no | — | **deliberately ignored.** `load_rca_params` filters this key out of the prefixed set before `load_prefixed` runs, so the prefixed spelling of the field above has no effect. Set the unprefixed one |
| `INFRAMIND_WATCH_NAMESPACES` | no | empty (no watch) | comma-separated namespaces the change watcher follows (D22) |
| `K8S_WATCH_TIMEOUT_S` | no | `300` | change-watch reconnect timeout, seconds |
| `KUBECONFIG` | no | in-cluster config | kubeconfig for the change watcher and `eval-live` |
| `KUBERNETES_SERVICE_HOST` / `KUBERNETES_SERVICE_PORT` | no | injected by the cluster / `443` | read by `rca/change_watcher.py` to decide whether it is running in-cluster; the port defaults to `443`. On a host these are unset and the watcher uses `KUBECONFIG` instead |
| `INFRAMIND_EVAL_SCENARIO_ID` | no | unset | stamped on new incidents during evaluation |
| `INFRAMIND_EVAL_SEED` | no | unset (each scenario's seed) | Reproducibility override for evaluation (D6) |

**One key in `.env.example` that no code reads: `ALERTMANAGER_URL`** (line 67,
`http://localhost:30093`). InfraMind never pulls from Alertmanager — the webhook is push-only and
its configuration is `INFRAMIND_ALERT_WEBHOOK_SECRET` plus the in-cluster receiver's URL. The key
is a convenience pointer to the testbed's Alertmanager NodePort (30093) for a human with a
browser, not a runtime input.

`.env.example` carries the same list with empty values. The real `.env` is gitignored.

---

## The upstream contract

There is no web frontend. The "upstreams" are the observability backends and the test app.

| Upstream | What we read | Auth |
|---|---|---|
| Prometheus (`kube-prometheus-stack`) | PromQL `query_range` over the cluster's metrics | in-cluster service token, mountable to local via `kubectl port-forward` |
| Loki | LogQL `query_range` over the cluster's logs | same |
| Jaeger | HTTP `/api/traces` over erroring traces | same |
| Alertmanager | webhook POST from the in-cluster Alertmanager | shared header secret, see `INFRAMIND_ALERT_WEBHOOK_SECRET` |
| Online Boutique / OTel Demo | none — we observe, we do not call | — |
| Chaos Mesh | we **apply** CRs in `evaluation/`, not in production | kubeconfig scoped to `kind-*` contexts only |

The contract that matters for the testbed is: **everything InfraMind needs is reachable from
inside the cluster through a service DNS name, or from the host through `kubectl
port-forward`.** No outbound internet access is required to run the system.

---

## Storage schema (Postgres)

The schema is owned by the alerting-storage engineer. There are no migrations: the
idempotent `INIT_SQL` in `src/inframind/storage/schema.py` creates them. Tables:

| Table | Purpose | Notes |
|---|---|---|
| `incidents` | one row per incident | `id` ULID, `state` enum, `opened_at`, `closed_at` |
| `candidates` | one row per candidate | FK to `incidents.id`, indexed on `(incident_id, score DESC)` |
| `evidence` | one row per evidence item | FK to `candidates.id`, payload is JSONB |
| `alerts` | one row per alert sent | FK to `incidents.id`, redacted payload stored |
| `audit_log` | append-only | every state change, every external call. No `UPDATE`, no `DELETE` |
| `change_events` | one row per K8s change (D22) | append-only, metadata only, indexed on `(service, occurred_at DESC)` |

`audit_log` is the one table that is write-only. The only API on it is `INSERT` and `SELECT`.

---

## API surface

FastAPI app at `src/inframind/api/app.py`. Routes are the only public HTTP surface.

| Route | Method | Purpose |
|---|---|---|
| `/healthz` | GET | liveness — `{"status": "ok"}` |
| `/readyz` | GET | readiness — checks Redis and Postgres, returns 503 on either failing |
| `/metrics` | GET | Prometheus exposition for the InfraMind process itself |
| `/webhooks/alertmanager` | POST | the only ingress webhook. Validates `INFRAMIND_ALERT_WEBHOOK_SECRET` |
| `/incidents` | GET | list, paginated, supports `?state`, `?service`, `?since`, `?limit`, `?cursor` |
| `/incidents/{id}` | GET | one incident with candidates, evidence, and alerts |
| `/incidents/{id}/ack` | POST | mark acknowledged |
| `/incidents/{id}/resolve` | POST | mark resolved (used by humans, not by the loop) |
| `/change-events` | GET | K8s change events, requires tz-aware `?start` and `?end`, optional `?service` |

`/incidents*` and `/change-events` need HTTP Basic credentials (`INFRAMIND_API_USERS`).
No PATCH, no DELETE. State transitions are explicit.

---

## What is intentionally not in this surface

- No DL model endpoints. D3.
- No webhooks for the LLM, no inbound HTTP from third parties, no auto-remediation endpoints. D8.
- No direct database access from outside the cluster. The API is the only door.
- No long-running HTTP connections; the Alertmanager webhook is the only push ingress (ack/resolve are the other POSTs).
