"""The fault-free soak window (D6): false alarms per hour.

A soak fixture is recorded like any other (`runner/live.py`) but nothing is injected: its
`meta.json` `onset_ts` is the start of the window and `window_s` its length. Scoring replays
the recorded signals through the **live** detection + correlation defaults
(`detect_incidents` with `CorrelationParams()`), not the fault replay's widened correlation
window: a 45-minute grouping window would merge separate false alarms into one incident and
undercount them.

Every distinct incident that **opens inside the window** is a false alarm. Incidents that
open during the baseline before it are not counted: the replay's detectors start cold there,
exactly as on every fault fixture. The raw Alertmanager baseline (D7) is reported next to it
as the distinct alerts (`alertname`, `service`) that fired in the same window.

Results go to `<results_dir>/soak.json`, never into the dev/test accuracy tables.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from inframind.common.signal import Source
from inframind.common.time import utcnow
from inframind.correlation.config import CorrelationParams

from .runner.replay import (
    META_JSON,
    detect_incidents,
    make_run_id,
    replay_signals,
    signals_file,
)
from .schema import FixtureMeta, ScenarioSpec

#: The method name soak rows and runs are reported under.
SOAK_METHOD = "soak"

#: The file the soak result is written to, inside the results directory.
SOAK_JSON = "soak.json"


@dataclass(frozen=True, slots=True)
class FalseAlarm:
    """One incident InfraMind opened inside the fault-free window."""

    incident_id: str
    opened_at: str
    services: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SoakRun:
    """One scored soak fixture."""

    scenario_id: str
    repeat: int
    run_id: str
    fixture_dir: str
    window_start: str
    window_end: str
    hours: float
    false_alarms: int
    false_alarms_per_hour: float
    false_alarms_by_service: dict[str, int]
    incidents: tuple[FalseAlarm, ...]
    #: D7 raw Alertmanager: distinct (alertname, service) that fired in the same window.
    alertmanager_alerts: int
    alertmanager_alerts_by_name: dict[str, int] = field(default_factory=dict)


def score_soak(
    fixture_dir: Path,
    *,
    spec: ScenarioSpec,
    seed: int,
    repeat: int,
    correlation_params: CorrelationParams | None = None,
) -> SoakRun:
    """Replay one soak fixture and count the false alarms inside its window.

    Raises:
        ValueError: the fixture has no `meta.json` (its window would be unknown).
    """
    meta_path = fixture_dir / META_JSON
    if not meta_path.exists():
        raise ValueError(f"{fixture_dir}: a soak fixture needs meta.json for its window")
    meta = FixtureMeta.from_json(meta_path)
    start = meta.onset_ts
    end = start + timedelta(seconds=meta.window_s)

    signals = replay_signals(signals_file(fixture_dir))
    revisions = detect_incidents(signals, correlation_params or CorrelationParams())
    first: dict[str, Any] = {}
    for incident in revisions:
        first.setdefault(incident.id, incident)
    alarms = sorted(
        (
            FalseAlarm(
                incident_id=i.id,
                opened_at=i.opened_at.isoformat(),
                services=tuple(sorted(i.services)),
            )
            for i in first.values()
            if start <= i.opened_at <= end
        ),
        key=lambda a: (a.opened_at, a.incident_id),
    )
    by_service: Counter[str] = Counter(s for a in alarms for s in a.services)

    alerts = {
        (str(s.attrs.get("alertname", "")), s.service)
        for s in signals
        if s.source is Source.ALERTMANAGER and start <= s.ts <= end
    }
    alerts_by_name: Counter[str] = Counter(name for name, _ in alerts)

    hours = meta.window_s / 3600.0
    return SoakRun(
        scenario_id=spec.scenario_id,
        repeat=repeat,
        run_id=make_run_id(spec=spec, seed=seed, repeat=repeat, method=SOAK_METHOD),
        fixture_dir=str(fixture_dir),
        window_start=start.isoformat(),
        window_end=end.isoformat(),
        hours=hours,
        false_alarms=len(alarms),
        false_alarms_per_hour=len(alarms) / hours if hours else 0.0,
        false_alarms_by_service=dict(sorted(by_service.items())),
        incidents=tuple(alarms),
        alertmanager_alerts=len(alerts),
        alertmanager_alerts_by_name=dict(sorted(alerts_by_name.items())),
    )


def soak_summary(
    runs: Sequence[SoakRun], *, generated_at: datetime | None = None
) -> dict[str, Any]:
    """The `soak.json` payload: the pooled rate over every window, plus each run."""
    hours = sum(r.hours for r in runs)
    alarms = sum(r.false_alarms for r in runs)
    alerts = sum(r.alertmanager_alerts for r in runs)
    return {
        "generated_at": (generated_at or utcnow()).isoformat(),
        "method": SOAK_METHOD,
        "aggregate": {
            "windows": len(runs),
            "hours": hours,
            "false_alarms": alarms,
            "false_alarms_per_hour": alarms / hours if hours else None,
            "alertmanager_alerts": alerts,
            "alertmanager_alerts_per_hour": alerts / hours if hours else None,
        },
        "runs": [asdict(r) for r in runs],
    }


def write_soak(
    runs: Sequence[SoakRun], results_dir: Path, *, allow_overwrite: bool = False
) -> Path:
    """Write `soak.json` under `results_dir`; refuse to replace one unless allowed.

    Raises:
        FileExistsError: `soak.json` exists and `allow_overwrite` is False.
        ValueError: `runs` is empty (no fixture was scored; never write an empty rate).
    """
    if not runs:
        raise ValueError("no soak fixture was scored; record one with `make eval-live-soak`")
    path = results_dir / SOAK_JSON
    if path.exists() and not allow_overwrite:
        raise FileExistsError(
            f"{path} already exists; set INFRAMIND_EVAL_ALLOW_OVERWRITE=1 to replace"
        )
    results_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(soak_summary(runs), indent=2) + "\n")
    return path


__all__ = [
    "SOAK_JSON",
    "SOAK_METHOD",
    "FalseAlarm",
    "SoakRun",
    "score_soak",
    "soak_summary",
    "write_soak",
]
