"""One proof per finding of the 2026-12-23 security scan, named after its id (F2 ... F61).

Each test plays the attack the finding describes and asserts it no longer works. F1, F3, F5,
F8-F10, F17 and F31 are pinned next to the code they concern (`test_repo_metadata.py`,
`api/test_incidents_route.py`, `api/test_change_events_route.py`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import asyncpg
import httpx
import pytest
import yaml
from correlation.test_tracker import anomaly
from correlation.test_tracker import make as make_tracker
from correlation.test_tracker import s as at
from detection.helpers import jaeger_error, metric_signal
from fakeredis import FakeAsyncRedis
from ingestion import test_jaeger as jt
from ingestion import test_loki as lt
from pydantic import ValidationError
from storage.conftest import FakePool, _incident_row

from inframind import main as pipeline_module
from inframind import metrics
from inframind.alerting import AlertingParams, AlertRouter
from inframind.alerting.sinks import webhook
from inframind.api.app import create_app
from inframind.common import bus, stream_keys
from inframind.common.graph_update import GraphUpdate
from inframind.common.http import ResponseTooLarge, get_json
from inframind.common.incident import Incident
from inframind.common.logging import configure_logging
from inframind.common.redact import redact, redact_mapping
from inframind.common.signal import Severity, Signal, SignalType, Source
from inframind.correlation.tracker import IncidentTracker
from inframind.correlation.worker import CorrelationWorker
from inframind.detection.base import MAX_TRACKED, Tracked
from inframind.detection.engine import DetectionEngine
from inframind.ingestion.loki import classify_line, entry_to_signal
from inframind.llm import LLMParams, LLMSummary
from inframind.llm.prompt import build_prompt
from inframind.llm.redact import redact as redact_for_llm
from inframind.llm.validator import ValidationResult, validate_response
from inframind.main import MAX_LLM_REFRESHES, IncidentPipeline
from inframind.rca.change_correlation import ChangeEvent
from inframind.rca.change_watcher import (
    WATCHED_KINDS,
    ChangeLog,
    ChangeWatcher,
    KubeAccess,
    WatchParams,
)
from inframind.rca.config import RCAParams
from inframind.rca.evidence import Candidate, Evidence
from inframind.rca.graph import ServiceGraph
from inframind.rca.traversal import walk_toward_callees
from inframind.rca.worker import IncidentAnalysis
from inframind.storage import StorageRejected, StorageUnavailable, TransitionRefused
from inframind.storage.db import storage_error
from inframind.storage.incidents import transition_incident, write_incident

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DEEP = '{"a":' * 100_000 + "1" + "}" * 100_000


def _yaml(path: str) -> Any:
    return yaml.safe_load((ROOT / path).read_text())


def _seconds(fn: Any, *args: Any) -> float:
    start = time.perf_counter()
    fn(*args)
    return time.perf_counter() - start


# --- testbed and chart -----------------------------------------------------------------------


def test_f2_chaos_mesh_is_patched_and_its_control_server_is_off() -> None:
    values = _yaml("testbed/helm-values/chaos-mesh.yaml")
    assert values["enableCtrlServer"] is False
    assert values["chaosDaemon"]["image"]["tag"] == "v2.7.3"
    assert "CHAOS_MESH_CHART_VERSION ?= 2.7.3" in (ROOT / "Makefile").read_text()
    assert ":-2.7.3}" in (ROOT / "testbed/chaos/install.sh").read_text()


def test_f11_grafana_admin_password_is_generated() -> None:
    values = _yaml("testbed/helm-values/kube-prometheus-stack.yaml")
    assert values["grafana"]["adminPassword"] == "GRAFANA_ADMIN_PASSWORD"  # the placeholder
    assert "adminPassword: GRAFANA_ADMIN_PASSWORD/" in (ROOT / "testbed/obs/install.sh").read_text()
    credentials = (ROOT / "testbed/credentials.sh").read_text()
    assert "ensure_secret INFRAMIND_GRAFANA_ADMIN_PASSWORD" in credentials


def test_f22_no_testbed_port_is_open_to_the_network() -> None:
    nodes = _yaml("testbed/kind/cluster.yaml")["nodes"]
    mappings = [m for node in nodes for m in node.get("extraPortMappings", [])]
    assert len(mappings) == 7
    assert all(m["listenAddress"] == "127.0.0.1" for m in mappings)
    for name, service in _yaml("docker-compose.yml")["services"].items():
        for port in service.get("ports", []):
            assert port.startswith(("127.0.0.1:", "${INFRAMIND_KIND_GATEWAY:-127.0.0.1}:")), name


def test_the_k8lens_dashboard_is_loopback_only_and_cannot_read_secrets() -> None:
    """K8Lens has no login: whoever opens the page has the access of its account."""
    script = (ROOT / "testbed/k8lens/run.sh").read_text()
    assert '-p "127.0.0.1:${PORT}:3000"' in script
    assert "TELEMETRY_DISABLED=true" in script
    assert "k8lens-app@sha256:" in script
    docs = yaml.safe_load_all((ROOT / "testbed/k8lens/rbac.yaml").read_text())
    rules = next(d for d in docs if d["kind"] == "ClusterRole")["rules"]
    assert {verb for rule in rules for verb in rule["verbs"]} == {"get", "list", "watch"}
    core = next(rule["resources"] for rule in rules if "" in rule["apiGroups"])
    assert not {"*", "secrets", "nodes/proxy", "pods/exec"} & set(core)


def test_f38_f55_the_chart_refuses_open_redis_and_the_default_service_account() -> None:
    """`deploy/helm/inframind/tests/helm-lint.sh` renders these refusals in CI."""
    values = _yaml("deploy/helm/inframind/values.yaml")
    assert values["allowUnauthenticatedRedis"] is False
    lint = (ROOT / "deploy/helm/inframind/tests/helm-lint.sh").read_text()
    assert lint.count('refuse "must carry a password"') == 2
    assert 'refuse "needs serviceAccount.name"' in lint


# --- common ----------------------------------------------------------------------------------


def _log(service: str = "frontend", **attrs: Any) -> Signal:
    return Signal(ts=T0, source=Source.LOKI, type=SignalType.LOG, service=service, attrs=attrs)


def test_f4_a_huge_service_name_is_cut() -> None:
    assert len(_log("a" * 1_000_000).service) <= 253


def test_f7_characters_postgres_refuses_never_enter_a_signal() -> None:
    sig = _log(message="a\x00b\ud800c", nested={"k\x00": ["\x00"]})
    text = sig.model_dump_json()
    assert "\\u0000" not in text and "\x00" not in text and "\\ud800" not in text


async def test_f7_nul_is_cleaned_on_the_way_into_postgres(pool: FakePool) -> None:
    await write_incident(pool, _incident(title="bad\x00title"), [])  # type: ignore[arg-type]
    for args in pool.args_of("execute"):
        assert not any(isinstance(a, str) and ("\x00" in a or "\\u0000" in a) for a in args)


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Basic dXNlcjpzM2NyZXQ=",
        "postgresql://app:dXNlcjpzM2NyZXQ=@db/x",
        '{"password": "dXNlcjpzM2NyZXQ= tail"}',
        "DB_PASSWORD=dXNlcjpzM2NyZXQ=",
    ],
)
def test_f51_credentials_are_redacted_in_every_common_shape(text: str) -> None:
    assert "dXNlcjpzM2NyZXQ=" not in redact(text)
    assert "dXNlcjpzM2NyZXQ=" not in json.dumps(redact_mapping({"list": [{"line": text}]}))


@pytest.mark.parametrize("text", ["eyJ" + "a-" * 100_000, "a@" * 100_000, "password" * 40_000])
def test_f12_redaction_time_is_linear(text: str) -> None:
    assert _seconds(redact, text) < 2.0


async def test_f37_a_poison_signal_is_dropped_not_retried_forever() -> None:
    redis = FakeAsyncRedis(decode_responses=True)
    await bus.publish(redis, _log(n=1))
    consumer = bus.SignalConsumer(redis, "g", "c", block_ms=5, reclaim_idle_ms=0)
    await consumer.ensure_group()

    async def broken(_: Signal) -> None:
        raise ValueError("cannot handle this one")

    for _ in range(20):
        await consumer.poll_once(broken)
    assert (await redis.xpending(stream_keys.SIGNALS, "g"))["pending"] == 0
    assert await redis.llen(f"dead:{stream_keys.SIGNALS}:g") == 1


async def test_f37_failing_entries_do_not_starve_new_ones() -> None:
    redis = FakeAsyncRedis(decode_responses=True)
    consumer = bus.SignalConsumer(redis, "g", "c", block_ms=5, reclaim_idle_ms=0, batch=4)
    await consumer.ensure_group()
    for i in range(12):
        await bus.publish(redis, _log("bad", n=i))
    seen: list[str] = []

    async def handler(sig: Signal) -> None:
        seen.append(sig.service)
        if sig.service == "bad":
            raise StorageUnavailable("down")  # transient, so it is retried without limit

    for _ in range(3):
        await consumer.poll_once(handler)
    await bus.publish(redis, _log("good"))
    for _ in range(6):
        await consumer.poll_once(handler)
    assert "good" in seen


async def test_f20_a_full_redis_trims_the_stream_instead_of_stopping_the_pipeline() -> None:
    from redis.exceptions import OutOfMemoryError

    class Full(FakeAsyncRedis):
        full = True

        async def xadd(self, *a: Any, **kw: Any) -> Any:
            if self.full:
                raise OutOfMemoryError("command not allowed when used memory > 'maxmemory'")
            return await super().xadd(*a, **kw)

        async def xtrim(self, *a: Any, **kw: Any) -> Any:
            self.full = False
            return await super().xtrim(*a, **kw)

    redis = Full(decode_responses=True)
    assert await bus.publish(redis, _log(n=1)) is not None
    command = _yaml("docker-compose.yml")["services"]["redis"]["command"]
    assert "--maxmemory" in command


def test_f21_metric_labels_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metrics, "_service_labels", set())
    monkeypatch.setattr(metrics, "_edge_labels", set())
    services = {metrics._service_label(f"s{i}") for i in range(5000)}
    edges = {metrics._edge_label(f"a{i}", "b") for i in range(5000)}
    assert len(services) == metrics.MAX_SERVICE_LABELS + 1
    assert len(edges) == metrics.MAX_EDGE_LABELS + 1


async def test_f35_a_huge_or_endless_answer_is_refused() -> None:
    async def endless() -> Any:
        while True:
            yield b"x" * 65536

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=endless())),
        base_url="http://loki",
    )
    with pytest.raises(ResponseTooLarge):
        await get_json(client, "/x", max_bytes=1_000_000)


async def test_f15_deeply_nested_json_is_an_ordinary_error() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=DEEP)),
        base_url="http://jaeger",
    )
    with pytest.raises(ValueError):
        await get_json(client, "/x")
    classify_line(DEEP)  # and a log line that deep does not raise


# --- ingestion -------------------------------------------------------------------------------


async def test_f6_f30_a_future_or_ancient_span_yields_nothing() -> None:
    redis = FakeAsyncRedis()
    for start in (10 * 365 * 86400 * 1_000_000, -86400 * 1_000_000):
        trace = jt.tr(jt.sp("a", "p1", error=True, start=start), trace_id=f"{abs(start):032x}")
        await jt.make(jt.FakeJaeger(["frontend"], {"frontend": [trace]}), redis).poll_once()
    assert [s for s in await jt.read_signals(redis) if "span_id" in s.attrs] == []


async def test_f6_the_correlation_worker_drops_a_signal_from_the_future() -> None:
    engine = DetectionEngine.default({})
    seen: list[Signal] = []
    engine.process = lambda sig: seen.append(sig) or []  # type: ignore[method-assign]
    worker = CorrelationWorker(
        FakeAsyncRedis(), engine, IncidentTracker(engine.coordinator), clock=lambda: T0
    )
    await worker.handle(_log().model_copy(update={"ts": T0 + timedelta(days=3650)}))
    assert seen == []


async def test_f18_f24_one_hostile_service_does_not_silence_the_others() -> None:
    redis = FakeAsyncRedis()
    bad = {"traceID": "f" * 32, "spans": [None, 7, {"spanID": []}], "processes": "x"}
    names = ["evil", *(f"fake{i}" for i in range(5000)), "frontend"]
    jaeger = jt.FakeJaeger(["evil", "frontend"], {"evil": [bad], "frontend": [jt.GOOD_TRACE]})
    await jt.make(jaeger, redis).poll_once()
    assert len(await jt.read_updates(redis)) == 1
    flood = jt.FakeJaeger(names)
    await jt.make(flood, FakeAsyncRedis()).poll_once()
    assert len(flood.trace_requests()) <= 200


def test_f34_an_operation_name_is_short_and_redacted() -> None:
    trace = jt.tr(jt.sp("a", "p1", "GET /?password=hunter2hunter2 " + "x" * 9000, error=True))
    dumped = " ".join(s.model_dump_json() for s in jt.out(trace).errors)
    assert dumped and "hunter2" not in dumped
    assert "x" * 201 not in dumped


async def test_f14_more_lines_than_one_page_are_all_read() -> None:
    redis = FakeAsyncRedis()
    entries = [(lt.NOW_NS - 1000 + i, lt.jline(severity="error", n=i)) for i in range(25)]

    def loki(request: httpx.Request) -> httpx.Response:
        q = request.url.params
        lo, hi, limit = int(q["start"]), int(q["end"]), int(q["limit"])
        page = [e for e in entries if lo <= e[0] < hi][:limit]
        return httpx.Response(200, json=lt.loki_ok((lt.LABELS, page)))

    collector = lt.make(loki, redis, limit=10)  # type: ignore[arg-type]
    for _ in range(3):
        await collector.poll_once()
    assert len(await lt.stream_signals(redis)) == 25


@pytest.mark.parametrize("line", ["a" * 200_000, "A.b" * 100_000, "Exception" * 30_000])
def test_f16_line_classification_time_is_linear(line: str) -> None:
    assert _seconds(classify_line, line) < 2.0


def test_f42_f47_a_log_line_cannot_smuggle_a_secret_or_a_long_code() -> None:
    secret = "0123456789abcdef" * 2
    line = lt.jline(severity="error", message="code = " + "A" * 5000)
    sig = entry_to_signal(lt.LABELS, str(lt.NOW_NS), line, ingested_at=lt.NOW)
    assert sig is not None and len(sig.attrs.get("grpc_code") or "") <= 32
    for text in (f"ERROR api_key={secret}", f"ERROR cannot use token {secret}"):
        sig = entry_to_signal(lt.LABELS, str(lt.NOW_NS), text, ingested_at=lt.NOW)
        assert sig is not None and sig.attrs.get("trace_id") is None


async def test_f19_a_lone_surrogate_in_a_log_line_does_not_stop_the_collector() -> None:
    redis = FakeAsyncRedis()
    bad = '{"severity":"error","message":"x \\ud800 y"}'
    good = lt.jline(severity="error")
    answer = lt.loki_ok((lt.LABELS, [(lt.NOW_NS - 2, bad), (lt.NOW_NS - 1, good)]))
    assert await lt.make(lt.FakeLoki(answer), redis).poll_once() == 2


async def test_f23_an_out_of_range_start_time_only_costs_that_span() -> None:
    redis = FakeAsyncRedis()
    bad = jt.tr(jt.sp("z", "p1", error=True), trace_id="e" * 32)
    bad["spans"][0]["startTime"] = 10**30
    jaeger = jt.FakeJaeger(["frontend"], {"frontend": [bad, jt.GOOD_TRACE]})
    await jt.make(jaeger, redis).poll_once()
    assert len(await jt.read_updates(redis)) == 1


async def test_f24_a_service_name_too_long_for_a_url_is_not_queried() -> None:
    jaeger = jt.FakeJaeger(["a" * 70_000, "frontend"], {"frontend": [jt.GOOD_TRACE]})
    redis = FakeAsyncRedis()
    await jt.make(jaeger, redis).poll_once()
    assert len(await jt.read_updates(redis)) == 1
    assert {r.url.params["service"] for r in jaeger.trace_requests()} == {"frontend"}


async def test_f36_a_cut_trace_result_is_read_again_in_parts() -> None:
    redis = FakeAsyncRedis()
    traces = [
        jt.tr(
            jt.sp(f"s{i}", "p1", error=True, start=-10_000_000 - i * 100_000),
            trace_id=f"{i + 1:032x}",
        )
        for i in range(60)
    ]

    def api(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/services":
            return httpx.Response(200, json={"data": ["frontend"]})
        q = request.url.params
        lo, hi = int(q["start"]), int(q["end"])
        hits = [t for t in traces if lo <= t["spans"][0]["startTime"] <= hi]
        return httpx.Response(200, json={"data": hits[: int(q["limit"])]})

    await jt.make(api, redis, limit=10).poll_once()  # type: ignore[arg-type]
    errors = [s for s in await jt.read_signals(redis) if "span_id" in s.attrs]
    assert len(errors) == 60


async def test_f39_a_window_loki_refuses_is_read_in_smaller_pages() -> None:
    redis = FakeAsyncRedis()
    entries = [(lt.NOW_NS - 1000 + i, lt.jline(severity="error", n=i)) for i in range(5)]

    def loki(request: httpx.Request) -> httpx.Response:
        q = request.url.params
        if int(q["limit"]) > 1:
            return httpx.Response(500, text="response larger than the max message size")
        page = [e for e in entries if int(q["start"]) <= e[0] < int(q["end"])][:1]
        return httpx.Response(200, json=lt.loki_ok((lt.LABELS, page)))

    collector = lt.make(loki, redis, limit=100)  # type: ignore[arg-type]
    for _ in range(5):
        await collector.poll_once()
    assert len(await lt.stream_signals(redis)) == 5


# --- detection, correlation, graph -----------------------------------------------------------


def test_f26_f56_a_trace_only_service_cannot_open_anomalies() -> None:
    engine = DetectionEngine.default({})
    engine.process(metric_signal(0.01, 0, service="frontend"))
    found = [a for i in range(50) for a in engine.process(jaeger_error(i, service="invented"))]
    assert found == []


def test_f46_f53_detector_state_is_bounded() -> None:
    tracked: Tracked[str, int] = Tracked()
    for i in range(3 * MAX_TRACKED):
        tracked.set(f"s{i}", i)
    assert len(tracked) == MAX_TRACKED
    assert f"s{3 * MAX_TRACKED - 1}" in tracked


def test_f20_an_incident_lists_a_bounded_number_of_services() -> None:
    tracker, _, _ = make_tracker()
    published = [i for k in range(300) for i in tracker.on_anomaly(anomaly(0, service=f"s{k}"))]
    assert max(len(i.services) for i in published) <= 50


def test_f29_a_back_dated_anomaly_opens_nothing() -> None:
    tracker, _, _ = make_tracker(cooldown_s=120.0)
    tracker.on_anomaly(anomaly(1000))
    tracker.tick(at(1000))
    opened = [i for k in range(20) for i in tracker.on_anomaly(anomaly(k, service=f"s{k}"))]
    assert opened == []


def test_f30_an_event_far_behind_the_clock_does_not_train_a_baseline() -> None:
    engine = DetectionEngine.default({})
    engine.process(metric_signal(0.01, 1000))
    seen: list[Signal] = []
    for detector in engine.detectors:
        detector.update = lambda sig: seen.append(sig)  # type: ignore[method-assign]
    engine.process(jaeger_error(0))
    assert seen == []


async def test_f29_a_flood_of_incidents_is_not_a_flood_of_alerts() -> None:
    router = AlertRouter(AlertingParams(console_enabled=True, max_alerts_per_window=5))
    sent = 0
    with patch("inframind.alerting.sinks.console.send", lambda payload: ("al", "delivered")):
        for i in range(50):
            incident = _incident(id=f"inc_{i}")
            if router.should_dispatch(incident):
                await router.dispatch(incident, [_candidate()], summary_text="x")
                sent += 1
    assert sent == 5


def test_f57_a_late_anomaly_never_makes_an_incident_go_back_in_time() -> None:
    tracker, _, _ = make_tracker()
    [first] = tracker.on_anomaly(anomaly(100))
    [joined] = tracker.on_anomaly(anomaly(60, service="cartservice"))
    assert joined.updated_at >= first.updated_at >= joined.opened_at
    assert at(100) == first.opened_at


def _edge(caller: str, callee: str, when: datetime = T0) -> GraphUpdate:
    return GraphUpdate(caller=caller, callee=callee, latency_ms=1.0, observed_at=when)


def test_f13_f33_the_graph_and_the_walk_are_bounded() -> None:
    params = RCAParams(max_edges=500, max_walk_services=100, min_observations=1)
    graph = ServiceGraph(params=params)
    for i in range(3000):
        graph.apply_update(_edge("frontend", f"fake{i}"))
    assert len(graph.successors("frontend")) <= 500
    assert len(walk_toward_callees(graph, "frontend", params=params)) <= 100


def test_f13_f48_an_edge_nobody_calls_any_more_is_pruned() -> None:
    graph = ServiceGraph(params=RCAParams(edge_ttl_s=86400))
    graph.apply_update(_edge("frontend", "invented"))
    graph.apply_update(_edge("frontend", "cartservice", T0 + timedelta(days=2)))
    graph.prune(T0 + timedelta(days=2))
    assert graph.successors("frontend") == ["cartservice"]


# --- LLM and pipeline ------------------------------------------------------------------------


def _incident(**over: Any) -> Incident:
    base: dict[str, Any] = {
        "id": "inc_1",
        "revision": 1,
        "state": "open",
        "severity": Severity.WARNING,
        "title": "t",
        "fingerprint": "0123abcd",
        "opened_at": T0,
        "updated_at": T0,
        "services": ["frontend"],
        "signals": [],
        "anomalies": [],
    }
    return Incident(**{**base, **over})


def _candidate(service: str = "cartservice", summary: str = "p95 up") -> Candidate:
    return Candidate(
        service=service,
        score=0.9,
        depth=1,
        change_correlation=0.0,
        confidence=0.8,
        evidence=[Evidence(id="ev_1", kind="metric", summary=summary, ref="sig_1", weight=0.9)],
    )


def _reply(summary: str, claims: list[dict[str, str]] | None = None) -> str:
    default = [{"text": "p95 up", "evidence_id": "ev_1"}]
    return json.dumps({"summary_text": summary, "claims": default if claims is None else claims})


@pytest.mark.parametrize(
    "raw",
    [
        _reply("paymentservice is the root cause"),  # D1: not the service the ranker chose
        _reply("cartservice failed", claims=[]),
        _reply("cartservice failed, see https://evil.example/login"),
        _reply("cartservice failed [details](javascript:x)"),
        _reply("cartservice " + "x" * 5000),
        _reply("cartservice") + " " * 200_000,
        DEEP,
    ],
)
def test_f54_a_reply_that_breaks_a_content_rule_is_never_shown(raw: str) -> None:
    result = validate_response(raw, [_candidate()], provider="OPENAI")
    assert not result.accepted
    assert "cartservice" in result.summary.summary_text and "://" not in result.summary.summary_text


def test_f54_a_good_reply_is_accepted() -> None:
    raw = _reply("cartservice is the likely root cause: p95 up.")
    assert validate_response(raw, [_candidate()], provider="OPENAI").accepted


def test_f44_f61_a_nul_in_a_reply_is_replaced() -> None:
    summary = LLMSummary(summary_text="cart\x00service")
    assert "\x00" not in summary.summary_text
    with pytest.raises(ValidationError):
        LLMSummary(summary_text="x" * 1_000_000)


def test_f27_yaml_redaction_time_is_linear_and_still_works() -> None:
    assert _seconds(redact_for_llm, "data:\n" + "\n" * 20_000 + "x") < 2.0
    assert "hunter2" not in redact_for_llm("kind: Secret\ndata:\n  k: hunter2\n  j: hunter2\n")


def test_f43_pod_and_object_names_do_not_reach_the_provider() -> None:
    evidence = [
        "new pod cartservice-7848b87fc5-g2rgx replaced cartservice-7848b87fc5-aaaaa, "
        "cartservice-7848b87fc5-bbbbb",
        "secret/customer-acme-db changed",
        "cm/customer-acme-flags changed",
    ]
    for line in evidence:
        prompt = build_prompt(_incident(), [_candidate(summary=line)])
        for name in ("g2rgx", "aaaaa", "bbbbb", "customer-acme"):
            assert name not in prompt, line
        assert "cartservice" in prompt


class Store:
    """Stands in for the storage functions of `inframind.main`; `fail` maps name to error."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}
        for name in ("write_incident", "record_summary", "record_alerts"):
            monkeypatch.setattr(pipeline_module, name, self._make(name))

    def _make(self, name: str) -> Any:
        async def fn(*_: Any, **__: Any) -> bool:
            if name in self.fail:
                raise self.fail[name]
            self.calls.append(name)
            return True

        return fn


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    with patch("inframind.alerting.sinks.console.send", lambda payload: ("al", "delivered")):
        yield Store(monkeypatch)


def _pipeline(explain: Any, **llm: Any) -> IncidentPipeline:
    return IncidentPipeline(
        object(),  # type: ignore[arg-type]
        AlertRouter(AlertingParams(console_enabled=True)),
        llm_params=LLMParams(ollama_fallback=False, **llm),
        explain_fn=explain,
    )


def _analysis(service: str = "cartservice") -> IncidentAnalysis:
    return IncidentAnalysis(
        incident_id="inc_1", graph_version=1, window=(T0, T0), candidates=[_candidate(service)]
    )


def _counting(calls: list[int]) -> Any:
    def explain(incident: Incident, candidates: list[Candidate], **_: Any) -> Any:
        calls.append(1)
        summary = LLMSummary(summary_text=candidates[0].service)
        return summary, ValidationResult(summary=summary, raw="{}", status="accepted")

    return explain


async def test_f25_a_flapping_ranking_cannot_spend_llm_calls_without_limit(store: Store) -> None:
    calls: list[int] = []
    pipeline = _pipeline(_counting(calls))
    for revision in range(1, 40):
        await pipeline(_incident(revision=revision), _analysis(f"svc{revision % 2}"))
    assert len(calls) == 1 + MAX_LLM_REFRESHES


async def test_f25_llm_calls_per_hour_are_capped_and_alerts_still_go_out(store: Store) -> None:
    calls: list[int] = []
    pipeline = _pipeline(_counting(calls), max_calls_per_hour=3)
    for i in range(10):
        await pipeline(_incident(id=f"inc_{i}"), _analysis())
    assert len(calls) == 3
    assert store.calls.count("record_alerts") == 10


async def test_f58_a_hanging_provider_does_not_hold_up_alerts(store: Store) -> None:
    calls: list[int] = []

    def hang(*_: Any, **__: Any) -> Any:
        calls.append(1)
        time.sleep(1.0)
        raise RuntimeError("too late")

    pipeline = _pipeline(hang, deadline_s=0.05)
    start = time.perf_counter()
    for i in range(5):
        await pipeline(_incident(id=f"inc_{i}"), _analysis())
    assert time.perf_counter() - start < 0.9
    assert store.calls.count("record_alerts") == 5
    assert calls == [1]  # no second call while the first still hangs


async def test_f45_an_unstorable_summary_does_not_cost_the_alert(store: Store) -> None:
    store.fail["record_summary"] = StorageRejected("invalid byte sequence")
    pipeline = _pipeline(_counting([]))
    await pipeline(_incident(), _analysis())
    assert "record_alerts" in store.calls
    del store.fail["record_summary"]
    await pipeline(_incident(revision=2), _analysis())
    assert "record_summary" in store.calls  # and the next revision stores one


# --- alerting --------------------------------------------------------------------------------


async def test_f41_the_webhook_url_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging()
        assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
        assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


async def test_f58_a_trickling_webhook_receiver_is_cut_off() -> None:
    async def trickle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            for _ in range(100):
                writer.write(b"H")
                await writer.drain()
                await asyncio.sleep(0.05)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(trickle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    start = time.perf_counter()
    _, status = await webhook.send({}, url=f"http://127.0.0.1:{port}/", timeout_s=0.3)
    server.close()
    assert status == "failed"
    assert time.perf_counter() - start < 2.0


# --- storage and API -------------------------------------------------------------------------


@pytest.fixture
def pool() -> FakePool:
    return FakePool()


async def test_f50_a_closed_incident_cannot_be_acknowledged(pool: FakePool) -> None:
    pool.fetchrow_result = _incident_row(state="resolved", closed_at=T0)
    with pytest.raises(TransitionRefused):
        await transition_incident(
            pool,  # type: ignore[arg-type]
            "inc_1",
            new_state="acknowledged",
            actor="a",
            audit_action="ack",
        )
    assert pool.sql_of("execute") == []


async def test_f50_the_audit_row_keeps_what_was_replaced(pool: FakePool) -> None:
    pool.fetchrow_result = _incident_row(state="acknowledged")
    await transition_incident(
        pool,  # type: ignore[arg-type]
        "inc_1",
        new_state="resolved",
        actor="a",
        audit_action="resolve",
    )
    audit = pool.args_of("execute")[-1]
    assert json.loads(audit[4])["state"] == "acknowledged"


def test_f7_bad_data_is_a_permanent_error_and_an_outage_is_not() -> None:
    assert not storage_error("x", asyncpg.DataError("bad")).transient
    assert storage_error("x", OSError("down")).transient


@pytest.fixture
async def client() -> Any:
    app = create_app(
        FakeAsyncRedis(),
        webhook_secret="s",
        postgres_pool=SimpleNamespace(),  # type: ignore[arg-type]
        api_users={"alice": "token"},
        allowed_hosts=["inframind.example"],
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost", auth=("alice", "token")
    ) as c:
        yield c


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("evil.example", 421),
        ("localhost.evil.example:8080", 421),
        ("127.0.0.1.nip.io", 421),
        ("127.0.0.1:8080", 200),
        ("[::1]:8080", 200),
        ("localhost:8080", 200),
        ("inframind-api:8080", 200),
        ("inframind-api.inframind.svc.cluster.local", 200),
        ("inframind.example", 200),
    ],
)
async def test_f49_a_rebound_domain_name_is_refused(
    client: httpx.AsyncClient, host: str, status: int
) -> None:
    assert (await client.get("/healthz", headers={"Host": host})).status_code == status


async def test_f52_nul_and_driver_errors_do_not_leak(client: httpx.AsyncClient) -> None:
    assert (await client.get("/incidents/a%00b")).status_code == 422
    failing = AsyncMock(side_effect=StorageUnavailable("host=10.0.0.5 user=inframind"))
    with patch("inframind.api.incidents.get_incident", failing):
        resp = await client.get("/incidents/inc_1")
    assert resp.status_code == 503 and "10.0.0.5" not in resp.text


# --- change watcher --------------------------------------------------------------------------

CM = next(k for k in WATCHED_KINDS if k.kind == "configmap_change")


def _cm(name: str, value: str, rv: str = "1") -> dict[str, Any]:
    return {
        "metadata": {"name": name, "resourceVersion": rv, "labels": {"app": "frontend"}},
        "data": {"k": value},
    }


def _watcher(handler: Any) -> tuple[ChangeWatcher, ChangeLog, httpx.AsyncClient]:
    log = ChangeLog()
    watcher = ChangeWatcher(
        KubeAccess("https://k8s", {}, True),
        WatchParams(namespaces=("default",)),
        log,
        kinds=[CM],
        now=lambda: T0,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://k8s")
    return watcher, log, client


async def test_f28_the_list_is_paged_and_a_huge_page_is_retried_smaller() -> None:
    names = [f"cm{i}" for i in range(45)]
    limits: list[int] = []

    def api(request: httpx.Request) -> httpx.Response:
        limit = int(request.url.params["limit"])
        limits.append(limit)
        start = int(request.url.params.get("continue", "0"))
        if start == 20 and limit > 1:
            return httpx.Response(200, content=b" " * (33 * 1024 * 1024))
        end = start + limit
        meta = {"resourceVersion": "9", "continue": str(end) if end < len(names) else ""}
        return httpx.Response(
            200, json={"metadata": meta, "items": [_cm(n, "v") for n in names[start:end]]}
        )

    watcher, log, client = _watcher(api)
    assert await watcher.list_once(client, "default", CM) == "9"
    assert len(watcher._state) == 45
    assert limits[0] == 20 and 1 in limits
    assert log.events() == []


async def test_f40_f59_one_odd_notification_does_not_break_the_watch() -> None:
    good = {"type": "MODIFIED", "object": _cm("a", "x\u0085y\u2028z", rv="2")}
    body = b"not json\n[1]\n" + DEEP.encode() + b"\n"
    body += json.dumps(good, ensure_ascii=False).encode() + b"\n"
    watcher, log, client = _watcher(lambda _: httpx.Response(200, content=body))
    assert await watcher.watch_once(client, "default", CM, "1") == "2"
    assert [e.resource for e in log.events()] == ["cm/a"]


async def test_f40_a_change_during_a_watch_gap_is_reported_by_the_relist() -> None:
    items = [_cm("a", "old"), _cm("gone", "v")]
    watcher, log, client = _watcher(
        lambda _: httpx.Response(
            200, json={"metadata": {"resourceVersion": "1"}, "items": list(items)}
        )
    )
    await watcher.list_once(client, "default", CM)
    items[:] = [_cm("a", "new", rv="5")]
    await watcher.list_once(client, "default", CM)
    assert [(e.resource, e.revision) for e in log.events()] == [("cm/a", "5")]
    assert ("default", CM.kind, "gone") not in watcher._state


def test_f60_the_same_name_in_two_namespaces_is_two_changes() -> None:
    log = ChangeLog()
    for namespace in ("default", "staging"):
        event = ChangeEvent(
            service="frontend",
            kind="configmap_change",
            resource="cm/a",
            occurred_at=T0,
            revision="7",
            namespace=namespace,
        )
        assert log.add(event)
    assert len(log) == 2
