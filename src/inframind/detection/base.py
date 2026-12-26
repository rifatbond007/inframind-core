"""Building blocks every detector shares (standard 05 §5.1-5.3)."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Hashable
from datetime import datetime
from typing import Generic, Protocol, TypeVar

from inframind.common.anomaly import Anomaly
from inframind.common.signal import Signal, SignalType, Source

from .config import MetricProfile, profile_for

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")

#: Services (or series) one detector keeps state for. A real cluster has a few dozen; the cap
#: only matters when someone sends telemetry under invented names.
MAX_TRACKED = 5_000


class Tracked(Generic[K, V]):
    """Per-service state with a bound: the least recently used entry is forgotten first."""

    def __init__(self, max_entries: int = MAX_TRACKED) -> None:
        self._max_entries = max_entries
        self._items: OrderedDict[K, V] = OrderedDict()

    def get(self, key: K) -> V | None:
        """The state of `key` (now the most recently used), or None."""
        if key not in self._items:
            return None
        self._items.move_to_end(key)
        return self._items[key]

    def set(self, key: K, value: V) -> None:
        """Store the state of `key`, forgetting the stalest entries over the bound."""
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._max_entries:
            self._items.popitem(last=False)

    def get_or_create(self, key: K, make: Callable[[], V]) -> V:
        """The state of `key`, created with `make` when there is none."""
        value = self.get(key)
        if value is None:
            value = make()
            self.set(key, value)
        return value

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def __len__(self) -> int:
        return len(self._items)


class Detector(Protocol):
    """A long-lived, per-service stateful detector.

    A frozen service keeps being *scored* against its frozen baseline, so a sustained fault
    keeps firing; it just stops *learning* (D4).
    """

    name: str

    def update(self, signal: Signal) -> Anomaly | None:
        """Score one signal; return an anomaly when the detector fires."""

    def freeze(self, service: str, ts: datetime) -> None:
        """Stop updating `service`'s baseline (an incident opened)."""

    def unfreeze(self, service: str) -> None:
        """Resume updating `service`'s baseline."""

    def is_frozen(self, service: str) -> bool:
        """Return whether `service`'s baseline is frozen."""


class FrozenServices:
    """The set of services whose baselines are frozen."""

    def __init__(self) -> None:
        self._frozen: set[str] = set()

    def freeze(self, service: str) -> None:
        """Mark `service` frozen."""
        self._frozen.add(service)

    def unfreeze(self, service: str) -> None:
        """Mark `service` unfrozen; a no-op when it was not frozen."""
        self._frozen.discard(service)

    def is_frozen(self, service: str) -> bool:
        """Return whether `service` is frozen."""
        return service in self._frozen


class FreezeMixin:
    """The D4 `freeze` / `unfreeze` / `is_frozen` trio, backed by the detector's `_frozen` set.

    Freezing only stops a detector *learning*; it keeps scoring (D4, standard 05 §5.7).
    """

    _frozen: FrozenServices

    def freeze(self, service: str, ts: datetime) -> None:
        """Stop learning `service`'s baseline; scoring continues."""
        self._frozen.freeze(service)

    def unfreeze(self, service: str) -> None:
        """Resume learning `service`'s baseline."""
        self._frozen.unfreeze(service)

    def is_frozen(self, service: str) -> bool:
        """Return whether `service`'s baseline is frozen."""
        return self._frozen.is_frozen(service)


class LastSeen:
    """Remembers the newest timestamp per key so a redelivered sample is processed once."""

    def __init__(self) -> None:
        self._last: Tracked[Hashable, datetime] = Tracked()

    def is_new(self, key: Hashable, ts: datetime) -> bool:
        """Return True and remember `ts` when it is newer than the last one for `key`."""
        last = self._last.get(key)
        if last is not None and ts <= last:
            return False
        self._last.set(key, ts)
        return True


def metric_point(signal: Signal) -> tuple[str, float] | None:
    """Return `(metric name, value)` for a Prometheus metric signal, else None."""
    if signal.source is not Source.PROMETHEUS or signal.type is not SignalType.METRIC:
        return None
    metric = signal.attrs.get("metric")
    value = signal.attrs.get("value")
    if not isinstance(metric, str) or isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return metric, float(value)


def effective_std(std: float, mean: float, profile: MetricProfile) -> float:
    """Apply the metric's noise floors so a flat series cannot yield a vanishing divisor."""
    return max(std, profile.abs_floor, profile.rel_floor * abs(mean))


class CounterDeltas:
    """Turns a monotonic counter into per-sample increases.

    The first sample only records itself. A decrease is a reset (the pod was replaced), which
    counts as zero increase, never as a negative one.
    """

    def __init__(self) -> None:
        self._previous: Tracked[Hashable, float] = Tracked()

    def delta(self, key: Hashable, value: float) -> float | None:
        """Return the increase since the last sample for `key`, or None for the first."""
        previous = self._previous.get(key)
        self._previous.set(key, value)
        if previous is None:
            return None
        return max(0.0, value - previous)


def metric_sample(
    signal: Signal, seen: LastSeen, counters: CounterDeltas
) -> tuple[tuple[str, str], str, float] | None:
    """Return `((service, metric), metric, value)` for a new Prometheus sample, else None.

    None for a non-metric signal, a redelivered or older sample of the same series, and the
    first sample of a counter (whose value is the per-sample increase, see `CounterDeltas`).
    """
    point = metric_point(signal)
    if point is None:
        return None
    metric, value = point
    key = (signal.service, metric)
    if not seen.is_new(key, signal.ts):
        return None
    if profile_for(metric).counter:
        delta = counters.delta(key, value)
        if delta is None:
            return None
        value = delta
    return key, metric, value
