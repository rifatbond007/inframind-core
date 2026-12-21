"""Field checks shared by the wire models (`Signal`, `Anomaly`, `Incident`, `GraphUpdate`, ...).

Each model keeps its own `field_validator` (so the error names the field) and delegates the
rule to one of these helpers, so every timestamp and attrs dict is checked the same way.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any


def reject_epoch(value: Any, message: str) -> Any:
    """Return `value` unchanged unless it is an epoch number (`bool` included), then raise."""
    if isinstance(value, int | float):  # bool is an int subclass
        raise ValueError(message)
    return value


def as_aware_utc(value: datetime, message: str) -> datetime:
    """Return `value` converted to UTC; raise `message` if it carries no timezone."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(message)
    return value.astimezone(UTC)


_SCALARS = (str, bool, type(None))

#: Ints up to this many bits print in well under Python's 4300-digit `int` -> `str` limit
#: (10_000 bits is about 3011 digits); longer ones take the slow path, which drops them.
_MAX_FAST_INT_BITS = 10_000


def _is_json_scalar(value: Any) -> bool:
    """True for values `json.dumps(allow_nan=False)` always accepts, without serialising them.

    Exact types only: a subclass (an enum, a numpy scalar) takes the slow, exact path.
    """
    kind = type(value)
    if kind is int:
        return bool(value.bit_length() <= _MAX_FAST_INT_BITS)
    return kind in _SCALARS or (kind is float and math.isfinite(value))


def json_safe_attrs(
    attrs: dict[str, Any], on_drop: Callable[[str], None] | None = None
) -> dict[str, Any]:
    """Keep only attrs whose value is strict JSON (no NaN/inf); keys become strings.

    `on_drop` is called with the key of each value that is dropped.
    """
    kept: dict[str, Any] = {}
    for key, value in attrs.items():
        if _is_json_scalar(value):
            kept[str(key)] = value
            continue
        try:
            json.dumps(value, allow_nan=False)
        except (TypeError, ValueError):
            if on_drop is not None:
                on_drop(str(key))
            continue
        kept[str(key)] = value
    return kept
