"""Ablation tests (standard 10.8), including the D1 invariant."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from inframind.common.anomaly import Anomaly
from inframind.common.graph_update import GraphUpdate
from inframind.common.signal import Severity
from inframind.correlation.config import CorrelationParams
from inframind.evaluation.ablations import (
    ABLATION_NAMES,
    correlation_params_for,
    is_no_llm,
    params_for,
    rank_with_ablation,
)
from inframind.rca.config import RCAParams
from inframind.rca.graph import ServiceGraph


def _graph() -> ServiceGraph:
    """A small warm graph: front-end -> cartservice -> productcatalogservice."""
    graph = ServiceGraph(seed_path=None)
    base = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
    for _i in range(5):
        graph.apply_update(
            GraphUpdate(
                caller="front-end",
                callee="cartservice",
                latency_ms=100.0,
                observed_at=base,
            )
        )
        graph.apply_update(
            GraphUpdate(
                caller="cartservice",
                callee="productcatalogservice",
                latency_ms=200.0,
                observed_at=base,
            )
        )
    return graph


def _anomalies() -> list[Anomaly]:
    """Anomalies on the deepest callee — the actual root cause."""
    return [
        Anomaly(
            ts=datetime(2026, 10, 21, 12, 0, 30, tzinfo=UTC),
            detector="error_spike",
            service="productcatalogservice",
            signal_id="01HFX000000000000000000001",
            score=9.0,
            severity=Severity.CRITICAL,
        ),
        Anomaly(
            ts=datetime(2026, 10, 21, 12, 0, 32, tzinfo=UTC),
            detector="error_spike",
            service="cartservice",
            signal_id="01HFX000000000000000000002",
            score=3.0,
            severity=Severity.WARNING,
        ),
    ]


def _window() -> tuple[datetime, datetime]:
    return (
        datetime(2026, 10, 21, 12, 0, 30, tzinfo=UTC),
        datetime(2026, 10, 21, 12, 3, 30, tzinfo=UTC),
    )


def test_ablations_are_the_four_locked_names() -> None:
    """The four ablation names are pinned by standard 10.8."""
    assert ABLATION_NAMES == (
        "no-correlation",
        "no-rca",
        "no-llm",
        "no-change-correlation",
    )


def test_params_for_is_a_noop_for_no_llm_and_no_rca() -> None:
    """`no-llm` and `no-rca` do not change the RCA params themselves."""
    rca = RCAParams()
    assert params_for("no-llm", rca=rca) is rca
    assert params_for("no-rca", rca=rca) is rca
    assert params_for("no-correlation", rca=rca) is rca


def test_no_change_correlation_zeroes_only_that_term() -> None:
    """`no-change-correlation` sets `w_change_correlation` to 0 and nothing else."""
    rca = RCAParams()
    ablated = params_for("no-change-correlation", rca=rca)
    assert ablated.w_change_correlation == 0.0
    assert ablated.w_anomaly_severity == rca.w_anomaly_severity
    assert ablated.w_earliest_onset == rca.w_earliest_onset
    assert ablated.w_downstream_depth == rca.w_downstream_depth


def test_params_for_rejects_unknown_ablation() -> None:
    """An unknown ablation name is a ValueError, not a silent passthrough."""
    with pytest.raises(ValueError, match="unknown ablation"):
        params_for("no-such-thing", rca=RCAParams())


def test_correlation_params_for_disables_grouping() -> None:
    """`no-correlation` sets `CorrelationParams.enabled = False`."""
    base = CorrelationParams()
    off = correlation_params_for("no-correlation", base=base)
    assert off.enabled is False
    assert correlation_params_for("no-llm", base=base) is base


def test_no_rca_still_returns_a_ranking() -> None:
    """With the graph term removed, the ranker still ranks by anomaly severity."""
    candidates = rank_with_ablation(
        "no-rca",
        incident_id="test",
        symptoms=["front-end"],
        anomalies=_anomalies(),
        graph=_graph(),
        window=_window(),
        rca=RCAParams(),
    )
    assert candidates
    assert all(isinstance(c.service, str) for c in candidates)


def test_no_llm_produces_an_identical_ranking_to_the_full_ranker() -> None:
    """D1: removing the LLM cannot change the ranking.

    `no-llm` never reaches the ranker, so the two rankings must match service-for-service
    and score-for-score. A mismatch here means model output leaked into a decision.
    """
    full = rank_with_ablation(
        "no-change-correlation",  # any name that leaves params untouched works; use no-llm below
        incident_id="test",
        symptoms=["front-end"],
        anomalies=_anomalies(),
        graph=_graph(),
        window=_window(),
        rca=RCAParams(),
    )
    without_llm = rank_with_ablation(
        "no-llm",
        incident_id="test",
        symptoms=["front-end"],
        anomalies=_anomalies(),
        graph=_graph(),
        window=_window(),
        rca=RCAParams(),
    )
    assert [c.service for c in full] == [c.service for c in without_llm]
    assert [c.score for c in full] == [c.score for c in without_llm]


def test_is_no_llm() -> None:
    """`is_no_llm` recognises only the one ablation."""
    assert is_no_llm("no-llm") is True
    assert is_no_llm("no-rca") is False


def test_no_change_correlation_changes_nothing_without_change_events() -> None:
    """With no change events in the window, the ablation is a no-op on the output."""
    graph = _graph()
    anomalies = _anomalies()
    window = _window()
    full = rank_with_ablation(
        "no-llm",
        incident_id="t",
        symptoms=["front-end"],
        anomalies=anomalies,
        graph=graph,
        window=window,
        rca=RCAParams(),
    )
    ablated = rank_with_ablation(
        "no-change-correlation",
        incident_id="t",
        symptoms=["front-end"],
        anomalies=anomalies,
        graph=graph,
        window=window,
        rca=RCAParams(),
    )
    assert [c.service for c in full] == [c.service for c in ablated]


# --- the runner (`--ablation`) -----------------------------------------------------------


def _install_synthetic_fixture(repo_paths: tuple[Path, Path], tmp_path: Path) -> str:
    """Copy the hand-written dev-01 fixture to where the runner looks for it."""
    import shutil

    sid = "dev-podchaos-01-cartservice-pod-kill"
    _scenarios, corpus = repo_paths
    shutil.copytree(corpus / sid, tmp_path / "fixtures" / sid)
    return sid


def _rows(tmp_path: Path) -> list[dict[str, str]]:
    import csv

    out: list[dict[str, str]] = []
    for path in sorted((tmp_path / "results" / "phase7").glob("dev_*.csv")):
        out.extend(csv.DictReader(path.open()))
    return out


def test_main_ablation_writes_one_row_per_ablation_and_repeat(
    repo_paths: tuple[Path, Path], tmp_path: Path
) -> None:
    """`--ablation` adds the four locked ablation rows next to the infra row."""
    from inframind.evaluation.runner import main as main_mod

    sid = _install_synthetic_fixture(repo_paths, tmp_path)
    argv = ["--set", "dev", "--ablation", "--allow-blocked", "--no-baselines", "--scenario", sid]
    assert main_mod.main(argv) == 0

    rows = _rows(tmp_path)
    by_method = {r["method"]: r for r in rows}
    assert set(by_method) == {"infra", *ABLATION_NAMES}
    assert {by_method[n]["method_kind"] for n in ABLATION_NAMES} == {"ablation"}
    assert by_method["no-rca"]["run_id"] == f"{sid}@1001r0:no-rca"
    # D1: the no-llm row decides exactly what infra decided.
    for key in ("detected", "predicted_root_cause", "rank", "top1_correct"):
        assert by_method["no-llm"][key] == by_method["infra"][key]


def test_main_without_ablation_writes_no_ablation_rows(
    repo_paths: tuple[Path, Path], tmp_path: Path
) -> None:
    from inframind.evaluation.runner import main as main_mod

    sid = _install_synthetic_fixture(repo_paths, tmp_path)
    assert (
        main_mod.main(["--set", "dev", "--allow-blocked", "--no-baselines", "--scenario", sid]) == 0
    )
    assert {r["method"] for r in _rows(tmp_path)} == {"infra"}


def test_a_no_llm_row_that_differs_from_infra_fails_the_run(
    repo_paths: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If model output ever leaked into ranking, the run stops (exit 7) and writes nothing."""
    import dataclasses

    from inframind.evaluation.runner import main as main_mod

    real = main_mod.replay_run

    def leaky(*args: Any, **kwargs: Any):
        row = real(*args, **kwargs)
        if kwargs["method"] == "no-llm":
            return dataclasses.replace(row, predicted_root_cause="leaked", rank=0)
        return row

    monkeypatch.setattr(main_mod, "replay_run", leaky)
    sid = _install_synthetic_fixture(repo_paths, tmp_path)
    argv = ["--set", "dev", "--ablation", "--allow-blocked", "--no-baselines", "--scenario", sid]
    assert main_mod.main(argv) == 7
    assert not (tmp_path / "results" / "phase7" / "summary.json").exists()


def test_ranker_params_for_no_rca_strips_the_graph_term() -> None:
    from inframind.evaluation.ablations import ranker_params_for

    rca = RCAParams()
    stripped = ranker_params_for("no-rca", rca=rca)
    assert stripped.w_downstream_depth == 0.0 and stripped.low_confidence_multiplier == 1.0
    assert ranker_params_for("no-llm", rca=rca) is rca
