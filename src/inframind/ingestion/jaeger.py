"""Jaeger collector: turns traces into the service graph samples and trace signals.

Per poll it emits, from traces not seen before:

* a `GraphUpdate` on `stream:graph-updates` for every cross-service parent -> child span pair
  (D21; the RCA worker owns the graph, this collector only reports samples);
* a `TRACE` Signal per error span, which names the failing operation and callee;
* one `TRACE` Signal per service with the p95 server-span latency and error count, because the
  latency-regression detector needs durations of *successful* spans too.

Traces are read only after a short settle delay, since spans of one trace arrive over time.
The exporter's own `TraceService/Export` spans are ignored: they describe the telemetry
pipeline, not the application.

Span contents are untrusted: whoever can reach the OTLP receiver picks names, times and sizes.
So a poll handles one service's traces at a time, every answer has a byte budget, the number of
services, spans per trace and characters per field are capped, a span whose start time lies
outside the polled period is dropped, and one malformed span never costs the others.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import ValidationError
from redis.asyncio import Redis

from inframind.common import stream_keys
from inframind.common.bus import publish, publish_graph_update
from inframind.common.collector_state import CollectorState, MemoryState, State
from inframind.common.exceptions import BusError
from inframind.common.graph_update import GraphUpdate
from inframind.common.http import FETCH_ERRORS, ResponseTooLarge, get_json
from inframind.common.lifecycle import poll_until_stopped
from inframind.common.logging import get_logger
from inframind.common.redact import redact
from inframind.common.signal import MAX_SERVICE_CHARS, Severity, Signal, SignalType, Source
from inframind.common.time import utcnow
from inframind.ingestion.runner import run_collector

log = get_logger(__name__)

_US = 1_000_000
_SELF_INSTRUMENTATION_PREFIX = "opentelemetry.proto."
_INTERNAL_SERVICES = frozenset({"jaeger-all-in-one", "jaeger-query", "jaeger-collector"})
_HEX_ID = re.compile(r"^[0-9a-f]{1,32}$")
MAX_DESCRIPTION_CHARS = 500
MAX_OPERATION_CHARS = 200
#: Free text is redacted before it is cut to its final length, but never megabytes of it.
MAX_REDACTED_CHARS = 50_000
#: Services queried per poll. Ones already known go first, so invented names cannot displace them.
MAX_SERVICES = 200
MAX_SPANS_PER_TRACE = 5000
#: How far outside the queried window a span may start and still count (long traces, clock skew).
MAX_SPAN_AGE_S = 600
MAX_SPAN_SKEW_S = 60
_SKEW_US = MAX_SPAN_SKEW_S * _US
#: Query budget for one service in one poll; a truncated window is split until it fits.
MAX_QUERIES_PER_SERVICE = 64
_MIN_SPLIT_US = _US // 10

_SPAN_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError)


@dataclass(frozen=True)
class TraceOutputs:
    """What one trace yields. `server_spans` are (service, duration_ms, is_error)."""

    updates: list[GraphUpdate] = field(default_factory=list)
    errors: list[Signal] = field(default_factory=list)
    server_spans: list[tuple[str, float, bool]] = field(default_factory=list)


def _us_to_datetime(us: int) -> datetime:
    return datetime.fromtimestamp(us // _US, tz=UTC) + timedelta(microseconds=us % _US)


def _trace_id(raw: Any) -> str | None:
    """Return a W3C 32-hex trace id (Jaeger may drop leading zeros), or None."""
    text = str(raw).lower()
    return text.zfill(32) if _HEX_ID.match(text) else None


def _tags(span: dict[str, Any]) -> dict[str, Any]:
    return {t["key"]: t.get("value") for t in span.get("tags", []) if "key" in t}


def _is_error(tags: dict[str, Any]) -> bool:
    return tags.get("error") in (True, "true") or tags.get("otel.status_code") == "ERROR"


def _index_spans(
    trace: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, dict[str, Any]]]:
    """The trace's spans minus self-instrumentation, each span's service, and spans by id.

    Spans whose process has no `serviceName` are kept in the list but get no service.
    """
    processes: dict[str, Any] = trace.get("processes", {})
    spans = [
        s
        for s in trace.get("spans", [])[:MAX_SPANS_PER_TRACE]
        if isinstance(s, dict)
        and not str(s.get("operationName", "")).startswith(_SELF_INSTRUMENTATION_PREFIX)
    ]
    service_of: dict[str, str] = {}
    span_by_id: dict[str, dict[str, Any]] = {}
    for s in spans:
        name = processes.get(str(s.get("processID")), {}).get("serviceName")
        if isinstance(name, str) and 0 < len(name) <= MAX_SERVICE_CHARS and "spanID" in s:
            service_of[s["spanID"]] = name
            span_by_id[s["spanID"]] = s
    return spans, service_of, span_by_id


def _parent_span(
    span: dict[str, Any], span_by_id: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The first `CHILD_OF` parent of `span` that belongs to a known service, if any."""
    return next(
        (
            span_by_id[r["spanID"]]
            for r in span.get("references", [])
            if r.get("refType") == "CHILD_OF" and r.get("spanID") in span_by_id
        ),
        None,
    )


def _edge_update(
    parent_span: dict[str, Any], caller: str, callee: str, duration_ms: float, start_us: int
) -> GraphUpdate | None:
    """The `caller -> callee` call this span shows, or None if it is not a valid edge.

    The edge latency is what the caller observed: its client span covers network time as well
    as the callee's processing, so a delay between services stays visible.
    """
    observed_ms = (
        parent_span["duration"] / 1000
        if _tags(parent_span).get("span.kind") == "client"
        else duration_ms
    )
    try:
        return GraphUpdate(
            caller=caller,
            callee=callee,
            latency_ms=observed_ms,
            observed_at=_us_to_datetime(start_us),
        )
    except ValidationError:
        return None


def _error_signal(
    span: dict[str, Any],
    *,
    service: str,
    tags: dict[str, Any],
    kind: str,
    caller: str | None,
    duration_ms: float,
    start_us: int,
    trace_id: str | None,
    ingested_at: datetime,
) -> Signal:
    """The critical trace signal for one failing span (free text redacted, then truncated)."""
    attrs: dict[str, Any] = {
        "operation": redact(str(span.get("operationName", ""))[:MAX_DESCRIPTION_CHARS])[
            :MAX_OPERATION_CHARS
        ],
        "span_id": span["spanID"],
        "duration_ms": duration_ms,
        "kind": kind,
        "caller": caller,
        "ingested_at": ingested_at.isoformat(),
    }
    description = tags.get("otel.status_description")
    if description:
        attrs["status_description"] = redact(str(description)[:MAX_REDACTED_CHARS])[
            :MAX_DESCRIPTION_CHARS
        ]
    return Signal(
        ts=_us_to_datetime(start_us),
        source=Source.JAEGER,
        type=SignalType.TRACE,
        service=service,
        severity=Severity.CRITICAL,
        trace_id=trace_id,
        attrs=attrs,
    )


def trace_to_outputs(
    trace: dict[str, Any],
    *,
    ingested_at: datetime,
    accept_us: tuple[int, int] | None = None,
) -> TraceOutputs:
    """Map one Jaeger trace to graph updates, error signals and server-span latencies.

    `accept_us` is the (first, last) start time a span may carry: a sender can date a span at
    will, and a wrong time would train or erase baselines and close incidents. Spans outside it,
    and malformed ones, are skipped.
    """
    out = TraceOutputs()
    try:
        spans, service_of, span_by_id = _index_spans(trace)
    except _SPAN_ERRORS as e:
        log.debug("jaeger_trace_malformed", error=str(e))
        return out
    trace_id = _trace_id(trace.get("traceID", ""))
    for s in spans:
        try:
            start_us = int(s["startTime"])
            if accept_us is not None and not accept_us[0] <= start_us <= accept_us[1]:
                log.debug("jaeger_span_out_of_window", start_us=str(start_us)[:32])
                continue
            _add_span(out, s, start_us, service_of, span_by_id, trace_id, ingested_at)
        except _SPAN_ERRORS as e:
            log.debug("jaeger_span_malformed", error=str(e)[:200])
    return out


def _add_span(
    out: TraceOutputs,
    s: dict[str, Any],
    start_us: int,
    service_of: dict[str, str],
    span_by_id: dict[str, dict[str, Any]],
    trace_id: str | None,
    ingested_at: datetime,
) -> None:
    """Add what one span yields to `out`; raises one of `_SPAN_ERRORS` when it is malformed."""
    service = service_of.get(s["spanID"])
    if service is None:
        return
    tags = _tags(s)
    duration_ms = s["duration"] / 1000
    parent_span = _parent_span(s, span_by_id)
    parent = service_of[parent_span["spanID"]] if parent_span else None
    caller = parent if parent != service else None
    if caller is not None and parent_span is not None:
        update = _edge_update(parent_span, caller, service, duration_ms, start_us)
        if update is not None:
            out.updates.append(update)
    error = _is_error(tags)
    kind = str(tags.get("span.kind", ""))[:MAX_OPERATION_CHARS]
    if kind == "server":
        out.server_spans.append((service, duration_ms, error))
    if error:
        out.errors.append(
            _error_signal(
                s,
                service=service,
                tags=tags,
                kind=kind,
                caller=caller,
                duration_ms=duration_ms,
                start_us=start_us,
                trace_id=trace_id,
                ingested_at=ingested_at,
            )
        )


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def _trace_start_us(trace: dict[str, Any]) -> int:
    try:
        return min((int(s["startTime"]) for s in trace.get("spans", [])), default=0)
    except _SPAN_ERRORS:
        return 0


class JaegerCollector:
    """Polls the Jaeger query API and publishes graph updates and trace signals.

    Each trace is published whole and only then marked seen, so a bus outage retries the trace
    on the next poll (at worst duplicating that one trace's updates) instead of losing it.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        redis: Redis,
        *,
        interval_s: int = 30,
        settle_s: int = 10,
        overlap_s: int = 30,
        initial_lookback_s: int = 120,
        limit: int = 1000,
        signals_stream: str = stream_keys.SIGNALS,
        graph_stream: str = stream_keys.GRAPH_UPDATES,
        state: State | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._client = client
        self._redis = redis
        self._interval_s = interval_s
        self._settle_us = settle_s * _US
        self._overlap_us = overlap_s * _US
        self._initial_lookback_us = initial_lookback_s * _US
        self._limit = limit
        self._signals_stream = signals_stream
        self._graph_stream = graph_stream
        self._clock = clock
        self._state: State = state or MemoryState()
        self._cursor_loaded = False
        self._cursor_us: int | None = None
        self._known_services: dict[str, None] = {}  # insertion order, used as an ordered set

    async def poll_once(self) -> int:
        """Query Jaeger once. Returns the number of items published (updates + signals)."""
        if not self._cursor_loaded:
            try:
                self._cursor_us = await self._state.load_cursor()
            except BusError as e:
                log.warning("jaeger_state_unavailable", error=str(e))
                return 0
            self._cursor_loaded = True
        now = self._clock()
        end_us = int(now.timestamp()) * _US + now.microsecond - self._settle_us
        start_us = (
            end_us - self._initial_lookback_us
            if self._cursor_us is None
            else self._cursor_us - self._overlap_us
        )
        try:
            services = await self._services()
        except FETCH_ERRORS as e:
            log.warning("jaeger_services_failed", error=str(e))
            return 0
        published, complete = 0, True
        server_spans: list[tuple[str, float, bool]] = []
        accept_us = (start_us - MAX_SPAN_AGE_S * _US, end_us + self._settle_us + _SKEW_US)
        for service in services:
            fresh = await self._fresh_traces(service, start_us, end_us)
            if fresh is None:
                complete = False
                break
            count, spans, complete = await self._publish_traces(fresh, now, accept_us)
            published += count
            server_spans += spans
            if not complete:
                break
        published += await self._publish_stats(server_spans, now, end_us) if complete else 0
        if complete:
            self._cursor_us = end_us
            try:
                await self._state.save_cursor(end_us)
            except BusError as e:
                log.warning("jaeger_cursor_save_failed", error=str(e))
        return published

    async def _fresh_traces(
        self, service: str, start_us: int, end_us: int
    ) -> dict[str, dict[str, Any]] | None:
        """Unseen traces of `service` in `[start_us, end_us]`, keyed by trace id.

        None when the seen-set is unavailable and the poll must stop. A failed query yields
        nothing, so it only costs that service.
        """
        fresh: dict[str, dict[str, Any]] = {}
        try:
            traces = await self._traces(service, start_us, end_us)
        except FETCH_ERRORS as e:
            log.warning("jaeger_query_failed", service=service, error=str(e))
            return fresh
        for trace in traces:
            tid = str(trace.get("traceID", ""))[:MAX_OPERATION_CHARS]
            try:
                if tid and not await self._state.is_seen(tid):
                    fresh.setdefault(tid, trace)
            except BusError as e:
                log.warning("jaeger_state_unavailable", error=str(e))
                return None
        return fresh

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until `stop` is set. Never raises on backend or bus failures."""
        log.info("collector_started", backend="jaeger", interval_s=self._interval_s)
        await poll_until_stopped(self.poll_once, stop, self._interval_s)

    async def _services(self) -> list[str]:
        """Up to `MAX_SERVICES` services to query: the ones seen before, then new ones."""
        names = (await get_json(self._client, "/api/services")).get("data") or []
        listed = {
            n
            for n in names
            if isinstance(n, str)
            and 0 < len(n) <= MAX_SERVICE_CHARS
            and n not in _INTERNAL_SERVICES
        }
        known = [n for n in self._known_services if n in listed]
        chosen = [*known, *sorted(listed.difference(known))][:MAX_SERVICES]
        if len(listed) > MAX_SERVICES:
            log.warning("jaeger_services_capped", listed=len(listed), queried=MAX_SERVICES)
        self._known_services = dict.fromkeys(chosen)
        return sorted(chosen)

    async def _traces(self, service: str, start_us: int, end_us: int) -> list[dict[str, Any]]:
        """Every trace of `service` in the window.

        An answer cut at `limit`, or over the byte budget, is asked for again as two halves of
        its window, so a flood of requests cannot push other traces out of the result. When the
        query budget runs out or a tenth of a second still does not fit, the gap is logged.
        """
        found: dict[str, dict[str, Any]] = {}
        windows = [(start_us, end_us)]
        queries = lost = 0
        while windows:
            start, end = windows.pop()
            if queries >= MAX_QUERIES_PER_SERVICE:
                lost += 1
                continue
            queries += 1
            too_large = False
            try:
                traces = await self._query(service, start, end)
            except ResponseTooLarge:
                traces, too_large = [], True
            for trace in traces:
                found.setdefault(str(trace.get("traceID", "")), trace)
            if too_large or len(traces) >= self._limit:
                if end - start <= _MIN_SPLIT_US:
                    lost += 1
                    continue
                middle = (start + end) // 2
                windows += [(start, middle), (middle, end)]
        if lost:
            log.warning("jaeger_result_truncated", service=service, limit=self._limit, gaps=lost)
        return list(found.values())

    async def _query(self, service: str, start_us: int, end_us: int) -> list[dict[str, Any]]:
        params: dict[str, str | int] = {
            "service": service,
            "start": start_us,
            "end": end_us,
            "limit": self._limit,
        }
        data = (await get_json(self._client, "/api/traces", params)).get("data") or []
        return [t for t in data if isinstance(t, dict)]

    async def _publish_traces(
        self, fresh: dict[str, dict[str, Any]], now: datetime, accept_us: tuple[int, int]
    ) -> tuple[int, list[tuple[str, float, bool]], bool]:
        """Publish new traces oldest first. Returns (published, server spans, bus_ok)."""
        published = 0
        server_spans: list[tuple[str, float, bool]] = []
        for tid, trace in sorted(fresh.items(), key=lambda kv: (_trace_start_us(kv[1]), kv[0])):
            outputs = trace_to_outputs(trace, ingested_at=now, accept_us=accept_us)
            try:
                for update in sorted(
                    outputs.updates, key=lambda u: (u.observed_at, u.caller, u.callee)
                ):
                    await publish_graph_update(self._redis, update, stream=self._graph_stream)
                    published += 1
                for signal in sorted(outputs.errors, key=lambda s: (s.ts, s.attrs["span_id"])):
                    if await publish(self._redis, signal, stream=self._signals_stream) is not None:
                        published += 1
                await self._state.mark_seen(tid)
            except BusError as e:
                log.warning("jaeger_publish_failed", trace_id=tid, error=str(e))
                return published, server_spans, False
            server_spans.extend(outputs.server_spans)
        return published, server_spans, True

    async def _publish_stats(
        self, server_spans: list[tuple[str, float, bool]], now: datetime, end_us: int
    ) -> int:
        by_service: dict[str, list[tuple[float, bool]]] = defaultdict(list)
        for service, duration_ms, error in server_spans:
            by_service[service].append((duration_ms, error))
        published = 0
        for service in sorted(by_service):
            samples = by_service[service]
            signal = Signal(
                ts=_us_to_datetime(end_us),
                source=Source.JAEGER,
                type=SignalType.TRACE,
                service=service,
                attrs={
                    "metric": "span_latency",
                    "p95_ms": _p95([d for d, _ in samples]),
                    "span_count": len(samples),
                    "error_count": sum(1 for _, e in samples if e),
                    "ingested_at": now.isoformat(),
                },
            )
            try:
                if await publish(self._redis, signal, stream=self._signals_stream) is not None:
                    published += 1
            except BusError as e:
                log.warning("jaeger_publish_failed", service=service, error=str(e))
                break
        return published


async def amain() -> None:
    """Run the collector until SIGINT/SIGTERM. Reads JAEGER_URL, REDIS_URL, JAEGER_INTERVAL_S."""
    await run_collector(
        lambda client, redis, interval_s: JaegerCollector(
            client, redis, interval_s=interval_s, state=CollectorState(redis, "jaeger")
        ),
        url_env="JAEGER_URL",
        default_url="http://localhost:30686",
        interval_env="JAEGER_INTERVAL_S",
        timeout_s=20.0,
    )


if __name__ == "__main__":
    asyncio.run(amain())
