from __future__ import annotations

from fastapi import FastAPI
from pydantic import BaseModel

from app.admin.router import router as admin_router
from whatsapp.webhook import router as whatsapp_router


class HealthResponse(BaseModel):
    status: str = "ok"


def health() -> HealthResponse:
    return HealthResponse(status="ok")


def create_app() -> FastAPI:
    application = FastAPI(title="Autonomous Clinic Blog Service")
    application.add_api_route("/health", health, methods=["GET"], response_model=HealthResponse)
    application.include_router(admin_router)
    application.include_router(whatsapp_router)
    return application


app = create_app()
