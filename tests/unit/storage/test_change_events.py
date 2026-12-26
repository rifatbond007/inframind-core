"""`storage/change_events.py`: the D22 change-event log (append + window read)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from inframind.rca.change_correlation import ChangeEvent
from inframind.storage.change_events import list_change_events, record_change_event
from inframind.storage.db import StorageUnavailable

from .conftest import FakePool

T0 = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
EVENT = ChangeEvent(
    service="paymentservice",
    kind="deployment_rollout",
    resource="deploy/paymentservice",
    occurred_at=T0,
    revision="rev-2",
    prev_revision="rev-1",
)


async def test_record_change_event_inserts_every_field(pool: FakePool) -> None:
    await record_change_event(pool, EVENT)  # type: ignore[arg-type]
    [args] = pool.args_of("execute")
    assert args == (
        T0,
        "paymentservice",
        "deployment_rollout",
        "deploy/paymentservice",
        "rev-2",
        "rev-1",
        None,
    )


@pytest.mark.parametrize(
    "failure", [OSError("connection reset"), asyncpg.PostgresError("relation missing")]
)
async def test_record_change_event_wraps_database_errors(
    pool: FakePool, failure: Exception
) -> None:
    pool.fail_on_execute, pool.failure = 1, failure
    with pytest.raises(StorageUnavailable, match="deploy/paymentservice"):
        await record_change_event(pool, EVENT)  # type: ignore[arg-type]


async def test_list_change_events_maps_rows_and_passes_the_window(pool: FakePool) -> None:
    pool.fetch_result = [EVENT.model_dump()]
    events = await list_change_events(
        pool,  # type: ignore[arg-type]
        start=T0 - timedelta(minutes=30),
        end=T0,
        service="paymentservice",
    )
    assert events == [EVENT]
    assert pool.args_of("fetch") == [(T0 - timedelta(minutes=30), T0, "paymentservice")]


async def test_list_change_events_wraps_an_unreachable_database(pool: FakePool) -> None:
    pool.acquire_error = OSError("connection refused")
    with pytest.raises(StorageUnavailable):
        await list_change_events(pool, start=T0, end=T0)  # type: ignore[arg-type]
