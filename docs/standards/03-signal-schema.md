# 3. Signal schema — the canonical observation
> standards · Python conventions · InfraMind. Pairs with the `signal-schema` skill in `.claude/skills/signal-schema/SKILL.md`. This file is the rationale.

## 3.1 What a `Signal` is

Every collector — Prometheus, Loki, Jaeger / OTel, Alertmanager — maps its backend payload to a
`Signal` and publishes it to the Redis stream. The bus is typed. No raw backend object crosses
a module boundary.

```python
from inframind.common.signal import Signal
```

## 3.2 The shape

The real code is `src/inframind/common/signal.py`. The enums are `StrEnum` (3.11+), the id is a
ULID, and the model is `frozen` with `extra="forbid"`:

```python
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_ulid
from .validation import as_aware_utc, json_safe_attrs, reject_epoch


class Source(StrEnum):
    PROMETHEUS = "prometheus"
    LOKI = "loki"
    JAEGER = "jaeger"
    OTEL = "otel"
    ALERTMANAGER = "alertmanager"


class SignalType(StrEnum):
    METRIC = "metric"
    LOG = "log"
    TRACE = "trace"
    ALERT = "alert"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Signal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=new_ulid)
    ts: datetime  # UTC, observation time
    source: Source
    type: SignalType
    service: str  # canonical, lower-kebab-case
    severity: Severity = Severity.INFO
    trace_id: str | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_routable(self) -> bool:
        """False when the service could not be resolved; the bus drops such signals."""
        return self.service != UNKNOWN_SERVICE
```

Three details an earlier draft of this file got wrong: the enums were `str, Enum` (they are
`StrEnum`), `id` was `str(uuid4())` (it is `new_ulid()`, 26 Crockford base32 characters, so ids
sort lexicographically by creation time — the table in 3.3 has always said ULID), and the model
carried no `model_config`. `extra="forbid"` is why a collector cannot smuggle an undeclared
field onto the wire, and `frozen=True` is why no downstream stage can re-set `id` or `ts`.

## 3.3 Field semantics — and the WHY

| Field | Type | WHY this shape |
|---|---|---|
| `id` | ULID (26 chars), set by the collector | Globally unique and time-sortable; the bus consumer uses it for dedup. `common/ids.py:new_ulid` — 48 bits of millisecond timestamp plus 80 bits of `secrets.randbits`. |
| `ts` | `datetime` UTC, observation time | The detector compares on observation time. Ingestion time is not a field on `Signal` — see `attrs["ingested_at"]` if you need it. An epoch number (`int` or `float`, `bool` included) is rejected by `reject_epoch`. |
| `source` | `Source` enum | One of five collectors. Adding a sixth needs a D-number. |
| `type` | `SignalType` enum | What kind of signal — drives the consumer that picks it up. |
| `service` | canonical `str` | Lower-kebab-case. `normalise_service` applies `re.sub(r"[^a-z0-9-]", "-", name.strip().lower()).strip("-")`. Two collectors writing the same microservice MUST agree on the spelling. |
| `severity` | `Severity` enum | Coarse classification. The detector refines this into an `Anomaly`. |
| `trace_id` | optional W3C format | `^[0-9a-f]{32}$` when present. Lets the correlation stage join across sources. |
| `attrs` | JSON-serializable dict | Everything else. Non-JSON values are dropped with a debug log. Never carries PII or secrets (D9). |

## 3.4 Constraints (hard rules)

- **`service` MUST NOT be empty.** The validator normalises to lower-kebab-case; empty becomes
  `unknown`, `is_routable` goes `False`, and `bus.publish` drops the signal with a
  `signal_dropped_unknown_service` warning. `require_known_service` is the stricter variant the
  `Anomaly` model uses — it raises instead, so an anomaly can never name `unknown`.
- **`attrs` MUST be JSON-serializable.** `json_safe_attrs` keeps only values
  `json.dumps(allow_nan=False)` accepts, so a `bytes` value, a `datetime` not converted to ISO, a
  custom object — and a `NaN` / `inf` float — are dropped and logged at debug
  (`attr_dropped_not_json`), never sent to the LLM. Keys are stringified.
- **No secrets in `attrs`.** D9. The collector runs a redactor over known shapes (JWT, bearer,
  email, IP, env var) before the value reaches the bus.
- **`trace_id` format** — when present, must match `^[0-9a-f]{32}$`. A mismatch raises a
  `ValidationError`; it does **not** silently drop the field, so a collector with a malformed
  trace id fails loudly at the model boundary.
- **`ts` timezone** — `as_aware_utc` rejects a naive `datetime` and converts anything aware to
  UTC. Always pass `inframind.common.time.utcnow()`; never `datetime.utcnow()`.

## 3.5 Where it lives in code

```
src/inframind/common/
├── signal.py        # the model, the enums, normalise_service, service_from_pod
├── ids.py           # new_ulid()
├── time.py          # the utcnow() helper
├── validation.py    # reject_epoch, as_aware_utc, json_safe_attrs
└── stream_keys.py   # the pinned bus keys (see 1.4)
```

`signal.py` also owns `UNKNOWN_SERVICE = "unknown"`, `normalise_service`,
`require_known_service` and `service_from_pod`. The last one is why two collectors agree on a
service name: it strips a ReplicaSet suffix (`-<hash>-<suffix>`) or a StatefulSet ordinal
(`-<n>`) using the Kubernetes name alphabet (`bcdfghjklmnpqrstvwxz2456789` — no vowels, no
0/1/3), which is what keeps `...-control-plane` from being mistaken for a ReplicaSet pod.
DaemonSet pods (`kindnet-ab12c`) and static pods (`etcd-<node>`) cannot be told apart from a
service name by shape, so they are returned whole.

## 3.6 Worked example: Prometheus payload -> `Signal`

Online Boutique's services are gRPC and expose no per-service request metrics (no
`http_requests_total{service=…}`), so the Prometheus collector reads per-pod resource and restart
series from cAdvisor and kube-state-metrics. A `query_range` returns rows like:

```json
{
  "metric": {"namespace": "default", "pod": "frontend-5c744dd6bb-jfpxt"},
  "values": [[1704067200, "0.012"], [1704067215, "0.014"]]
}
```

The collector maps the latest sample (`src/inframind/ingestion/prometheus.py`, `row_to_signal`):

```python
def row_to_signal(name: str, row: dict[str, Any], *, ingested_at: datetime) -> Signal | None:
    labels: dict[str, str] = row.get("metric", {})
    pod = labels.get("pod")
    values = row.get("values") or []
    if not pod or not values:
        return None
    ts_unix, value_str = values[-1]
    try:
        value = float(value_str)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return Signal(
        ts=datetime.fromtimestamp(float(ts_unix), tz=UTC),
        source=Source.PROMETHEUS,
        type=SignalType.METRIC,
        service=service_from_pod(pod),
        severity=Severity.INFO,
        attrs={
            "metric": name,  # e.g. "cpu_cores"
            "value": value,
            "labels": {k: v for k, v in labels.items() if k != "__name__"},
            "ingested_at": ingested_at.isoformat(),
        },
    )
```

Three points:

1. `service` comes from the pod name via `service_from_pod` (in `common/signal.py`), which strips
   ReplicaSet and StatefulSet suffixes: `frontend-5c744dd6bb-jfpxt` becomes `frontend`. DaemonSet
   and control-plane static pods (`kindnet-ab12c`, `etcd-<node>`) are kept whole.
2. `attrs["value"]` is a `float`. Monetary values stay strings until they cross the storage
   boundary (`storage/`), where the column type is `NUMERIC(20,4)`.
3. The mapping returns `None` — no signal, not a degraded one — for a series with no `pod` label,
   no samples, an unparseable value, or a non-finite latest value (`NaN`, `Inf`). The last guard
   matters twice over: `json_safe_attrs` would drop a `NaN` from `attrs` anyway, and a detector
   scoring `NaN` would poison its own window.

## 3.7 Worked example: Alertmanager webhook -> `Signal`

The webhook is `POST /webhooks/alertmanager` in `src/inframind/api/alertmanager.py` (only `api/`
imports FastAPI). It requires `Authorization: Bearer <INFRAMIND_ALERT_WEBHOOK_SECRET>`. One
notification carries a *group* of alerts, and **every** alert becomes its own `Signal` via the pure
`alerts_to_signals(payload, request_id=…, ingested_at=…)`:

- `ts` is the alert's `startsAt`; for a `resolved` alert it is `endsAt`.
- `severity` is the `severity` label (`critical` or `warning`); a resolved alert is `info`.
- `service` is resolved in this order: `deployment` label, then `pod` label (through
  `service_from_pod`), then `service` label, then `job`.
- `attrs` carry `alertname`, `status`, `fingerprint`, `labels`, `annotations` (redacted),
  `starts_at`, `ends_at`, `group_key` and `request_id`.

**Why `service` is not first.** The Prometheus Operator stamps `service` with the Service of the
*scrape target*, so every pod-level alert derived from kube-state-metrics carries
`service="kube-prometheus-stack-kube-state-metrics"`. Trusting that label would blame the
exporter instead of the workload; the `pod` and `deployment` labels name the affected workload.

An alert that resolves to `unknown` (the always-firing `Watchdog`) is dropped by the bus and
counted in the response `{"accepted": n, "dropped": m}`. Alertmanager retries on a non-2xx, so a
bus failure returns 503; a retried group repeats the same `fingerprint`, `starts_at` and `status`,
which is the key downstream stages deduplicate on. The webhook is the only **push** ingress.
Every other collector is a pull.

## 3.8 Hard rules

- **`Signal.id` is set once, by the collector.** Downstream stages never re-set it — and cannot,
  because the model is `frozen`.
- **The collector never sends a raw backend object downstream.** It maps to `Signal` first.
  Anyone who touches raw Prometheus / Loki / Jaeger JSON in `detection/` or `correlation/` is
  breaking the contract.
- **`ts` is observation time.** If a collector cannot resolve it, it omits the signal and logs a
  warning. Publishing a signal with `ts=ingest_time` will silently bias every detector.

## 3.9 Cross-reference

- **Skill:** `.claude/skills/signal-schema/SKILL.md`.
- **Locked decisions:** `docs/decision-tree.md` — D9 (no secrets/PII in `attrs`); D20 (storage
  is the source of truth, the bus is the conduit).
- **Upstream contract:** `docs/surface-map.md` — "Signals in" section.
- **Adding a collector:** section 04 in this set.
- **Validation helpers:** `src/inframind/common/validation.py` — shared by `Signal`, `Anomaly`,
  `Incident`, `GraphUpdate` and the RCA models, so every timestamp and attrs dict is checked the
  same way.
- **Bus:** `src/inframind/common/bus.py` — `publish` drops an unroutable signal and counts it.
