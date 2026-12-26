"""The `/incidents` routes — the read and transition surface (surface-map).

State transitions are **explicit** and there is no PATCH or DELETE: `POST /ack` and
`POST /resolve` are the only ways an incident moves, each writing an audit row with the
acting GitHub username (D25). A transition against an unavailable database returns 503 —
never a fake 200 — which is the D20 "refuse, don't silently drop" contract at the HTTP
edge.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from inframind.api.deps import (
    get_actor,
    reject_nul,
    require_pool,
    require_user,
    storage_unavailable,
)
from inframind.storage import (
    IncidentDetail,
    StorageUnavailable,
    TransitionRefused,
    get_incident,
    list_incidents,
    transition_incident,
)
from inframind.storage.incidents import IncidentState

router = APIRouter(
    prefix="/incidents",
    tags=["incidents"],
    dependencies=[Depends(require_user), Depends(reject_nul)],
)

PoolDep = Annotated[asyncpg.Pool, Depends(require_pool)]


def _incident_response(detail: IncidentDetail) -> dict[str, Any]:
    """Serialise an incident detail for JSON. `primary` is the top candidate or None."""
    incident = detail.incident
    return {
        "id": incident.id,
        "revision": incident.revision,
        "state": incident.state,
        "severity": incident.severity,
        "title": incident.title,
        "fingerprint": incident.fingerprint,
        "opened_at": incident.opened_at,
        "updated_at": incident.updated_at,
        "closed_at": incident.closed_at,
        "services": incident.services,
        "signals": incident.signals,
        "candidates": [c.model_dump(mode="json") for c in detail.candidates],
        "primary": detail.primary.service if detail.primary else None,
        # The LLM explanation of the ranking (D1: presentation only), or the deterministic
        # template when no LLM answer was usable; None until the first alert is sent.
        "summary_text": detail.summary_text,
        "alerts": [
            {
                "id": a.id,
                "channel": a.channel,
                "severity": a.severity,
                "sink_status": a.sink_status,
                "sent_at": a.sent_at,
            }
            for a in detail.alerts
        ],
    }


@router.get("")
async def list_route(
    request: Request,
    state_filter: Annotated[str | None, Query(alias="state")] = None,
    service: Annotated[str | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query()] = None,
    pool: PoolDep = None,
) -> dict[str, Any]:
    """Paginated incident list. Returns `{items, next_cursor}`.

    `since` is a timezone-aware ISO 8601 timestamp (422 otherwise, as on `/change-events`).
    """
    if since is not None and since.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="since must carry a timezone",
        )
    try:
        items, next_cursor = await list_incidents(
            pool,
            state=state_filter,  # type: ignore[arg-type]
            service=service,
            since=since,
            limit=limit,
            cursor=cursor,
        )
    except StorageUnavailable as e:
        raise storage_unavailable(e) from e
    return {
        "items": [
            {
                "id": item.id,
                "state": item.state,
                "severity": item.severity,
                "title": item.title,
                "fingerprint": item.fingerprint,
                "opened_at": item.opened_at,
                "closed_at": item.closed_at,
                "services": item.services,
            }
            for item in items
        ],
        "next_cursor": next_cursor,
    }


@router.get("/{incident_id}")
async def detail_route(incident_id: str, pool: PoolDep = None) -> dict[str, Any]:
    """Full incident with candidates and evidence, or 404."""
    try:
        detail = await get_incident(pool, incident_id)
    except StorageUnavailable as e:
        raise storage_unavailable(e) from e
    if detail is None:
        raise HTTPException(status_code=404, detail=f"incident {incident_id!r} not found")
    return _incident_response(detail)


async def _transition(
    pool: asyncpg.Pool,
    incident_id: str,
    *,
    new_state: IncidentState,
    actor: str,
    audit_action: str,
) -> dict[str, Any]:
    """Move an incident to `new_state` and audit it; 404 when the id is unknown, 409 when closed.

    The 503 is the D20 "refuse, don't silently drop" contract at the HTTP edge: a storage
    failure never becomes a fake 200.
    """
    try:
        ok = await transition_incident(
            pool, incident_id, new_state=new_state, actor=actor, audit_action=audit_action
        )
    except TransitionRefused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except StorageUnavailable as e:
        raise storage_unavailable(e) from e
    if not ok:
        raise HTTPException(status_code=404, detail=f"incident {incident_id!r} not found")
    return {"id": incident_id, "state": new_state}


@router.post("/{incident_id}/ack")
async def ack_route(
    incident_id: str,
    actor: Annotated[str, Depends(get_actor)],
    pool: PoolDep = None,
) -> dict[str, Any]:
    """Mark an incident acknowledged. `X-Actor` must be the authenticated user (D25)."""
    return await _transition(
        pool, incident_id, new_state="acknowledged", actor=actor, audit_action="ack"
    )


@router.post("/{incident_id}/resolve")
async def resolve_route(
    incident_id: str,
    actor: Annotated[str, Depends(get_actor)],
    pool: PoolDep = None,
) -> dict[str, Any]:
    """Mark an incident resolved. `X-Actor` must be the authenticated user (D25)."""
    return await _transition(
        pool, incident_id, new_state="resolved", actor=actor, audit_action="resolve"
    )


__all__ = ["router"]
