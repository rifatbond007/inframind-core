# `inframind.detection`

Six statistical detectors that turn raw signals into anomalies (D3: no learning).

## Built (P4)

- `zscore.py` / `ewma.py` — Prometheus metrics, per `(service, metric)`, with noise floors and
  upward-only alerting on resource gauges.
- `error_spike.py` — Loki warning/error lines and Jaeger error spans, as a count spike.
- `latency_regression.py` — Jaeger p95 polls against a rolling median; the breach must persist.
- `pod_replacement.py` — a new pod name for an established service (D29, detector `pod_replaced`).
- `call_error.py` — failing client spans counted against the gRPC callee, with the `caller`
  recorded (D30).
- `freeze.py` — `BaselineFreezeCoordinator`: baselines freeze while an incident is open (D4);
  frozen detectors keep scoring.
- `engine.py` — `DetectionEngine.process(signal) -> list[Anomaly]`; `config.py` — parameters and
  `INFRAMIND_DETECTION_*` overrides; `base.py` — the `Detector` protocol and shared pieces; `anomaly.py` — re-export shim for
  `common.anomaly.Anomaly`.

Procedure and rationale: `docs/standards/05-add-detector.md`. Live gate: `make smoke-detection`.

## Owner

Moneem — ingestion, detection, correlation.
