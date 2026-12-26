"""FastAPI app factory — `/healthz`, `/readyz`, `/metrics`, the Alertmanager webhook, and the incident routes.

The P3 surface (`/healthz`, `/webhooks/alertmanager`) is unchanged. P6 adds the readiness
probe, the Prometheus endpoint, and the incident routes; the Postgres pool is an optional
keyword-only argument so the existing webhook tests (which run without storage) keep
passing.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterable, Mapping

import asyncpg
from fastapi import FastAPI, Request, Response, status
from redis.asyncio import Redis

from inframind.api.alertmanager import router as alertmanager_router
from inframind.api.change_events import router as change_events_router
from inframind.api.deps import host_allowed
from inframind.api.incidents import router as incidents_router
from inframind.common.api_users import load_api_users
from inframind.common.lifecycle import redis_url
from inframind.common.logging import configure_logging, get_logger

logger = get_logger(__name__)


def create_app(
    redis: Redis,
    *,
    webhook_secret: str,
    postgres_pool: asyncpg.Pool | None = None,
    api_users: Mapping[str, str] | None = None,
    allowed_hosts: Iterable[str] = (),
) -> FastAPI:
    """Build the app.

    `webhook_secret` is the bearer token Alertmanager must present.
    `postgres_pool` is optional; without it the incident routes and `/readyz` report
    "storage not configured" rather than crashing at boot, which is what keeps the P3
    test suite honest.
    `api_users` maps username to token for the incident and change-event routes; without any
    those routes answer 503 rather than serving everyone.
    `allowed_hosts` are extra public names to answer to (an ingress host); any other request
    under a domain name gets 421 (`deps.host_allowed`).
    """
    if not webhook_secret:
        raise ValueError("webhook secret must not be empty (INFRAMIND_ALERT_WEBHOOK_SECRET)")
    app = FastAPI(title="InfraMind", docs_url=None, redoc_url=None)
    app.state.redis = redis
    app.state.webhook_secret = webhook_secret
    app.state.postgres_pool = postgres_pool
    app.state.api_users = dict(api_users or {})
    hosts = frozenset(h.strip().lower() for h in allowed_hosts if h.strip())

    @app.middleware("http")
    async def check_host(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not host_allowed(request.headers.get("host", ""), hosts):
            return Response("unknown host\n", status_code=421, media_type="text/plain")
        return await call_next(request)

    app.include_router(alertmanager_router)
    app.include_router(incidents_router)
    app.include_router(change_events_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        """204, so a browser opening the JSON API does not log a 404 for the icon."""
        return Response(status_code=204)

    @app.get("/readyz")
    async def readyz() -> Response:
        """200 only when Redis AND Postgres respond; 503 naming the failing dependency."""
        checks: dict[str, str] = {}
        try:
            await redis.ping()
            checks["redis"] = "ok"
        except Exception:
            checks["redis"] = "unavailable"

        pool = app.state.postgres_pool
        if pool is None:
            checks["postgres"] = "not_configured"
        else:
            try:
                async with pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")
                checks["postgres"] = "ok"
            except Exception:
                checks["postgres"] = "unavailable"

        healthy = all(v == "ok" for v in checks.values())
        body = {"status": "ready" if healthy else "not_ready", "checks": checks}
        code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response(
            content=__import__("json").dumps(body),
            status_code=code,
            media_type="application/json",
        )

    @app.get("/metrics")
    async def metrics() -> Response:
        """Prometheus exposition for the InfraMind API process.

        Two blocks, concatenated. The first is hand-rolled and dependency-free: the
        process-level signals the testbed has always scraped (`inframind_up`,
        `inframind_uptime_seconds`). The second is `inframind.metrics.render_extra()` —
        the eight pipeline metrics from standard 11 §11.12. Splitting them keeps the P6
        contract byte-identical while letting the pipeline metrics grow.

        Worker processes serve the *same* registry from their own `/metrics` on port 9100
        (`metrics.start_http_server`); the chart's ServiceMonitor scrapes this endpoint
        and the PodMonitor scrapes the workers.
        """
        import time

        from inframind import metrics as inframind_metrics

        head = (
            "# HELP inframind_up Whether the InfraMind API process is serving.\n"
            "# TYPE inframind_up gauge\n"
            "inframind_up 1\n"
            "# HELP inframind_uptime_seconds Seconds since process start.\n"
            "# TYPE inframind_uptime_seconds gauge\n"
            f"inframind_uptime_seconds {time.monotonic():.3f}\n"
        )
        return Response(
            content=head + inframind_metrics.render_extra(),
            media_type="text/plain; version=0.0.4",
        )

    return app


def main() -> None:
    """Serve on INFRAMIND_API_HOST:INFRAMIND_API_PORT (default 0.0.0.0:8080)."""
    import asyncio

    import uvicorn

    configure_logging()
    api_users = load_api_users()  # a malformed value stops the boot
    if not api_users:
        logger.warning("api_users_not_configured", closed_routes="/incidents, /change-events")

    async def _serve() -> None:
        pool = None
        from inframind.storage import build_params, create_pool, init_schema

        params, dsn, _scenario = build_params()
        try:
            pool = await create_pool(params, dsn)
            await init_schema(pool)
        except Exception as e:
            logger.warning("storage_init_failed", error=str(e))
            pool = None

        app = create_app(
            Redis.from_url(redis_url()),
            webhook_secret=os.environ.get("INFRAMIND_ALERT_WEBHOOK_SECRET", ""),
            postgres_pool=pool,
            api_users=api_users,
            allowed_hosts=os.environ.get("INFRAMIND_API_ALLOWED_HOSTS", "").split(","),
            # No alerting router: alerts are dispatched by the rca process, next to the
            # ranking they describe (D28, standard 06b.4). This process reads them back.
        )
        config = uvicorn.Config(
            app,
            host=os.environ.get("INFRAMIND_API_HOST", "0.0.0.0"),  # - in-cluster service
            port=int(os.environ.get("INFRAMIND_API_PORT", "8080")),
        )
        await uvicorn.Server(config).serve()

    asyncio.run(_serve())


if __name__ == "__main__":
    main()
