"""`INFRAMIND_API_USERS` parsing: one token per GitHub username."""

from __future__ import annotations

import pytest

from inframind.common.api_users import load_api_users


def test_parses_users_and_is_empty_when_unset() -> None:
    assert load_api_users({}) == {}
    assert load_api_users({"INFRAMIND_API_USERS": ""}) == {}
    env = {"INFRAMIND_API_USERS": "rifatbond007:abc, moneem-07:d:e"}
    assert load_api_users(env) == {"rifatbond007": "abc", "moneem-07": "d:e"}


@pytest.mark.parametrize(
    "value",
    [
        "rifatbond007",
        "rifatbond007:",
        ":s3cret-token",
        "Rifat Bond:s3cret-token",
        "-rifat:s3cret-token",
        "a" * 40 + ":s3cret-token",
        "inframind-pipeline:s3cret-token",
        "rifatbond007:s3cret-token,rifatbond007:other",
    ],
)
def test_rejects_a_bad_entry_without_printing_the_token(value: str) -> None:
    with pytest.raises(ValueError, match="INFRAMIND_API_USERS") as e:
        load_api_users({"INFRAMIND_API_USERS": value})
    assert "s3cret-token" not in str(e.value)
