from __future__ import annotations

from fastapi import FastAPI
from pydantic import BaseModel

from app.admin import router as admin_router


class HealthResponse(BaseModel):
    status: str = "ok"


def health() -> HealthResponse:
    return HealthResponse(status="ok")


def create_app() -> FastAPI:
    application = FastAPI(title="Clinic Blog Service")
    application.add_api_route(
        "/health",
        health,
        methods=["GET"],
        response_model=HealthResponse,
        tags=["health"],
    )
    application.include_router(admin_router)
    return application


app: FastAPI = create_app()
