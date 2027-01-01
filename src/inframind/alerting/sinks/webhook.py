"""The webhook sink: POST the alert JSON to a single configured endpoint.

Failure semantics:

* **`delivered`** — 2xx response.
* **`queued`** — non-2xx response on the first attempt; we return `queued` so the
  caller records it as "delivered to the queue, retry on the bus" without pretending it
  reached the human. The implementation itself does not actually queue; the language
  here matches the persistence contract in the `alerts` table ("we did try").
* **`failed`** — transport error (network, timeout); the next attempt will re-encode
  and try again.

The sink is a no-op if `url` is empty, which is how the alerting layer conditionalises
the webhook: callers wire the sink with the configured URL string from
`alerting.config.load_alerting_params`, which defaults to `""`.

`timeout_s` bounds the whole exchange and the answer's body is never read, so a receiver that
trickles bytes cannot hold up the next incident.
"""

from __future__ import annotations

import asyncio

import httpx

from inframind.common.ids import new_ulid

from .types import SinkStatus


async def send(
    payload: dict[str, object],
    *,
    url: str,
    timeout_s: float = 5.0,
) -> tuple[str, SinkStatus]:
    """POST `payload` to `url`. Returns `(alert_id, status)`."""
    alert_id = new_ulid()
    return alert_id, await post_json(url, {**payload, "alert_id": alert_id}, timeout_s=timeout_s)


async def post_json(url: str, body: dict[str, object], *, timeout_s: float) -> SinkStatus:
    """POST `body` to `url` once and return the outcome (shared with the Slack sink)."""
    if not url:
        return "failed"
    try:
        async with (
            asyncio.timeout(timeout_s),
            httpx.AsyncClient(timeout=timeout_s) as client,
            client.stream("POST", url, json=body) as response,
        ):
            status_code = response.status_code
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
        return "failed"

    if 200 <= status_code < 300:
        return "delivered"
    return "queued"


__all__ = ["SinkStatus", "post_json", "send"]
