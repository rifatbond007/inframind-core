"""Building blocks every detector shares: the idempotence guard and the frozen-service set."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from inframind.detection.base import (
    CounterDeltas,
    FreezeMixin,
    FrozenServices,
    LastSeen,
    metric_sample,
)

from .helpers import jaeger_error, metric_signal

T = datetime(2026, 10, 19, 12, 0, 0, tzinfo=UTC)


def test_last_seen_accepts_only_newer_timestamps_per_key() -> None:
    seen = LastSeen()
    assert seen.is_new(("frontend", "cpu"), T)
    assert not seen.is_new(("frontend", "cpu"), T)
    assert not seen.is_new(("frontend", "cpu"), T - timedelta(seconds=30))
    assert seen.is_new(("frontend", "cpu"), T + timedelta(seconds=30))


def test_last_seen_keys_are_independent() -> None:
    seen = LastSeen()
    assert seen.is_new(("frontend", "cpu"), T)
    assert seen.is_new(("frontend", "memory"), T)
    assert seen.is_new(("cartservice", "cpu"), T)


def test_frozen_services_toggle_per_service() -> None:
    frozen = FrozenServices()
    assert not frozen.is_frozen("frontend")
    frozen.freeze("frontend")
    assert frozen.is_frozen("frontend")
    assert not frozen.is_frozen("cartservice")
    frozen.unfreeze("frontend")
    assert not frozen.is_frozen("frontend")
    frozen.unfreeze("frontend")  # no-op


class _Frozen(FreezeMixin):
    def __init__(self) -> None:
        self._frozen = FrozenServices()


def test_freeze_mixin_freezes_and_unfreezes_per_service() -> None:
    detector = _Frozen()
    detector.freeze("frontend", T)
    assert detector.is_frozen("frontend") and not detector.is_frozen("cartservice")
    detector.unfreeze("frontend")
    assert not detector.is_frozen("frontend")


def test_metric_sample_returns_the_series_key_metric_and_value() -> None:
    sample = metric_sample(metric_signal(0.5, 0), LastSeen(), CounterDeltas())
    assert sample == (("frontend", "cpu_cores"), "cpu_cores", 0.5)


def test_metric_sample_ignores_non_metric_and_redelivered_signals() -> None:
    seen, counters = LastSeen(), CounterDeltas()
    assert metric_sample(jaeger_error(0), seen, counters) is None
    assert metric_sample(metric_signal(0.5, 1), seen, counters) is not None
    assert metric_sample(metric_signal(0.9, 1), seen, counters) is None  # same ts: redelivery
    assert metric_sample(metric_signal(0.9, 0), seen, counters) is None  # older


def test_metric_sample_turns_a_counter_into_per_sample_increases() -> None:
    seen, counters = LastSeen(), CounterDeltas()
    metric = "container_restarts_total"
    assert metric_sample(metric_signal(3, 0, metric=metric), seen, counters) is None  # first
    assert metric_sample(metric_signal(5, 1, metric=metric), seen, counters) == (
        ("frontend", metric),
        metric,
        2.0,
    )
    assert metric_sample(metric_signal(1, 2, metric=metric), seen, counters)[2] == 0.0  # reset
