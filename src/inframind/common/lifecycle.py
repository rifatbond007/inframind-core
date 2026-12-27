"""Process plumbing every long-running worker shares: the stop event, interruptible waits and
the Redis URL.

Each entrypoint (`python -m inframind.<module>`) builds a `stop_on_signals()` event inside its
event loop and hands it to its worker; loops sleep with `wait_or_stop` so SIGTERM ends them
at once instead of after a full poll interval.
"""

from __future__ import annotations

import asyncio
import os
import signal as os_signal
from collections.abc import Awaitable, Callable
from typing import Any

#: Redis used when `REDIS_URL` is unset (the compose / local default).
DEFAULT_REDIS_URL = "redis://localhost:6379/0"


def redis_url() -> str:
    """Return `REDIS_URL`, or `DEFAULT_REDIS_URL` when it is unset."""
    return os.environ.get("REDIS_URL", DEFAULT_REDIS_URL)


def stop_on_signals() -> asyncio.Event:
    """An event set on SIGINT/SIGTERM. Call from inside the running event loop."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (os_signal.SIGINT, os_signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    return stop


async def wait_or_stop(stop: asyncio.Event, timeout_s: float) -> bool:
    """Sleep up to `timeout_s`; return True if `stop` fired first, False on timeout."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=timeout_s)
    except TimeoutError:
        return False
    return True


async def poll_until_stopped(
    poll_once: Callable[[], Awaitable[Any]], stop: asyncio.Event, interval_s: float
) -> None:
    """Call `poll_once` every `interval_s` until `stop` is set (checked before each poll)."""
    while not stop.is_set():
        await poll_once()
        await wait_or_stop(stop, interval_s)
