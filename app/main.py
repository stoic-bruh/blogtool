"""FastAPI application entrypoint."""

from fastapi import FastAPI
from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Response schema for the health check endpoint."""

    status: str


def health() -> HealthResponse:
    """Return service health status."""
    return HealthResponse(status="ok")


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    application = FastAPI(
        title="Clinic Autonomous Blog Service",
        version="0.1.0",
    )
    application.add_api_route(
        "/health",
        health,
        methods=["GET"],
        response_model=HealthResponse,
        tags=["system"],
    )
    return application


app: FastAPI = create_app()
