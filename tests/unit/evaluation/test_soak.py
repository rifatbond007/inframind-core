"""The fault-free soak window (D6): scenario rules, scoring, and the `--soak` CLI."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from inframind.common.signal import Severity, Signal, SignalType, Source
from inframind.evaluation.runner import main as main_mod
from inframind.evaluation.scenarios import ScenarioError, load_set, parse_scenario
from inframind.evaluation.schema import FixtureMeta, ScenarioSpec
from inframind.evaluation.soak import SOAK_JSON, score_soak, soak_summary

T0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
WINDOW_S = 2700.0


def _soak_raw(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "scenario_id": "soak-99-test",
        "set": "soak",
        "seed": 3099,
        "fault_type": "none",
        "target_service": "",
        "target_namespace": "default",
        "duration_s": WINDOW_S,
        "warmup_s": 60,
        "cooldown_s": 0,
        "expected_root_cause": "",
        "expected_affected_services": [],
        "metrics_to_assert": [],
        "repeats": 1,
    }
    raw.update(overrides)
    return raw


def _soak_spec() -> ScenarioSpec:
    return parse_scenario(_soak_raw(), source="soak-99.yaml")


# --- scenario rules ----------------------------------------------------------------------


def test_the_committed_soak_scenario_loads_and_stays_out_of_dev_and_test() -> None:
    """One 30-60 min fault-free window, one repeat, and never part of the accuracy sets."""
    (spec,) = load_set("soak")
    assert spec.is_soak and spec.set == "soak"
    assert 1800 <= spec.duration_s <= 3600
    assert spec.repeats == 1 and not spec.expected_root_cause and not spec.chaos.kind
    ids = {s.scenario_id for s in load_set("dev") + load_set("test")}
    assert spec.scenario_id not in ids


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"chaos": {"kind": "PodChaos", "spec": {"action": "pod-kill"}}}, "must not inject"),
        ({"config_change": {"resource": "deployment/x"}}, "must not inject"),
        ({"expected_root_cause": "frontend"}, "no expected_root_cause"),
        ({"duration_s": 600}, "30-60 min"),
        ({"set": "dev"}, "set: soak"),
        ({"fault_type": "pod_kill"}, "set: soak"),
    ],
)
def test_a_soak_scenario_that_is_not_fault_free_is_a_load_error(
    overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ScenarioError, match=message):
        parse_scenario(_soak_raw(**overrides), source="bad.yaml")


# --- scoring ------------------------------------------------------------------------------


def _cpu(ts: datetime, service: str) -> Signal:
    return Signal(
        ts=ts,
        source=Source.PROMETHEUS,
        type=SignalType.METRIC,
        service=service,
        severity=Severity.INFO,
        attrs={"metric": "cpu_cores", "value": 0.01},
    )


def _error_burst(at: datetime, service: str, n: int = 80) -> list[Signal]:
    return [
        Signal(
            ts=at + timedelta(milliseconds=i),
            source=Source.LOKI,
            type=SignalType.LOG,
            service=service,
            severity=Severity.CRITICAL,
            attrs={"message": "could not retrieve cart"},
        )
        for i in range(n)
    ]


def _alert(ts: datetime, service: str, name: str) -> Signal:
    return Signal(
        ts=ts,
        source=Source.ALERTMANAGER,
        type=SignalType.ALERT,
        service=service,
        severity=Severity.WARNING,
        attrs={"alertname": name, "status": "firing"},
    )


def _soak_fixture(root: Path, extra: list[Signal] | None = None) -> Path:
    """A soak recording: a 10-min baseline, then the window; quiet CPU on two services."""
    d = root / "r0"
    d.mkdir(parents=True)
    signals = [
        _cpu(T0 + timedelta(seconds=s), svc)
        for s in range(-600, int(WINDOW_S) + 45, 30)
        for svc in ("frontend", "cartservice")
    ]
    signals += extra or []
    signals.sort(key=lambda s: (s.ts, s.id))
    (d / "signals.ndjson").write_text("".join(s.model_dump_json() + "\n" for s in signals))
    meta = FixtureMeta("soak-99-test", 3099, 0, T0, WINDOW_S, T0)
    (d / "meta.json").write_text(
        json.dumps({**meta.as_dict(), "recorded_live": True, "fault_free": True})
    )
    (d / "graph.json").write_text('{"edges": [], "callers": {}}')
    return d


def test_a_quiet_window_has_no_false_alarms(tmp_path: Path) -> None:
    run = score_soak(_soak_fixture(tmp_path), spec=_soak_spec(), seed=3099, repeat=0)
    assert run.false_alarms == 0 and run.false_alarms_per_hour == 0.0
    assert run.hours == pytest.approx(0.75)
    assert run.run_id == "soak-99-test@3099r0:soak"


def test_an_incident_inside_the_window_is_a_false_alarm(tmp_path: Path) -> None:
    burst = _error_burst(T0 + timedelta(minutes=20), "frontend")
    run = score_soak(_soak_fixture(tmp_path, burst), spec=_soak_spec(), seed=3099, repeat=0)
    assert run.false_alarms >= 1
    assert run.false_alarms_per_hour == pytest.approx(run.false_alarms / 0.75)
    assert "frontend" in run.false_alarms_by_service
    assert all(T0.isoformat() <= a.opened_at for a in run.incidents)


def test_an_incident_in_the_baseline_before_the_window_is_not_counted(tmp_path: Path) -> None:
    burst = _error_burst(T0 - timedelta(minutes=5), "frontend")
    run = score_soak(_soak_fixture(tmp_path, burst), spec=_soak_spec(), seed=3099, repeat=0)
    assert run.false_alarms == 0


def test_alertmanager_alerts_are_counted_once_per_name_and_service(tmp_path: Path) -> None:
    alerts = [
        _alert(T0 + timedelta(minutes=5), "frontend", "KubePodNotReady"),
        _alert(T0 + timedelta(minutes=9), "frontend", "KubePodNotReady"),  # same alert again
        _alert(T0 + timedelta(minutes=9), "cartservice", "KubePodNotReady"),
        _alert(T0 - timedelta(minutes=5), "frontend", "Before"),  # before the window
    ]
    run = score_soak(_soak_fixture(tmp_path, alerts), spec=_soak_spec(), seed=3099, repeat=0)
    assert run.alertmanager_alerts == 2
    assert run.alertmanager_alerts_by_name == {"KubePodNotReady": 2}


def test_the_summary_pools_every_window(tmp_path: Path) -> None:
    quiet = score_soak(_soak_fixture(tmp_path / "a"), spec=_soak_spec(), seed=3099, repeat=0)
    noisy = score_soak(
        _soak_fixture(tmp_path / "b", _error_burst(T0 + timedelta(minutes=20), "frontend")),
        spec=_soak_spec(),
        seed=3099,
        repeat=0,
    )
    agg = soak_summary([quiet, noisy])["aggregate"]
    assert agg["windows"] == 2 and agg["hours"] == pytest.approx(1.5)
    assert agg["false_alarms_per_hour"] == pytest.approx(noisy.false_alarms / 1.5)


# --- CLI ----------------------------------------------------------------------------------


def _install_soak_fixture(tmp_path: Path) -> None:
    """Put a quiet recording where `--soak` looks for the committed soak scenario."""
    (spec,) = load_set("soak")
    root = tmp_path / "fixtures" / spec.scenario_id
    d = _soak_fixture(root)
    meta = FixtureMeta(spec.scenario_id, spec.seed, 0, T0, spec.duration_s, T0)
    (d / "meta.json").write_text(json.dumps({**meta.as_dict(), "fault_free": True}))


def test_main_soak_writes_soak_json_and_refuses_to_overwrite_it(tmp_path: Path) -> None:
    _install_soak_fixture(tmp_path)
    assert main_mod.main(["--soak"]) == 0
    payload = json.loads((tmp_path / "results" / "phase7" / SOAK_JSON).read_text())
    assert payload["aggregate"]["windows"] == 1
    assert payload["aggregate"]["false_alarms"] == 0
    assert payload["runs"][0]["run_id"].endswith(":soak")
    # The dev/test accuracy tables are not touched.
    assert not (tmp_path / "results" / "phase7" / "summary.json").exists()
    assert main_mod.main(["--soak"]) == 4


def test_main_soak_without_a_recording_writes_nothing(tmp_path: Path) -> None:
    assert main_mod.main(["--soak"]) == 6
    assert not (tmp_path / "results" / "phase7" / SOAK_JSON).exists()


def test_main_soak_live_records_one_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import inframind.evaluation.runner.live as live

    calls: list[tuple[str, int]] = []

    class StubRunner:
        def __init__(self, **_: Any) -> None:
            pass

        def run_scenario(self, spec: ScenarioSpec, *, repeat: int, record_to: Path, **_: Any):
            calls.append((spec.scenario_id, repeat))
            meta = FixtureMeta(spec.scenario_id, spec.seed, repeat, T0, spec.duration_s)
            return live.Recording(record_to, meta, 1, 5)

    monkeypatch.setattr(live, "LiveRunner", StubRunner)
    assert main_mod.main(["--soak", "--live"]) == 0
    assert calls == [("soak-01-fault-free", 0)]
