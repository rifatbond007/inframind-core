"""Correlation: group anomalies into incidents and drive the baseline freeze.

``IncidentTracker`` groups anomalies across services into incidents (time window, fingerprint
deduplication, the open/resolved state machine; standard 06c) and renews the D4 baseline freeze
while one is open. ``CorrelationWorker`` runs the "Detection + Correlation" stage.
"""
