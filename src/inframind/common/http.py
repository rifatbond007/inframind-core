"""Bounded JSON reads from a backend whose answers others can influence.

What Loki, Jaeger and Prometheus return is written by whoever sends the telemetry, and what the
Kubernetes API lists by whoever can create objects, so a reader never buffers an answer of unknown size: the body is read with a byte budget (counted
after decompression) and an overall deadline, because an httpx timeout only bounds each read.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import httpx

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
DEFAULT_DEADLINE_S = 60.0


class ResponseTooLarge(ValueError):
    """The backend's answer is over the byte budget."""


#: Everything a bad, slow or unreachable backend can raise from `get_json` and from reading the
#: decoded body. The caller logs these and carries on.
FETCH_ERRORS = (
    httpx.HTTPError,
    httpx.InvalidURL,
    TimeoutError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
)


async def get_json(
    client: httpx.AsyncClient,
    path: str,
    params: Mapping[str, str | int | float] | None = None,
    *,
    headers: Mapping[str, str] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    deadline_s: float = DEFAULT_DEADLINE_S,
) -> Any:
    """GET `path` and return the decoded JSON body.

    Raises:
        ResponseTooLarge: the body is over `max_bytes`.
        httpx.HTTPError: transport failure or an error status.
        TimeoutError: the whole exchange took longer than `deadline_s`.
        ValueError: the body is not JSON, or is nested too deeply to decode.
    """
    body = bytearray()
    async with (
        asyncio.timeout(deadline_s),
        client.stream(
            "GET", path, params=dict(params or {}), headers=dict(headers or {})
        ) as response,
    ):
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > max_bytes:
                raise ResponseTooLarge(f"{path} answered with more than {max_bytes} bytes")
    try:
        return json.loads(bytes(body))
    except RecursionError as e:
        raise ValueError(f"{path} answered with JSON nested too deeply") from e
