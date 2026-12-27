"""`load_rca_params`: env overrides for the RCA ranker (standard 06, 14.7)."""

from __future__ import annotations

import pytest

from inframind.rca.config import load_rca_params


def test_change_pre_window_defaults_to_thirty_minutes() -> None:
    assert load_rca_params({}).change_correlation_pre_window_s == 1800.0


def test_change_pre_window_reads_the_documented_env_var() -> None:
    """Standard 14.7 names the unprefixed `CHANGE_CORRELATION_PRE_WINDOW_S`."""
    params = load_rca_params({"CHANGE_CORRELATION_PRE_WINDOW_S": "3600"})
    assert params.change_correlation_pre_window_s == 3600.0


def test_change_pre_window_rejects_a_non_number() -> None:
    with pytest.raises(ValueError, match="CHANGE_CORRELATION_PRE_WINDOW_S"):
        load_rca_params({"CHANGE_CORRELATION_PRE_WINDOW_S": "half an hour"})


def test_the_prefixed_pre_window_name_is_not_read() -> None:
    """Only the unprefixed `CHANGE_CORRELATION_PRE_WINDOW_S` is the contract (standard 14.7)."""
    params = load_rca_params({"INFRAMIND_RCA_CHANGE_CORRELATION_PRE_WINDOW_S": "not-a-number"})
    assert params.change_correlation_pre_window_s == 1800.0
