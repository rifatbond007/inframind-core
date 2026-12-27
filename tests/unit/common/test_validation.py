"""Shared wire-model field checks (`common/validation.py`)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from enum import Enum

import pytest

from inframind.common.validation import as_aware_utc, json_safe_attrs, reject_epoch


@pytest.mark.parametrize("value", [0, 1.5, True])
def test_reject_epoch_refuses_numbers_including_bool(value: object) -> None:
    with pytest.raises(ValueError, match="no epochs"):
        reject_epoch(value, "no epochs")


def test_reject_epoch_passes_strings_and_datetimes_through() -> None:
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    assert reject_epoch(ts, "x") is ts
    assert reject_epoch("2026-01-01T00:00:00Z", "x") == "2026-01-01T00:00:00Z"


def test_as_aware_utc_converts_to_utc() -> None:
    local = datetime(2026, 1, 1, 6, tzinfo=timezone(timedelta(hours=6)))
    assert as_aware_utc(local, "x") == datetime(2026, 1, 1, tzinfo=UTC)
    assert as_aware_utc(local, "x").tzinfo is UTC


def test_as_aware_utc_refuses_a_naive_datetime() -> None:
    with pytest.raises(ValueError, match="needs a zone"):
        as_aware_utc(datetime(2026, 1, 1), "needs a zone")


class _Colour(Enum):
    RED = "red"


def test_json_safe_attrs_keeps_json_and_drops_the_rest() -> None:
    dropped: list[str] = []
    attrs = {
        "s": "x",
        "i": 3,
        "b": False,
        "n": None,
        "f": 1.5,
        "nested": {"a": [1, 2]},
        "nan": math.nan,
        "inf": math.inf,
        "obj": object(),
        "enum": _Colour.RED,
        7: "int key",
    }
    kept = json_safe_attrs(attrs, on_drop=dropped.append)

    assert kept == {
        "s": "x",
        "i": 3,
        "b": False,
        "n": None,
        "f": 1.5,
        "nested": {"a": [1, 2]},
        "7": "int key",
    }
    assert dropped == ["nan", "inf", "obj", "enum"]


def test_json_safe_attrs_drops_nan_inside_a_container() -> None:
    assert json_safe_attrs({"xs": [1.0, math.nan]}) == {}


def test_an_int_too_long_for_json_is_dropped_like_any_unserialisable_value() -> None:
    """Python refuses to print an int over 4300 digits, so JSON (the bus, JSONB) cannot carry it."""
    dropped: list[str] = []
    assert json_safe_attrs({"big": 10**5000, "ok": 7}, on_drop=dropped.append) == {"ok": 7}
    assert dropped == ["big"]
