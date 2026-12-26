"""Field checks shared by the wire models (`Signal`, `Anomaly`, `Incident`, `GraphUpdate`, ...).

Each model keeps its own `field_validator` (so the error names the field) and delegates the
rule to one of these helpers, so every timestamp and attrs dict is checked the same way.
"""

from __future__ import annotations

import json
import math
import re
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


_SCALARS = (bool, type(None))

#: Longest string kept inside `attrs`; the collectors cut their own free text well below this.
MAX_ATTR_CHARS = 4000

#: Characters no store downstream accepts: NUL (Postgres text and jsonb refuse it), the other
#: C0 controls except tab/newline/return, DEL, and lone surrogates (not encodable as UTF-8).
_UNSTORABLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


def clean_text(text: str) -> str:
    """Return `text` with every character that cannot be stored replaced by U+FFFD."""
    return _UNSTORABLE.sub("\ufffd", text)


def clean_json(value: Any) -> Any:
    """Return a JSON value with `clean_text` applied to every string and key inside it."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {
            clean_text(key) if isinstance(key, str) else key: clean_json(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [clean_json(item) for item in value]
    return value


def _clip(value: Any) -> Any:
    """Cut every string inside a JSON value to `MAX_ATTR_CHARS`."""
    if isinstance(value, str):
        return value[:MAX_ATTR_CHARS]
    if isinstance(value, dict):
        return {key: _clip(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_clip(item) for item in value]
    return value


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

    Strings are made storable (`clean_text`) and cut to `MAX_ATTR_CHARS`, because attrs carry
    text written by whoever sends the telemetry.

    `on_drop` is called with the key of each value that is dropped.
    """
    kept: dict[str, Any] = {}
    for raw_key, value in attrs.items():
        key = clean_text(str(raw_key))
        if type(value) is str:
            kept[key] = clean_text(value[:MAX_ATTR_CHARS])
            continue
        if _is_json_scalar(value):
            kept[key] = value
            continue
        try:
            json.dumps(value, allow_nan=False)
            kept[key] = clean_json(_clip(value))
        except (TypeError, ValueError, RecursionError):
            if on_drop is not None:
                on_drop(key)
    return kept
