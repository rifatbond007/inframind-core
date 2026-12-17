"""`scored_candidate`: the one place both rankers turn a bundle into a `Candidate` (D15)."""

from __future__ import annotations

from datetime import timedelta

from inframind.rca.evidence import CandidateBundle, build_evidence, scored_candidate

from .conftest import T0, make_anomaly

WINDOW = (T0, T0 + timedelta(seconds=120))


def test_scored_candidate_carries_the_scores_and_the_bundle_evidence() -> None:
    bundle = CandidateBundle(
        service="paymentservice",
        depth=2,
        anomalies=[make_anomaly("paymentservice"), make_anomaly("paymentservice", score=5.0)],
    )
    candidate = scored_candidate(bundle, window=WINDOW, score=0.8, change_term=0.25, confidence=0.6)
    assert candidate.service == "paymentservice"
    assert candidate.depth == 2
    assert (candidate.score, candidate.change_correlation, candidate.confidence) == (
        0.8,
        0.25,
        0.6,
    )
    assert [e.model_dump(exclude={"id"}) for e in candidate.evidence] == [
        e.model_dump(exclude={"id"}) for e in build_evidence(bundle, window=WINDOW)
    ]
    assert candidate.evidence


def test_scored_candidate_with_no_anomalies_has_no_evidence() -> None:
    bundle = CandidateBundle(service="cartservice", depth=1)
    candidate = scored_candidate(bundle, window=WINDOW, score=0.0, change_term=0.0, confidence=0.0)
    assert candidate.evidence == []
