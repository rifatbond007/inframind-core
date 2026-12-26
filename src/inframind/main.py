"""InfraMind composition root: the RCA process with its post-RCA chain wired in (D28).

``python -m inframind.main`` is what the deployed ``rca`` process runs (docker compose and
the Helm chart). It is the RCA worker of `inframind.rca.worker` plus an `IncidentPipeline`
hook that, for every ranked incident revision:

1. **stores it** in Postgres (`storage.write_incident`: the incident, its ranked
   candidates and their evidence — D20, Postgres is the source of truth);
2. when an alert is due (`AlertRouter.should_dispatch`: the first time, on severity
   escalation, or after the dedup window), **explains it** with the LLM
   (`llm.explain`, an OpenAI-compatible API such as Groq; D1 — the LLM only summarises
   the ranking it is given) and stores the summary plus an audit row of the call;
3. **alerts** through the router's sinks and stores each alert and its sink outcome;
4. **keeps the stored summary true to the stored ranking** (D28 amendment): once an
   incident has a summary, it is re-explained, without a new alert, when the top-ranked
   service changes and once when the incident resolves. Otherwise `summary_text` would
   keep naming the revision-1 root cause after later revisions re-ranked it. Each audit
   row records the `revision`, `primary` and `reason` the summary was written for.

The provider can neither block nor starve the chain. A call has an overall deadline; while one
that overran is still hanging, no second one starts; calls per hour are capped; and an incident
whose top service keeps changing gets the LLM for its first `MAX_LLM_REFRESHES` changes only.
In each case the summary is the deterministic template. A summary that cannot be stored never
costs the alert.

Why a root module and not a package: the module DAG (standards 01 §1.3) lets no package
import `rca`, `llm`, `alerting` and `storage` together, yet standard 06b.4 puts the RCA
worker, the explainer and the alert router in one process with the caller persisting the
outcome. This module is the single, test-pinned place where that composition happens
(`tests/unit/test_module_dag.py`); the packages themselves keep their DAG edges.

The hand-off stays in-process with no new Redis stream key (06b.4). A crash between ranking
and storing is recovered by the bus: the incident entry is not ACKed, so it is redelivered,
re-ranked deterministically and stored again.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any

import asyncpg

from inframind.alerting import AlertRouter, load_alerting_params
from inframind.common.incident import Incident
from inframind.common.lifecycle import stop_on_signals
from inframind.common.logging import configure_logging, get_logger
from inframind.common.time import utcnow
from inframind.llm import LLMParams, LLMSummary, explain, load_llm_params
from inframind.llm.validator import template_summary
from inframind.metrics import start_worker_metrics
from inframind.rca.change_correlation import ChangeEvent
from inframind.rca.change_watcher import ChangeLog, build_change_watcher
from inframind.rca.evidence import Candidate
from inframind.rca.worker import IncidentAnalysis, run_worker
from inframind.storage import (
    StorageUnavailable,
    build_params,
    close_pool,
    create_pool,
    init_schema,
    list_change_events,
    record_alerts,
    record_change_event,
    record_summary,
    write_incident,
)

from . import __version__

log = get_logger(__name__)

#: LLM re-explanations of one incident because its top-ranked service changed.
MAX_LLM_REFRESHES = 3

_CLOSED_STATES = ("resolved", "expired")

#: `llm.explain`'s signature, injectable so tests never reach a provider.
ExplainFn = Callable[..., tuple[LLMSummary, Any]]


class IncidentPipeline:
    """The `on_analysis` hook: store, explain, alert, store again (module docstring)."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        router: AlertRouter,
        *,
        llm_params: LLMParams,
        scenario_id: str | None = None,
        explain_fn: ExplainFn = explain,
    ) -> None:
        self._pool = pool
        self._router = router
        self._llm_params = llm_params
        self._scenario_id = scenario_id
        self._explain = explain_fn
        # incident id -> top-ranked service the stored summary describes (None: no ranking).
        self._summarised: dict[str, str | None] = {}
        self._refreshes: dict[str, int] = {}
        self._llm_calls: deque[float] = deque()  # monotonic start times in the last hour
        self._hanging: asyncio.Task[Any] | None = None

    async def __call__(self, incident: Incident, analysis: IncidentAnalysis) -> None:
        """Handle one ranked incident revision. Storage errors propagate (bus redelivery)."""
        candidates = analysis.candidates
        await write_incident(self._pool, incident, candidates, scenario_id=self._scenario_id)
        primary = candidates[0].service if candidates else None

        if incident.state in _CLOSED_STATES:
            self._router.forget(incident.id)
            if incident.id in self._summarised:
                await self._summarise(incident, candidates, reason="resolved")
                self._summarised.pop(incident.id, None)
            self._refreshes.pop(incident.id, None)
            log.info("pipeline_incident_closed", incident_id=incident.id, state=incident.state)
            return
        if not self._router.should_dispatch(incident):
            if incident.id in self._summarised and primary != self._summarised[incident.id]:
                await self._summarise(incident, candidates, reason="primary_changed")
            return

        summary_text = await self._summarise(incident, candidates, reason="alert")
        result = await self._router.dispatch(incident, candidates, summary_text=summary_text)
        if result.alerted:
            await record_alerts(
                self._pool,
                incident.id,
                severity=str(incident.severity),
                payload=result.payload,
                outcomes=result.outcomes,
            )
        log.info(
            "pipeline_incident_alerted",
            incident_id=incident.id,
            revision=incident.revision,
            primary=candidates[0].service if candidates else None,
            summarised=summary_text is not None,
            sinks=[channel for _, channel, _ in result.outcomes],
        )

    async def _summarise(
        self, incident: Incident, candidates: Sequence[Candidate], *, reason: str
    ) -> str | None:
        """Explain the ranking and store the summary; never blocks the alert (D1).

        No candidates means nothing to explain (`explain` requires a ranking). Any explainer
        failure degrades to the deterministic template summary, which is still stored and
        audited, so the alert always carries an explanation when there is a ranking.
        `reason` is `alert`, `primary_changed` or `resolved`; it is audited with the
        revision and top-ranked service the summary describes.
        """
        if not candidates:
            return None
        primary = candidates[0].service
        self._summarised[incident.id] = primary
        provenance: dict[str, Any] = {
            "provider": self._llm_params.provider,
            "model": self._llm_params.openai_model,
            "base_url": self._llm_params.openai_base_url,
            "reason": reason,
            "revision": incident.revision,
            "primary": primary,
        }
        try:
            if reason == "primary_changed":
                self._refreshes[incident.id] = self._refreshes.get(incident.id, 0) + 1
                if self._refreshes[incident.id] > MAX_LLM_REFRESHES:
                    raise _LLMSkipped("the top-ranked service changed too often")
            summary, result = await self._call_llm(incident, candidates)
            if result is None:
                provenance.update(status="cache_hit", raw="")
            else:
                provenance.update(status=result.status, raw=result.raw)
        except Exception as e:  # the LLM is presentation-only: never lose the alert over it
            log.warning("pipeline_llm_failed", incident_id=incident.id, error=str(e) or repr(e))
            summary = template_summary(candidates)
            provenance.update(status="template_fallback", raw="", error=(str(e) or repr(e))[:500])

        try:
            await record_summary(
                self._pool,
                incident.id,
                summary_text=summary.summary_text,
                provenance=provenance,
            )
        except StorageUnavailable as e:
            if reason != "alert" and e.transient:
                raise
            # The alert matters more than its stored text. Forgetting which service the summary
            # describes makes the next revision store one.
            log.error("pipeline_summary_not_stored", incident_id=incident.id, error=str(e))
            self._summarised[incident.id] = None
            return summary.summary_text
        log.info(
            "pipeline_incident_summarised",
            incident_id=incident.id,
            revision=incident.revision,
            primary=primary,
            reason=reason,
            status=provenance["status"],
            model=provenance["model"],
        )
        return summary.summary_text

    async def _call_llm(
        self, incident: Incident, candidates: Sequence[Candidate]
    ) -> tuple[LLMSummary, Any]:
        """Run the explainer in a thread, within the deadline and the hourly budget.

        Raises:
            _LLMSkipped: the budget is spent, or an earlier call is still hanging.
            TimeoutError: the call overran `deadline_s`. A thread cannot be cancelled, so it is
                left to finish and blocks further calls until then.
        """
        if self._hanging is not None:
            if not self._hanging.done():
                raise _LLMSkipped("an earlier LLM call is still running")
            self._hanging = None
        now = time.monotonic()
        while self._llm_calls and now - self._llm_calls[0] >= 3600:
            self._llm_calls.popleft()
        if len(self._llm_calls) >= self._llm_params.max_calls_per_hour:
            raise _LLMSkipped("the hourly LLM call budget is spent")
        self._llm_calls.append(now)
        task = asyncio.create_task(
            asyncio.to_thread(
                self._explain,
                incident,
                candidates,
                scenario_id=self._scenario_id or incident.id,
                params=self._llm_params,
            )
        )
        done, _ = await asyncio.wait({task}, timeout=self._llm_params.deadline_s)
        if not done:
            self._hanging = task
            task.add_done_callback(_discard_outcome)
            raise TimeoutError(f"no LLM answer within {self._llm_params.deadline_s:g} s")
        return task.result()


class _LLMSkipped(Exception):
    """The provider was not asked; the template summary is used."""


def _discard_outcome(task: asyncio.Task[Any]) -> None:
    """Retrieve a late call's exception so asyncio does not report it as never retrieved."""
    if not task.cancelled():
        task.exception()


async def amain() -> None:
    """Run the RCA process with the full post-RCA chain until SIGINT/SIGTERM.

    Reads REDIS_URL, POSTGRES_URL, RCA_GRAPH_PATH, METRICS_PORT and the INFRAMIND_RCA_*,
    INFRAMIND_ALERTING_*, INFRAMIND_LLM_* / LLM_* settings. Postgres must be reachable at
    start; if it is not, the process exits non-zero and the supervisor restarts it.
    """
    configure_logging()
    start_worker_metrics()
    stop = stop_on_signals()

    storage_params, dsn, scenario_id = build_params()
    pool = await create_pool(storage_params, dsn)
    try:
        await init_schema(pool)
        llm_params = load_llm_params()
        pipeline = IncidentPipeline(
            pool,
            AlertRouter(load_alerting_params()),
            llm_params=llm_params,
            scenario_id=scenario_id,
        )
        log.info(
            "pipeline_started",
            version=__version__,
            llm_provider=llm_params.provider,
            llm_model=llm_params.openai_model,
            llm_base_url=llm_params.openai_base_url,
            ollama_fallback=llm_params.ollama_fallback,
        )
        change_log = await _seeded_change_log(pool)

        async def persist_change(event: ChangeEvent) -> None:
            await record_change_event(pool, event)

        watcher = build_change_watcher(change_log, on_change=persist_change)
        watcher_task = asyncio.create_task(watcher.run(stop)) if watcher is not None else None
        try:
            await run_worker(stop, on_analysis=pipeline, change_log=change_log)
        finally:
            if watcher_task is not None:
                watcher_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher_task
    finally:
        await close_pool(pool)


async def _seeded_change_log(pool: asyncpg.Pool) -> ChangeLog:
    """The change watcher's buffer, reseeded from Postgres (standard 14.8 cold path).

    A restarted RCA process would otherwise forget a rollout made minutes before it came
    back, and rank an incident that rollout caused without its `w4` term.
    """
    change_log = ChangeLog()
    now = utcnow()
    try:
        change_log.extend(
            await list_change_events(
                pool, start=now - timedelta(seconds=change_log.retention_s), end=now
            )
        )
    except StorageUnavailable as e:
        log.warning("change_log_seed_failed", error=str(e))
    log.info("change_log_seeded", events=len(change_log))
    return change_log


def main(argv: Sequence[str] | None = None) -> int:
    """Console entrypoint. ``--version`` prints the version and exits without connecting."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--version" in args:
        print(f"inframind {__version__}")
        return 0
    asyncio.run(amain())
    return 0


if __name__ == "__main__":
    sys.exit(main())
