"""Shared process wrapper for the pull collectors: env config, signals, resource cleanup."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Protocol

import httpx
from redis.asyncio import Redis

from inframind.common.lifecycle import redis_url, stop_on_signals
from inframind.common.logging import configure_logging
from inframind.metrics import start_worker_metrics

DEFAULT_INTERVAL_S = 30


class Collector(Protocol):
    """Anything that polls until told to stop."""

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until `stop` is set."""


async def run_collector(
    build: Callable[[httpx.AsyncClient, Redis, int], Collector],
    *,
    url_env: str,
    default_url: str,
    interval_env: str,
    timeout_s: float = 15.0,
    stop: asyncio.Event | None = None,
) -> None:
    """Build a collector from the environment and run it until SIGINT/SIGTERM (or `stop`).

    Reads `url_env` (backend base URL), `interval_env` (poll seconds) and `REDIS_URL`. The HTTP
    and Redis clients are closed on every exit path, including a crash of the collector.

    The Prometheus endpoint is started after logging is configured so a bind failure is
    recorded as a structured warning rather than a silent no-op.
    """
    configure_logging()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    start_worker_metrics()
    if stop is None:
        stop = stop_on_signals()
    redis = Redis.from_url(redis_url())
    interval_s = int(os.environ.get(interval_env, str(DEFAULT_INTERVAL_S)))
    base_url = os.environ.get(url_env, default_url)
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(timeout_s)) as client:
            await build(client, redis, interval_s).run(stop)
    finally:
        await redis.aclose()
