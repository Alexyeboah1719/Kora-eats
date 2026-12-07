import atexit
import asyncio
import contextlib
import logging
import mimetypes
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from posthog import Posthog
from posthog.integrations.asgi import PosthogASGIMiddleware

from app.api.router import api_router
from app.api.routers import share
from app.services import event_handlers  # noqa: F401  (registers order-event subscribers)
from app.core.config import get_settings
from app.core import middleware
from app.core.logging import setup_logging
from app.core.uploads import public_dir

logger = logging.getLogger(__name__)
settings = get_settings()
mimetypes.add_type("application/manifest+json", ".webmanifest")   # some systems (e.g. Windows) don't know this type
setup_logging(settings.debug)

_posthog_token = (settings.posthog_project_token or "").strip()
_posthog_host = (settings.posthog_host or "").strip()
posthog_client: Posthog | None = None
posthog_log_provider = None
posthog_logs: logging.Logger | None = None
if _posthog_token and _posthog_host:
    posthog_client = Posthog(
        _posthog_token,
        host=_posthog_host,
        enable_exception_autocapture=True,
        debug=settings.debug,
    )
    atexit.register(posthog_client.shutdown)

    # Keep the OTLP handler isolated so only purpose-written PostHog log lines leave the app.
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    posthog_log_provider = LoggerProvider()
    posthog_log_provider.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(
                endpoint=f"{_posthog_host.rstrip('/')}/i/v1/logs",
                headers={"Authorization": f"Bearer {_posthog_token}"},
            )
        )
    )
    posthog_logs = logging.getLogger("app.posthog.logs")
    posthog_logs.setLevel(logging.INFO)
    posthog_logs.addHandler(LoggingHandler(logger_provider=posthog_log_provider))
    posthog_logs.propagate = False
elif settings.environment != "production":
    for variable in (
        variable
        for variable, value in (
            ("POSTHOG_PROJECT_TOKEN", _posthog_token),
            ("POSTHOG_HOST", _posthog_host),
        )
        if not value
    ):
        logger.warning(
            "%s variable required by PostHog is missing or un-configured, "
            "this causes events to be silently missed. This error stops appearing once %s is configured",
            variable,
            variable,
        )

@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Starts the background job loop (scheduled orders, payment timeouts, reminders) with the server."""
    tasks = []
    if settings.background_jobs:
        from app.services import scheduler, settings_service
        tasks = [asyncio.create_task(scheduler.loop()), asyncio.create_task(settings_service.refresh_loop())]
    if posthog_logs is not None:
        posthog_logs.info(
            "application_started",
            extra={
                "background_jobs_enabled": settings.background_jobs,
                "background_task_count": len(tasks),
            },
        )
    yield
    if posthog_logs is not None:
        posthog_logs.info(
            "application_stopping",
            extra={"background_task_count": len(tasks)},
        )
    for t in tasks:
        t.cancel()
    if posthog_client is not None:
        try:
            posthog_client.flush()
        except Exception:
            logger.exception("PostHog flush failed during shutdown")
    if posthog_log_provider is not None:
        try:
            posthog_log_provider.force_flush(timeout_millis=1000)
        except Exception:
            logger.exception("PostHog log flush failed during shutdown")


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    docs_url="/api/docs" if settings.debug else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.debug else None,
)
app.state.posthog = posthog_client

if posthog_client is not None:
    app.add_middleware(PosthogASGIMiddleware, client=posthog_client)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(api_router)
app.include_router(share.page_router)       # /v/<vendor>, /f/<dish>, /sitemap.xml, /robots.txt (shareable pages)
middleware.install(app)                                    # headers, CSRF origin check, rate limit, request log, error handler
app.add_middleware(GZipMiddleware, minimum_size=1024)   # compress JSON/JS/CSS responses

# Share links like /group/ABC123 serve the group-order page; the page reads the code from the URL.
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


@app.get("/group/{code}", include_in_schema=False)
def group_page(code: str):
    return FileResponse(FRONTEND_DIR / "group.html")


# Public images (logos, covers, food photos). Private documents are NOT served from here.
app.mount("/uploads", StaticFiles(directory=public_dir()), name="uploads")

# Serve the frontend from the same origin (mounted last so /api/* wins).
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
