"""DetectionEngine: runs every detector over each signal and keeps the freeze leases honest.

`process` is the single entry point of the detection stage: it first releases freeze leases
that expired by the signal's own timestamp, then lets each detector score the signal. Each
detector ignores the signals it does not model, so routing is just iteration in a fixed order
(`zscore`, `ewma`, `error_spike`, `latency_regression`), which keeps replays deterministic (D6).

Two checks run first, because a span carries whatever service name and time its sender chose:

* once Prometheus has reported any pods, a trace signal counts only for a service that has one
  (`INFRAMIND_DETECTION_KNOWN_WORKLOADS_ONLY=false` turns this off, for an application whose
  OpenTelemetry service names differ from its workload names);
* a log line or span more than `MAX_EVENT_LAG_S` older than the newest signal is ignored, so
  back-dated events cannot train a baseline or open an incident that is over already.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from datetime import datetime

from inframind.common.anomaly import Anomaly
from inframind.common.logging import get_logger
from inframind.common.signal import Signal, Source
from inframind.metrics import record_anomaly as metrics_record_anomaly

from .base import Detector, Tracked
from .call_error import CallErrorDetector
from .config import (
    ErrorSpikeParams,
    EwmaParams,
    LatencyParams,
    PodReplacementParams,
    ZScoreParams,
    freeze_window_s,
    load_params,
)
from .error_spike import ErrorSpikeDetector
from .ewma import EwmaDetector
from .freeze import BaselineFreezeCoordinator
from .latency_regression import LatencyRegressionDetector
from .pod_replacement import PodReplacementDetector, pod_of
from .zscore import ZScoreDetector

log = get_logger(__name__)

KNOWN_WORKLOADS_ENV = "INFRAMIND_DETECTION_KNOWN_WORKLOADS_ONLY"
#: The collectors deliver within about two minutes; an hour also covers one catching up.
MAX_EVENT_LAG_S = 3600.0


class DetectionEngine:
    """The six detectors plus the coordinator that freezes their baselines."""

    def __init__(
        self,
        detectors: Sequence[Detector],
        coordinator: BaselineFreezeCoordinator,
        *,
        known_workloads_only: bool = True,
    ) -> None:
        self._detectors = list(detectors)
        self._coordinator = coordinator
        self._known_workloads_only = known_workloads_only
        self._workloads: Tracked[str, bool] = Tracked()
        self._refused: Tracked[str, bool] = Tracked()
        self._newest: datetime | None = None

    @classmethod
    def default(cls, env: Mapping[str, str] | None = None) -> DetectionEngine:
        """Build the standard engine; `INFRAMIND_DETECTION_*` and `BASELINE_FREEZE_WINDOW` apply."""
        detectors: list[Detector] = [
            ZScoreDetector(load_params(ZScoreParams, "zscore", env)),
            EwmaDetector(load_params(EwmaParams, "ewma", env)),
            ErrorSpikeDetector(load_params(ErrorSpikeParams, "error_spike", env)),
            LatencyRegressionDetector(load_params(LatencyParams, "latency_regression", env)),
            PodReplacementDetector(load_params(PodReplacementParams, "pod_replaced", env)),
            CallErrorDetector(load_params(ErrorSpikeParams, "call_error", env)),
        ]
        source = os.environ if env is None else env
        return cls(
            detectors,
            BaselineFreezeCoordinator(detectors, freeze_window_s(env)),
            known_workloads_only=source.get(KNOWN_WORKLOADS_ENV, "true").strip().lower()
            not in ("false", "0", "no"),
        )

    @property
    def coordinator(self) -> BaselineFreezeCoordinator:
        """The freeze coordinator the incident tracker drives."""
        return self._coordinator

    @property
    def detectors(self) -> tuple[Detector, ...]:
        """The detectors, in evaluation order."""
        return tuple(self._detectors)

    def process(self, signal: Signal) -> list[Anomaly]:
        """Release expired leases, then return the anomalies every detector reports."""
        if not self._accepts(signal):
            return []
        self._coordinator.expire(signal.ts)
        found = (detector.update(signal) for detector in self._detectors)
        anomalies = [anomaly for anomaly in found if anomaly is not None]
        for anomaly in anomalies:
            metrics_record_anomaly(anomaly.detector)
        return anomalies

    def _accepts(self, signal: Signal) -> bool:
        """False for a signal the detectors must not see (module docstring)."""
        if pod_of(signal) is not None:
            self._workloads.set(signal.service, True)
        is_event = signal.source in (Source.JAEGER, Source.LOKI)
        if (
            is_event
            and self._newest is not None
            and (self._newest - signal.ts).total_seconds() > MAX_EVENT_LAG_S
        ):
            log.debug("signal_ignored_stale", service=signal.service, signal_id=signal.id)
            return False
        if self._newest is None or signal.ts > self._newest:
            self._newest = signal.ts
        if (
            self._known_workloads_only
            and signal.source is Source.JAEGER
            and len(self._workloads)
            and signal.service not in self._workloads
        ):
            if signal.service not in self._refused:
                self._refused.set(signal.service, True)
                log.warning("trace_service_not_a_known_workload", service=signal.service)
            return False
        return True
