"""
MatchCV API — FastAPI application entry point.

Configures the app, registers routers, exception handlers,
and lifecycle events (startup / shutdown).
"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.core import tracing
from app.core.config import settings
from app.core.database import AsyncSessionFactory, connect_db, disconnect_db
from app.core.dependencies import require_confirmed_email
from app.core.handlers import register_exception_handlers
from app.core.logging import get_logger
from app.repositories.analyse_repo import AnalyseRepository
from app.services.storage import get_storage

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Lifespan (startup / shutdown)
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Handles application startup and shutdown events."""
    # Startup
    logger.info(
        f"Starting {settings.app_name}",
        extra={"version": settings.app_version, "environment": settings.environment},
    )
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    Path(settings.log_dir).mkdir(parents=True, exist_ok=True)
    await connect_db()
    await check_storage()
    await cancel_leftover_analyses()
    tracing.start()
    purge = asyncio.create_task(tracing.purge_daily())

    yield

    # Shutdown
    logger.info(f"Shutting down {settings.app_name}")
    purge.cancel()
    await tracing.stop()
    await disconnect_db()


async def check_storage() -> None:
    """Says at startup that the files cannot be reached. It does not stop the API."""
    try:
        await get_storage().check()
    except Exception as exc:
        logger.warning("The file storage cannot be used: check the S3 settings", exc_info=exc)


async def cancel_leftover_analyses() -> None:
    """A server that stopped left its analyses "running". A failure here must not stop the API."""
    try:
        async with AsyncSessionFactory() as session:
            await AnalyseRepository(session).cancel_leftovers()
            await session.commit()
    except Exception as exc:
        logger.warning("Could not cancel the analyses left running", exc_info=exc)


# ---------------------------------------------------------------------------
# App instance
# ---------------------------------------------------------------------------

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "AI-powered personal job application tracker. "
        "Analyses CV vs job offers, tracks candidatures, and provides recommendations."
    ),
    docs_url="/docs" if not settings.is_production else None,
    redoc_url="/redoc" if not settings.is_production else None,
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # allow_headers covers the request side only — without expose_headers a
    # browser cannot read X-Conversation-Id off the chat stream response.
    expose_headers=["X-Conversation-Id"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

register_exception_handlers(app)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

from app.api.v1.analyses import router as analyses_router
from app.api.v1.auth import router as auth_router
from app.api.v1.candidatures import router as candidatures_router
from app.api.v1.cvs import router as cvs_router
from app.api.v1.preferences import router as preferences_router
from app.api.v1.account import router as account_router
from app.api.v1.chat import router as chat_router
from app.api.v1.goal import router as goal_router
from app.api.v1.job_boards import router as job_boards_router
from app.api.v1.kanban import router as kanban_router
from app.api.v1.models import router as models_router
from app.api.v1.stats import router as stats_router

API_PREFIX = "/api/v1"

app.include_router(account_router, prefix=API_PREFIX)
app.include_router(auth_router, prefix=API_PREFIX)

# Everything else waits for the address to be confirmed, once the time given is over.
for router in (
    candidatures_router,
    cvs_router,
    analyses_router,
    preferences_router,
    chat_router,
    kanban_router,
    models_router,
    stats_router,
    goal_router,
    job_boards_router,
):
    app.include_router(
        router, prefix=API_PREFIX, dependencies=[Depends(require_confirmed_email)]
    )


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/health", tags=["System"], summary="Health check")
async def health_check() -> dict[str, str]:
    """Returns application status. Used by load balancers and monitoring."""
    return {
        "status": "ok",
        "version": settings.app_version,
        "environment": settings.environment,
    }
