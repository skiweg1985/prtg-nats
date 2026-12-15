"""Application entry point."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.api.probe.router import probe_router
from app.api.schemas.common import (
    HealthResponse,
    ReadinessCheck,
    ReadinessResponse,
)
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.errors import (
    AppError,
    app_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import configure_logging, get_logger, set_correlation_id
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.nats import NatsMonitoringClient
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.pki import Pki
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.persistence.schema import ensure_schema
from app.persistence.session import (
    dispose_engine,
    get_session_factory,
    init_engine,
)
from app.services.enrollment import EnrollmentService
from app.services.events import get_broadcaster
from app.services.management_routes import management_transport
from app.services.overlay import OverlayService
from app.services.provisioning import ProvisioningService
from app.services.restore_staging import exclusive
from app.services.runtime_restore import RuntimeRestore
from app.workers.inventory_sync import InventorySync
from app.workers.job_runner import JobRunner
from app.workers.prtg_status_sync import PrtgStatusSync
from app.workers.sensor_log_cleanup import SensorLogCleanup
from app.workers.stack_recovery import settle_interrupted_update
from app.workers.update_check import UpdateCheck

# Imported for the side effect of registering every model with the metadata.
# Bound to a private name rather than imported as `app.persistence.models`,
# which would bind `app` to the package and then be rebound to the FastAPI
# instance at the bottom of this file.
from app.persistence import models as _models  # noqa: F401  # isort: skip

VERSION = "0.1.0"
CORRELATION_HEADER = "X-Correlation-ID"

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Also excludes the recovery CLI when running outside Compose.
    with exclusive(get_settings().runtime_dir):
        async with _run(app):
            yield


@asynccontextmanager
async def _run(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(
        debug=settings.debug, json_output=settings.environment == "production"
    )

    docker = DockerAdapter(settings.docker_socket)
    restore = RuntimeRestore(settings, docker)
    restored = await restore.settle()
    engine = init_engine(settings)
    # Before anything else touches the database, and deliberately not guarded
    # by the environment: this used to create the missing tables and stop
    # there, which let a migration that adds a column reach an operator as a
    # service answering 500 to every request that read it.
    if not restored:
        await ensure_schema(engine)

    runtime = RuntimeFileStore(settings)
    catalog = SensorCatalog(settings.sensor_source_dir)
    nats = NatsMonitoringClient(settings.nats_monitoring_url)

    # An installation from before the proxy used this CA has a complete
    # runtime/ and no interface certificate, which stops the proxy from
    # starting - and the interface that would fix it sits behind that proxy.
    # Issuing it here makes the upgrade a non-event. Restarting the proxy is
    # left to compose: it is already in a restart loop waiting for the file.
    try:
        if await asyncio.to_thread(
            ProvisioningService(settings, docker).ensure_web_certificate
        ):
            logger.info("issued the missing interface certificate")
    except Exception:
        logger.exception("could not issue the interface certificate")
    try:
        if await asyncio.to_thread(
            ProvisioningService(settings, docker).ensure_probe_ca
        ):
            logger.info("created the probe client CA")
    except Exception:
        logger.exception("could not create the probe client CA")
    # The shell created these only when the first account or probe was added.
    # Keep the API available for recovery if either set of files is incomplete.
    try:
        await asyncio.to_thread(NatsRuntime(settings).ensure_auth_registry)
    except Exception:
        logger.exception("could not reconcile the NATS auth registry")
    try:
        fqdn = runtime.site_settings().nats_fqdn
        if fqdn:
            await asyncio.to_thread(Pki(settings).ensure_management_key, fqdn=fqdn)
    except Exception:
        logger.exception("could not prepare the management SSH key")
    helper = ProbeHelperClient(
        management_transport(settings),
        default_timeout=settings.ssh_command_timeout_seconds,
    )
    broadcaster = get_broadcaster()

    runner = JobRunner(
        settings=settings,
        broadcaster=broadcaster,
        runtime=runtime,
        helper=helper,
        catalog=catalog,
        docker=docker,
    )
    sync = InventorySync(
        settings=settings,
        runtime=runtime,
        helper=helper,
        catalog=catalog,
        nats=nats,
        docker=docker,
    )

    prtg_sync = PrtgStatusSync(
        settings=settings,
        runtime=runtime,
        transport=getattr(app.state, "prtg_transport", None),
    )
    updates = UpdateCheck(settings=settings, docker=docker)
    sensor_log_cleanup = SensorLogCleanup(settings=settings)

    app.state.job_runner = runner
    app.state.inventory_sync = sync
    app.state.prtg_status_sync = prtg_sync
    app.state.update_check = updates

    # Before the runner, and that order is load-bearing. An update replaces
    # this container while its job is still running, so on the way back up
    # there is a job in the database nobody is carrying. The runner's own
    # recovery would see it and mark it failed - it is written for exactly the
    # opposite case, a process that died - so the outcome has to be recorded
    # before the runner ever looks. See workers/stack_recovery.py.
    await settle_interrupted_update(settings, docker, broadcaster)

    # The overlay hub is created through the Docker socket rather than by
    # compose, so nothing else brings it back after a host reboot or a stack
    # update that collected it. Never fatal: an installation without an
    # overlay has nothing to reconcile, and one whose hub will not start still
    # has an interface to say so from.
    try:
        await OverlayService(settings, helper, docker).reconcile_hub(force=restored)
    except Exception:
        logger.exception("could not reconcile the overlay hub")

    # A peer reserved for an invitation is a working way onto the overlay, and
    # an invitation expires while the key it handed out would not. The ones
    # that ran out while nothing was running to notice are cleared here.
    try:
        async with get_session_factory()() as session:
            dropped = await EnrollmentService(
                session, settings
            ).prune_overlay_reservations()
            await session.commit()
        if dropped:
            logger.info("overlay reservations expired", extra={"count": len(dropped)})
    except Exception:
        logger.exception("could not prune the overlay reservations")

    await runner.start()
    await sync.start()
    await prtg_sync.start()
    await updates.start()
    await sensor_log_cleanup.start()
    expiry = asyncio.create_task(
        restore.staging.expire_previews(), name="restore-expiry"
    )
    logger.info(
        "application started",
        extra={
            "environment": settings.environment,
            "project_dir": str(settings.project_dir),
            "docker": docker.available,
        },
    )

    try:
        yield
    finally:
        expiry.cancel()
        with suppress(asyncio.CancelledError):
            await expiry
        await sensor_log_cleanup.stop()
        await updates.stop()
        await prtg_sync.stop()
        await sync.stop()
        await runner.stop()
        await dispose_engine()
        logger.info("application stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=f"{settings.app_name} management API",
        version=VERSION,
        lifespan=lifespan,
        docs_url="/api/docs" if settings.environment != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        """One id per request, echoed to the caller.

        It reaches the log lines, the error envelope, the job it starts and the
        audit record - so one identifier follows an action all the way down.
        """
        correlation_id = request.headers.get(CORRELATION_HEADER) or uuid.uuid4().hex
        set_correlation_id(correlation_id)
        try:
            response: Response = await call_next(request)
        finally:
            set_correlation_id(None)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response

    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    app.include_router(api_router)
    # Beside the interface's API, not inside it: the web site forwards /api/*
    # only, and the probe channel port forwards /probe/v1/* only, so neither
    # listener reaches the other's routes. See app/api/probe/__init__.py.
    app.include_router(probe_router)

    @app.get("/health", response_model=HealthResponse, tags=["observability"])
    async def health() -> HealthResponse:
        """Liveness: the process is up. Never touches a dependency."""
        return HealthResponse(status="ok", version=VERSION)

    @app.get("/ready", response_model=ReadinessResponse, tags=["observability"])
    async def ready() -> ReadinessResponse:
        """Readiness: can this instance actually serve requests?

        Reports each dependency separately. A missing Docker socket is not a
        failure - the platform runs without it, with fewer actions.
        """
        runtime = RuntimeFileStore(settings)
        health_state = runtime.health()
        checks = [
            ReadinessCheck(
                name="runtime",
                ok=health_state.state != "missing",
                detail=f"state={health_state.state}",
            ),
            ReadinessCheck(
                name="database",
                ok=True,
                detail=settings.effective_database_url.split("///")[-1],
            ),
            ReadinessCheck(
                name="docker",
                ok=True,
                detail="available"
                if DockerAdapter(settings.docker_socket).available
                else "not mounted; server lifecycle actions disabled",
            ),
        ]
        return ReadinessResponse(ready=all(check.ok for check in checks), checks=checks)

    return app


app = create_app()
