"""Worker plumbing shared by every entrypoint (`common/lifecycle.py`)."""

from __future__ import annotations

import asyncio

import pytest

from inframind.common.lifecycle import (
    DEFAULT_REDIS_URL,
    poll_until_stopped,
    redis_url,
    wait_or_stop,
)


async def test_wait_or_stop_returns_false_on_timeout() -> None:
    assert await wait_or_stop(asyncio.Event(), 0.01) is False


async def test_wait_or_stop_returns_true_as_soon_as_stop_fires() -> None:
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.01, stop.set)
    assert await asyncio.wait_for(wait_or_stop(stop, 60), timeout=2) is True


async def test_poll_until_stopped_polls_until_the_event_is_set() -> None:
    stop = asyncio.Event()
    polls: list[int] = []

    async def poll_once() -> None:
        polls.append(len(polls))
        if len(polls) == 3:
            stop.set()

    await asyncio.wait_for(poll_until_stopped(poll_once, stop, 0.001), timeout=2)
    assert polls == [0, 1, 2]


async def test_poll_until_stopped_never_polls_after_stop() -> None:
    stop = asyncio.Event()
    stop.set()
    calls = 0

    async def poll_once() -> None:
        nonlocal calls
        calls += 1

    await poll_until_stopped(poll_once, stop, 60)
    assert calls == 0


def test_redis_url_defaults_and_reads_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert redis_url() == DEFAULT_REDIS_URL
    monkeypatch.setenv("REDIS_URL", "redis://redis.test:6380/2")
    assert redis_url() == "redis://redis.test:6380/2"
