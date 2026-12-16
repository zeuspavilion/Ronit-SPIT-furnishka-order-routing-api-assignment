"""FastAPI application factory, lifespan management, and global error handlers."""

import logging
import math
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import DATA_DIR, DB_PATH, PROJECT_ROOT
from app.loader import initialize_fleet
from app.routes import router
from app.service import (
    AssignmentNotFoundError,
    DatabaseLockError,
    DomainError,
    OrderConflictError,
)

logger = logging.getLogger(__name__)


def create_app(
    db_path: Path | str | None = None,
    data_dir: Path | str | None = None,
) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_db = Path(
        db_path
        if db_path is not None
        else os.getenv("ORDER_ROUTING_DB_PATH", str(DB_PATH))
    )
    resolved_data = Path(
        data_dir
        if data_dir is not None
        else os.getenv("ORDER_ROUTING_DATA_DIR", str(DATA_DIR))
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        report = initialize_fleet(
            db_path=application.state.db_path,
            data_dir=application.state.data_dir,
        )
        logger.info(
            "Fleet initialized (already_initialized=%s, drivers_loaded=%d, trucks_loaded=%d, errors=%d)",
            report.already_initialized,
            report.drivers_loaded,
            report.trucks_loaded,
            len(report.errors),
        )
        yield

    application = FastAPI(
        title="Furnishka Order Routing API",
        description=(
            "Deterministic delivery order routing service pairing orders with valid "
            "driver and truck combinations while enforcing operational constraints, "
            "idempotency, and SQLite concurrency safety."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    application.state.db_path = resolved_db
    application.state.data_dir = resolved_data

    @application.exception_handler(RequestValidationError)
    def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        def _sanitize(obj: Any) -> Any:
            if isinstance(obj, float) and not math.isfinite(obj):
                return repr(obj)
            if isinstance(obj, dict):
                return {k: _sanitize(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_sanitize(v) for v in obj]
            return obj

        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(_sanitize(list(exc.errors())))},
        )

    @application.exception_handler(OrderConflictError)
    def handle_conflict(_request: Request, exc: OrderConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @application.exception_handler(AssignmentNotFoundError)
    def handle_not_found(_request: Request, exc: AssignmentNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @application.exception_handler(DatabaseLockError)
    def handle_db_lock(_request: Request, exc: DatabaseLockError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @application.exception_handler(DomainError)
    def handle_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @application.exception_handler(Exception)
    def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled internal error: %s", exc)
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    application.include_router(router)

    frontend_dir = PROJECT_ROOT / "frontend"
    if frontend_dir.is_dir():
        application.mount(
            "/static",
            StaticFiles(directory=str(frontend_dir)),
            name="static",
        )

        @application.get("/", include_in_schema=False)
        def serve_console() -> FileResponse:
            return FileResponse(str(frontend_dir / "index.html"))

    return application


app = create_app()
