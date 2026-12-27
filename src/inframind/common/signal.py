"""The canonical `Signal`: every collector maps its backend payload to this before publishing."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .ids import new_ulid
from .logging import get_logger
from .validation import as_aware_utc, json_safe_attrs, reject_epoch

log = get_logger(__name__)

UNKNOWN_SERVICE = "unknown"
#: Longest service name kept. Kubernetes object names stop at 253 characters; anything longer is
#: not a workload, and names come from telemetry any sender can write.
MAX_SERVICE_CHARS = 253
_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# Kubernetes builds the pod-template hash and the 5-character pod suffix from this alphabet
# (no vowels, no 0/1/3), which is what keeps `...-control-plane` from looking like a ReplicaSet.
_K8S_NAME_CHARS = "bcdfghjklmnpqrstvwxz2456789"
_DEPLOYMENT_POD = re.compile(
    rf"^(?P<service>.+)-[{_K8S_NAME_CHARS}]{{6,10}}-[{_K8S_NAME_CHARS}]{{5}}$"
)
_STATEFULSET_POD = re.compile(r"^(?P<service>.+)-\d+$")


class Source(StrEnum):
    """Which collector produced the signal."""

    PROMETHEUS = "prometheus"
    LOKI = "loki"
    JAEGER = "jaeger"
    OTEL = "otel"
    ALERTMANAGER = "alertmanager"


class SignalType(StrEnum):
    """What kind of observation the signal carries."""

    METRIC = "metric"
    LOG = "log"
    TRACE = "trace"
    ALERT = "alert"


class Severity(StrEnum):
    """Coarse classification; the detector refines it into an Anomaly."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


def normalise_service(name: str) -> str:
    """Return the canonical lower-kebab-case service name, or `unknown` if nothing is left.

    Names longer than `MAX_SERVICE_CHARS` are cut, so one sender cannot store megabytes in
    every place a service name is copied to.
    """
    short = name.strip()[:MAX_SERVICE_CHARS].lower()[:MAX_SERVICE_CHARS]
    cleaned = re.sub(r"[^a-z0-9-]", "-", short).strip("-")
    return cleaned or UNKNOWN_SERVICE


def require_known_service(name: str) -> str:
    """Return `normalise_service(name)`; raise `ValueError` if that is `unknown`."""
    service = normalise_service(name)
    if service == UNKNOWN_SERVICE:
        raise ValueError("service must not be empty or unknown")
    return service


def service_from_pod(pod: str) -> str:
    """Return the canonical service name for a pod.

    Strips ReplicaSet (`-<hash>-<suffix>`) and StatefulSet (`-<ordinal>`) suffixes. DaemonSet
    pods (`kindnet-ab12c`) and static pods (`etcd-<node-name>`) cannot be told apart from a
    service name by shape alone, so they are returned whole, normalised.
    """
    for pattern in (_DEPLOYMENT_POD, _STATEFULSET_POD):
        match = pattern.match(pod)
        if match:
            return normalise_service(match["service"])
    return normalise_service(pod)


class Signal(BaseModel):
    """One observation on the bus. `ts` is observation time, never ingestion time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=new_ulid)
    ts: datetime
    source: Source
    type: SignalType
    service: str
    severity: Severity = Severity.INFO
    trace_id: str | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts", mode="before")
    @classmethod
    def _ts_is_datetime_or_iso(cls, v: Any) -> Any:
        return reject_epoch(v, "ts must be a datetime or ISO-8601 string, not an epoch number")

    @field_validator("ts")
    @classmethod
    def _ts_is_aware_utc(cls, v: datetime) -> datetime:
        return as_aware_utc(v, "ts must be timezone-aware (use inframind.common.time.utcnow())")

    @field_validator("service")
    @classmethod
    def _service_canonical(cls, v: str) -> str:
        return normalise_service(v)

    @field_validator("trace_id")
    @classmethod
    def _trace_id_w3c(cls, v: str | None) -> str | None:
        if v is not None and not _TRACE_ID_RE.match(v):
            raise ValueError("trace_id must match ^[0-9a-f]{32}$")
        return v

    @field_validator("attrs")
    @classmethod
    def _attrs_json_only(cls, v: dict[str, Any]) -> dict[str, Any]:
        return json_safe_attrs(v, on_drop=lambda key: log.debug("attr_dropped_not_json", attr=key))

    @property
    def is_routable(self) -> bool:
        """False when the service could not be resolved; the bus drops such signals."""
        return self.service != UNKNOWN_SERVICE
