"""The API's users: `INFRAMIND_API_USERS=<github_username>:<token>[,<username>:<token>...]`.

One token per person, so the name written to the audit log is the one that authenticated
(D25) and not whatever the caller typed. It lives in `common/` because two layers read it: the
API checks the credentials, and the evaluation recorder sends them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

ENV_KEY = "INFRAMIND_API_USERS"

#: GitHub's username form: alphanumeric and single inner hyphens, at most 39 characters.
_USERNAME = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}")
#: Written to `audit_log.actor` by the pipeline itself, so no person may hold it.
_RESERVED = frozenset({"inframind-pipeline"})


def load_api_users(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return `{username: token}` from `INFRAMIND_API_USERS`; empty when it is unset.

    Raises:
        ValueError: an entry is malformed. The message never contains a token.
    """
    source = os.environ if env is None else env
    users: dict[str, str] = {}
    entries = [e.strip() for e in source.get(ENV_KEY, "").split(",") if e.strip()]
    for position, entry in enumerate(entries, start=1):
        name, _, token = entry.partition(":")
        if len(name) > 39 or not _USERNAME.fullmatch(name) or not token:
            raise ValueError(f"{ENV_KEY} entry {position} is not <github_username>:<token>")
        if name.lower() in _RESERVED or name in users:
            raise ValueError(f"{ENV_KEY} entry {position}: the username is reserved or repeated")
        users[name] = token
    return users


__all__ = ["ENV_KEY", "load_api_users"]
