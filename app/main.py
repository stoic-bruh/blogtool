from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.admin.router import router as admin_router
from app.alerts import send_admin_error_alert
from app.logging_config import configure_logging
from whatsapp.webhook import router as whatsapp_router

logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: str = "ok"


def health() -> HealthResponse:
    return HealthResponse(status="ok")


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "Unhandled application error on %s %s",
        request.method,
        request.url.path,
        extra={"method": request.method, "path": request.url.path},
    )
    wa_client = getattr(request.app.state, "whatsapp_client", None)
    send_admin_error_alert(
        title=f"Unhandled error: {request.method} {request.url.path}",
        reason=f"{type(exc).__name__}: {exc}",
        flags=["unhandled_http_exception"],
        client=wa_client,
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def create_app() -> FastAPI:
    configure_logging()
    application = FastAPI(title="Autonomous Clinic Blog Service")
    application.add_exception_handler(Exception, _unhandled_exception_handler)
    application.add_api_route("/health", health, methods=["GET"], response_model=HealthResponse)
    application.include_router(admin_router)
    application.include_router(whatsapp_router)
    return application


app = create_app()
