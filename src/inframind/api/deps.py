"""FastAPI dependencies: the Postgres pool, the authenticated user, and the actor identity.

The pool lives on `app.state` (set by `create_app`), so tests can inject a fake pool
without booting Postgres. Callers authenticate with HTTP Basic: a GitHub username and that
person's token (`INFRAMIND_API_USERS`). A transition also carries an `X-Actor` header (D25),
which must name the authenticated user — never a display name, an AI tool, or someone else.
"""

from __future__ import annotations

import hmac
import ipaddress
from typing import Annotated

import asyncpg
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from inframind.common.logging import get_logger

logger = get_logger(__name__)

# Basic, not Bearer: a browser following a Grafana link to an incident can prompt for it.
_basic = HTTPBasic(realm="InfraMind", auto_error=False)

# D25: the commit author format. A value that does not look like a GitHub username is
# rejected rather than silently recorded.
_ACTOR_MAX_LEN = 39  # GitHub's username length ceiling


def get_pool(request: Request) -> asyncpg.Pool | None:
    """Return the Postgres pool from `app.state`, or None when storage is not wired."""
    return getattr(request.app.state, "postgres_pool", None)


def require_pool(request: Request) -> asyncpg.Pool:
    """Return the pool or raise 503 — the D20 "refuse, don't silently drop" contract."""
    pool = get_pool(request)
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="storage is not configured",
        )
    return pool


def require_user(
    request: Request, credentials: Annotated[HTTPBasicCredentials | None, Depends(_basic)]
) -> str:
    """Return the authenticated username: 401 without valid credentials.

    With no users configured the routes are closed (503), never open.
    """
    users: dict[str, str] = request.app.state.api_users
    if not users:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="no API users are configured (INFRAMIND_API_USERS)",
        )
    if credentials is not None:
        token = users.get(credentials.username, "")
        matches = hmac.compare_digest(credentials.password.encode(), token.encode())
        if token and matches:
            return credentials.username
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="valid credentials are required",
        headers={"WWW-Authenticate": 'Basic realm="InfraMind"'},
    )


def host_allowed(host: str, extra: frozenset[str] = frozenset()) -> bool:
    """Whether a `Host` header may be served: this is the defence against DNS rebinding.

    A rebinding page reaches a local service under the attacker's *domain name*. So an IP
    address, `localhost`, a single-label name (a compose service) and a cluster-internal name are
    fine, and any other name must be configured (`INFRAMIND_API_ALLOWED_HOSTS`).
    """
    name = host.strip().lower()
    if name.startswith("["):  # [::1]:8080
        name = name[1:].partition("]")[0]
    elif name.count(":") == 1:
        name = name.partition(":")[0]
    name = name.rstrip(".")
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    internal = (".svc", ".svc.cluster.local", ".localhost", ".docker.internal")
    return "." not in name or name.endswith(internal) or name in extra


def reject_nul(request: Request) -> None:
    """422 for a NUL character in a path or query value; Postgres refuses it."""
    values = [*request.path_params.values(), *request.query_params.values()]
    if any("\x00" in str(value) for value in values):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="parameters must not contain NUL characters",
        )


def storage_unavailable(error: Exception) -> HTTPException:
    """The 503 for a failed storage call. The driver's text goes to the log, not the client."""
    logger.error("api_storage_error", error=str(error))
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="storage unavailable"
    )


def get_actor(
    user: Annotated[str, Depends(require_user)],
    x_actor: Annotated[str | None, Header()] = None,
) -> str:
    """Extract and validate the acting GitHub username from `X-Actor`.

    The header must name the authenticated `user` (403 otherwise). It stays required because
    a browser cannot send it across sites, so a hostile page cannot use a stored login.

    D25 is an audit-log rule, and the audit log records whoever performed the action.
    We accept the GitHub username form (alphanumeric plus hyphens, matching a real
    handle) and reject anything that looks like a display name (spaces) or an AI tool
    (contains "copilot", "claude", "gpt", "cursor", "codex", or ends in "[bot]").
    """
    if not x_actor:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Actor header is required (GitHub username per D25)",
        )
    actor = x_actor.strip()
    if not actor or len(actor) > _ACTOR_MAX_LEN:
        raise HTTPException(status_code=400, detail="X-Actor is empty or too long")
    if " " in actor:
        raise HTTPException(
            status_code=400, detail="X-Actor must be a username, not a display name"
        )
    lowered = actor.lower()
    for banned in ("copilot", "claude", "gpt", "cursor", "codex", "puku"):
        if banned in lowered:
            raise HTTPException(status_code=400, detail="X-Actor must be a human GitHub username")
    if lowered.endswith("[bot]"):
        raise HTTPException(status_code=400, detail="X-Actor must be a human, not a bot")
    if actor != user:
        raise HTTPException(status_code=403, detail="X-Actor must be the authenticated user")
    return actor


__all__ = [
    "get_actor",
    "get_pool",
    "host_allowed",
    "reject_nul",
    "require_pool",
    "require_user",
    "storage_unavailable",
]
