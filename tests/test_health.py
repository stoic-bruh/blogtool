"""Tests for the application health endpoint."""

from fastapi.testclient import TestClient

from app.main import app, create_app


def test_health_endpoint_returns_ok() -> None:
    """GET /health returns 200 OK with static status payload."""
    client = TestClient(create_app())
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_default_app_instance_serves_health() -> None:
    """Module-level ASGI app serves GET /health."""
    client = TestClient(app)
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
