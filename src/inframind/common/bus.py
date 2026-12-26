"""Redis Streams event bus: typed `Signal` publish and an idempotent consumer-group reader.

The bus is a conduit, not the source of truth (D20): streams are length-capped and may trim.

Delivery is at-least-once. The consumer skips a signal whose id it already handled (a per-group
dedup key written *after* the handler succeeds, *before* the ACK), so redelivery after a crash
between ACK-less handler success and the ACK does not run the handler twice. A crash between the
handler returning and the dedup write can still run the handler twice, so handlers must tolerate
that rare repeat.

An entry whose handler keeps failing cannot hold the stream up: at least half of every batch is
kept for new entries, reclaiming walks the whole pending list, and after `max_attempts` failures
the entry is moved to the capped Redis list `dead:<stream>:<group>`. A *transient* error (the
bus or Postgres is unreachable, `InfraMindError.transient`) never counts towards that limit:
D20 says an outage must not lose an incident.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from redis import exceptions as redis_exc
from redis.asyncio import Redis

from .. import metrics
from . import stream_keys
from .exceptions import BusError
from .graph_update import GraphUpdate
from .incident import Incident
from .logging import get_logger
from .signal import Signal

log = get_logger(__name__)

_FIELD = "data"
DEFAULT_MAXLEN = 100_000
DEFAULT_DEDUP_TTL_S = 24 * 3600
DEFAULT_MAX_ATTEMPTS = 5
#: Entries kept in a dead-letter list, newest first.
DEAD_LETTER_MAX = 1000

Model = TypeVar("Model", bound=BaseModel)
ModelHandler = Callable[[Any], Awaitable[None]]


async def _xadd(client: Redis, stream: str, payload: str, maxlen: int) -> str:
    """XADD `payload` under the `data` field and return the stream entry id.

    Redis refuses XADD, and with it the trimming that XADD does, once `maxmemory` is reached.
    The stream is a conduit (D20), so its older half is given up rather than stopping for good.

    Raises:
        BusError: Redis was unreachable or rejected the write.
    """
    try:
        try:
            entry_id = await client.xadd(stream, {_FIELD: payload}, maxlen=maxlen, approximate=True)
        except redis_exc.OutOfMemoryError:
            keep = await client.xlen(stream) // 2
            await client.xtrim(stream, maxlen=keep, approximate=False)
            log.warning("bus_out_of_memory_trimmed", stream=stream, kept=keep)
            entry_id = await client.xadd(stream, {_FIELD: payload}, maxlen=maxlen, approximate=True)
    except redis_exc.RedisError as e:
        raise BusError(f"publish to {stream} failed: {e}") from e
    return str(entry_id.decode() if isinstance(entry_id, bytes) else entry_id)


async def publish(
    client: Redis,
    signal: Signal,
    *,
    stream: str = stream_keys.SIGNALS,
    maxlen: int = DEFAULT_MAXLEN,
) -> str | None:
    """XADD a signal to `stream`.

    Returns:
        The Redis stream entry id, or None when the signal was dropped (unresolved service, or
        content that cannot be serialised, which no retry would fix).

    Raises:
        BusError: Redis was unreachable or rejected the write.
    """
    if not signal.is_routable:
        log.warning("signal_dropped_unknown_service", signal_id=signal.id, source=signal.source)
        return None
    try:
        payload = signal.model_dump_json()
    except ValueError as e:
        log.warning("signal_dropped_unserialisable", signal_id=signal.id, error=str(e))
        return None
    entry_id = await _xadd(client, stream, payload, maxlen)
    metrics.record_signal(signal.source, signal.type)
    return entry_id


async def _xadd_model(client: Redis, model: BaseModel, stream: str, maxlen: int) -> str:
    """XADD `model` as JSON under the `data` field and return the stream entry id.

    Raises:
        BusError: Redis was unreachable or rejected the write.
    """
    return await _xadd(client, stream, model.model_dump_json(), maxlen)


async def publish_graph_update(
    client: Redis,
    update: GraphUpdate,
    *,
    stream: str = stream_keys.GRAPH_UPDATES,
    maxlen: int = DEFAULT_MAXLEN,
) -> str:
    """XADD a `GraphUpdate` to `stream:graph-updates` and return the stream entry id.

    Raises:
        BusError: Redis was unreachable or rejected the write.
    """
    return await _xadd_model(client, update, stream, maxlen)


async def publish_incident(
    client: Redis,
    incident: Incident,
    *,
    stream: str = stream_keys.INCIDENTS,
    maxlen: int = DEFAULT_MAXLEN,
) -> str:
    """XADD an `Incident` snapshot to `stream:incidents` and return the stream entry id.

    Raises:
        BusError: Redis was unreachable or rejected the write.
    """
    return await _xadd_model(client, incident, stream, maxlen)


def _dedup_identity(model: BaseModel) -> str:
    """The stable identity a dedup key is built from.

    Every wire model in `common/` carries an `id` (`Signal`, `Incident`). An `Incident` is
    republished under the same id once per revision, so its identity is `id@revision`: keying
    on the id alone would treat every revision after the first (including `resolved`) as a
    redelivery and drop it. `GraphUpdate` has no id — it is a sampled call edge, so
    `caller|callee|observed_at` is what makes a redelivery recognisable as a duplicate.
    """
    ident = getattr(model, "id", None)
    if isinstance(ident, str):
        revision = getattr(model, "revision", None)
        return f"{ident}@{revision}" if isinstance(revision, int) else ident
    observed = getattr(model, "observed_at", None)
    if observed is not None:
        return (
            f"{getattr(model, 'caller', '')}|{getattr(model, 'callee', '')}|{observed.isoformat()}"
        )
    return ""


class TypedStreamConsumer:
    """Reads a stream of typed pydantic models through a consumer group.

    Exactly-once-per-id per group, the same contract the original `SignalConsumer` had: reclaim
    stale pending entries, read new, dedup by the model's identity key (written after the
    handler succeeds, before the ACK), ACK poison messages so they cannot block the stream, and
    leave handler errors pending for redelivery until `max_attempts` (module docstring).

    This is what lets the RCA worker read `stream:graph-updates` (`GraphUpdate`) and
    `stream:incidents` (`Incident`) with the same at-least-once guarantees as
    `stream:signals` (`Signal`) — D21's single-writer / single-reader contract needs exactly
    this for the graph stream.
    """

    def __init__(
        self,
        client: Redis,
        group: str,
        consumer: str,
        model: type[Model],
        *,
        stream: str,
        batch: int = 100,
        block_ms: int = 1000,
        reclaim_idle_ms: int = 30_000,
        dedup_ttl_s: int = DEFAULT_DEDUP_TTL_S,
        start_id: str = "0",
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self._client = client
        self._group = group
        self._consumer = consumer
        self._model = model
        self._stream = stream
        self._batch = batch
        self._block_ms = block_ms
        self._reclaim_idle_ms = reclaim_idle_ms
        self._dedup_ttl_s = dedup_ttl_s
        self._start_id = start_id
        self._max_attempts = max_attempts
        self._reclaim_cursor: Any = "0-0"

    def _dedup_key(self, identity: str) -> str:
        return f"dedup:{self._stream}:{self._group}:{identity}"

    async def ensure_group(self) -> None:
        """Create the group (and the stream) if absent, at `start_id` (`"$"` = new entries only)."""
        try:
            await self._client.xgroup_create(
                self._stream, self._group, id=self._start_id, mkstream=True
            )
        except redis_exc.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise BusError(f"cannot create group {self._group}: {e}") from e

    async def poll_once(self, handler: ModelHandler) -> int:
        """Reclaim stale pending entries, then read one batch. Returns entries handled.

        A handler exception leaves the entry pending for redelivery; it is logged, not raised.
        """
        try:
            entries = await self._reclaim()
            entries += await self._read_new(max(1, self._batch - len(entries)))
        except redis_exc.RedisError as e:
            raise BusError(f"read from {self._stream} failed: {e}") from e
        handled = 0
        for entry_id, fields in entries:
            if await self._process(entry_id, fields, handler):
                handled += 1
        return handled

    async def run(self, handler: ModelHandler, stop: asyncio.Event) -> None:
        """Poll until `stop` is set. Bus errors are logged and retried after a short pause."""
        await self.ensure_group()
        while not stop.is_set():
            try:
                await self.poll_once(handler)
            except BusError as e:
                log.warning("bus_poll_failed", stream=self._stream, error=str(e))
                await asyncio.sleep(1.0)

    async def _reclaim(self) -> list[tuple[Any, dict[Any, Any]]]:
        """Claim up to half a batch of stale entries, continuing where the last call stopped."""
        cursor, claimed, *_ = await self._client.xautoclaim(
            self._stream,
            self._group,
            self._consumer,
            min_idle_time=self._reclaim_idle_ms,
            start_id=self._reclaim_cursor,
            count=max(1, self._batch // 2),
        )
        self._reclaim_cursor = cursor
        return list(claimed)

    async def _read_new(self, count: int) -> list[tuple[Any, dict[Any, Any]]]:
        resp: Any = await self._client.xreadgroup(
            self._group, self._consumer, {self._stream: ">"}, count=count, block=self._block_ms
        )
        return [entry for _, entries in resp for entry in entries]

    async def _process(self, entry_id: Any, fields: dict[Any, Any], handler: ModelHandler) -> bool:
        raw: Any = fields.get(_FIELD) if _FIELD in fields else fields.get(_FIELD.encode())
        try:
            model = self._model.model_validate_json(raw)
        except (ValidationError, TypeError, ValueError) as e:
            log.warning(
                "stream_entry_poison_acked",
                stream=self._stream,
                entry=str(entry_id),
                model=self._model.__name__,
                error=str(e),
            )
            await self._client.xack(self._stream, self._group, entry_id)
            return False
        identity = _dedup_identity(model)
        if identity and await self._client.exists(self._dedup_key(identity)):
            log.debug("stream_entry_duplicate_skipped", stream=self._stream, identity=identity)
            await self._client.xack(self._stream, self._group, entry_id)
            return False
        try:
            await handler(model)
        except Exception as e:  # handler boundary: log, leave pending, keep the loop alive
            log.error("stream_handler_failed", stream=self._stream, identity=identity, error=str(e))
            if not getattr(e, "transient", False):
                await self._count_failure(entry_id, raw, identity, e)
            return False
        if identity:
            await self._client.set(self._dedup_key(identity), 1, ex=self._dedup_ttl_s)
        await self._client.xack(self._stream, self._group, entry_id)
        return True

    async def _count_failure(
        self, entry_id: Any, raw: Any, identity: str, error: Exception
    ) -> None:
        """Count one non-transient failure; at `max_attempts` set the entry aside and ACK it."""
        entry = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
        attempts_key = f"attempts:{self._stream}:{self._group}:{entry}"
        attempts = int(await self._client.incr(attempts_key))
        await self._client.expire(attempts_key, self._dedup_ttl_s)
        if attempts < self._max_attempts:
            return
        dead: Any = self._client  # redis-py types list commands as sync-or-async unions
        dead_key = f"dead:{self._stream}:{self._group}"
        await dead.lpush(dead_key, raw)
        await dead.ltrim(dead_key, 0, DEAD_LETTER_MAX - 1)
        await self._client.xack(self._stream, self._group, entry_id)
        await self._client.delete(attempts_key)
        log.error(
            "stream_entry_dead_lettered",
            stream=self._stream,
            entry=entry,
            identity=identity,
            attempts=attempts,
            error=str(error),
        )


class SignalConsumer(TypedStreamConsumer):
    """Reads `Signal`s from a stream through a consumer group, exactly-once-per-id per group."""

    def __init__(
        self,
        client: Redis,
        group: str,
        consumer: str,
        *,
        stream: str = stream_keys.SIGNALS,
        batch: int = 100,
        block_ms: int = 1000,
        reclaim_idle_ms: int = 30_000,
        dedup_ttl_s: int = DEFAULT_DEDUP_TTL_S,
        start_id: str = "0",
    ) -> None:
        super().__init__(
            client,
            group,
            consumer,
            Signal,
            stream=stream,
            batch=batch,
            block_ms=block_ms,
            reclaim_idle_ms=reclaim_idle_ms,
            dedup_ttl_s=dedup_ttl_s,
            start_id=start_id,
        )
