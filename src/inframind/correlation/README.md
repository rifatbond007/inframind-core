# `inframind.correlation`

Groups anomalies into incidents and tracks their lifecycle.

## Built (P4, P4b)

- `tracker.py` — `IncidentTracker`: groups anomalies into incidents (freezing the baselines on
  open), resolves after a quiet cooldown (and unfreezes).
- `window.py` — window grouping: an anomaly joins an open incident with its service, or within
  `window_s` of its last anomaly.
- `fingerprint.py` — the incident fingerprint, fixed at open, for downstream deduplication.
- `state_machine.py` — the `open -> acknowledged -> resolved | expired` lifecycle.
- `config.py` — `CorrelationParams` and `INFRAMIND_CORRELATION_*` overrides
  (`INFRAMIND_CORRELATION_ENABLED=false` is the `no-correlation` ablation).
- `worker.py` — `CorrelationWorker`: `stream:signals` in, detection and tracker, `stream:incidents`
  out. Run with `python -m inframind.correlation.worker`.

## Owner

Moneem — ingestion, detection, correlation.
