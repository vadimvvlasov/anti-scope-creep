"""FastAPI application factory.

Run locally: `uv run uvicorn app.main:create_app --factory --reload`
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.formparsers import MultiPartParser
from starlette.requests import Request

from app.auth_limits import AuthLimiter
from app.body_limit import BodySizeLimitMiddleware
from app.analyzer import Analyzer, build_analyzer
from app.config import Settings
from app.context import AppContext, Clock, utc_now
from app.errors import register_error_handlers
from app.extraction import MAX_FILE_BYTES
from app.routers import auth, contracts, events, health, query, version
from app.runner import resume_interrupted_analyses
from app.seed import finish_pending_analyses, seed_demo_data
from app.telemetry import configure_logging, instrument_app, instrument_engine, setup_telemetry
from app.db import build_engine
from app.store import SqlStore, Store

# Keep uploads up to the size limit in memory instead of spooling them to a temp file:
# the raw binary must never be written anywhere (docs/spec.md "Original uploaded binary").
MultiPartParser.spool_max_size = MAX_FILE_BYTES + 1
# POST /contracts takes one file and a few text fields (text, title, goal); Starlette allows 1000 of each.
Request.form.__kwdefaults__.update(max_files=1, max_fields=5)


async def _startup_analyses(context: AppContext, pending_runs: list[tuple[UUID, UUID]]) -> None:
    """After a start: the seeded demo analyses finish, then what a shutdown interrupted is resumed."""
    if pending_runs:
        await finish_pending_analyses(context, pending_runs)
    await resume_interrupted_analyses(context)


def _lifespan(
    context: AppContext, pending_runs: list[tuple[UUID, UUID]], stop_telemetry: Callable[[], None] | None = None
):
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(_startup_analyses(context, pending_runs))
        yield
        task.cancel()
        if stop_telemetry:
            stop_telemetry()  # flush the exporters before the container is replaced

    return lifespan


def _sql_store(settings: Settings, trace_queries: bool) -> SqlStore:
    if not settings.database_url:
        raise ValueError("Settings.database_url is required when no store is passed in.")
    engine = build_engine(settings.database_url)
    if trace_queries:
        instrument_engine(engine)
    return SqlStore(engine)


def create_app(
    settings: Settings | None = None,
    store: Store | None = None,
    analyzer: Analyzer | None = None,
    clock: Clock = utc_now,
) -> FastAPI:
    configure_logging()
    settings = settings or Settings.from_env()
    stop_telemetry = setup_telemetry(settings)
    context = AppContext(
        settings=settings,
        store=store or _sql_store(settings, trace_queries=stop_telemetry is not None),
        analyzer=analyzer or build_analyzer(settings),
        clock=clock,
        auth_limiter=AuthLimiter.from_settings(settings),
    )
    pending_runs = seed_demo_data(context) if settings.seed_demo_data else []
    app = FastAPI(
        title="Anti-Scope Creep API", version="0.1.0", lifespan=_lifespan(context, pending_runs, stop_telemetry)
    )
    app.state.context = context
    # Inside CORS (so the browser can read the 413) and outside routing and body parsing.
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        # The frontend reads the export filename from Content-Disposition; browsers hide
        # response headers from cross-origin scripts unless they are exposed.
        expose_headers=["Content-Disposition"],
    )
    register_error_handlers(app)
    if stop_telemetry:
        instrument_app(app)
    routers = (health.router, version.router, auth.router, contracts.router, query.router, events.router)
    for router in routers:
        app.include_router(router)
    return app
