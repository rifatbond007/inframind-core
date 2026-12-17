"""`load_eval_params`: env overrides for the evaluation harness."""

from __future__ import annotations

import pytest

from inframind.evaluation.config import load_eval_params


def test_an_explicit_empty_env_ignores_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Like every other loader, an explicit mapping is the whole environment."""
    monkeypatch.setenv("INFRAMIND_EVAL_SEED", "7")
    assert load_eval_params({}).seed_override is None


def test_the_seed_override_is_read_from_the_given_env() -> None:
    assert load_eval_params({"INFRAMIND_EVAL_SEED": "7"}).seed_override == 7


def test_no_seed_override_by_default() -> None:
    assert load_eval_params({"INFRAMIND_EVAL_SEED": " "}).seed_override is None
