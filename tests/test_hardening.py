from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.alerts import build_job_terminal_failure_alerter
from app.db.models import Job, JobStatus
from app.db.repositories import SystemJobRepository
from app.db.session import create_db_engine, create_session_factory
from app.logging_config import JsonLogFormatter
from app.main import create_app
from app.rate_limit import reset_rate_limiters
from whatsapp.client import FakeWhatsAppClient
from workers.registry import JobRegistry
from workers.runner import JobRunner, WorkerConfig

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")


def _get_session_factory() -> sessionmaker[Session]:
    if not TEST_DB_URL:
        pytest.skip("DATABASE_URL / TEST_DATABASE_URL not set")
    engine = create_db_engine(TEST_DB_URL)
    return create_session_factory(engine)


def test_json_log_formatter_outputs_structured_json() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="clinic.worker",
        level=logging.ERROR,
        pathname=__file__,
        lineno=42,
        msg="Publish failed for post %s",
        args=("post-123",),
        exc_info=None,
    )
    record.clinic_id = "clinic-1"
    record.job_id = "job-9"

    rendered = formatter.format(record)
    parsed = json.loads(rendered)
    assert parsed["level"] == "ERROR"
    assert parsed["logger"] == "clinic.worker"
    assert parsed["message"] == "Publish failed for post post-123"
    assert parsed["clinic_id"] == "clinic-1"
    assert parsed["job_id"] == "job-9"
    assert "timestamp" in parsed


def test_rate_limits_on_webhook_and_preview_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-secret")
    monkeypatch.setenv("PREVIEW_SIGNING_SECRET", "preview-secret")
    reset_rate_limiters(webhook_max_requests=2, preview_max_requests=2)

    app = create_app()
    client = TestClient(app)

    try:
        # Preview route: first 2 pass rate limit (return 403 for invalid token), 3rd returns 429
        for _ in range(2):
            res = client.get("/preview/not-a-valid-token")
            assert res.status_code == 403
        limited_preview = client.get("/preview/not-a-valid-token")
        assert limited_preview.status_code == 429
        assert "Retry-After" in limited_preview.headers

        # Webhook route: first 2 pass rate limit (return 403 for bad sig), 3rd returns 429
        for _ in range(2):
            res = client.post("/webhooks/whatsapp", content=b"{}")
            assert res.status_code == 403
        limited_webhook = client.post("/webhooks/whatsapp", content=b"{}")
        assert limited_webhook.status_code == 429
        assert "Retry-After" in limited_webhook.headers
    finally:
        reset_rate_limiters(webhook_max_requests=60, preview_max_requests=30)


def test_unhandled_app_exception_sends_admin_whatsapp_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADMIN_WHATSAPP_PHONE", "+15550009999")
    fake_client = FakeWhatsAppClient()

    app = create_app()
    app.state.whatsapp_client = fake_client

    @app.get("/_test_boom")
    def _boom() -> dict[str, str]:
        raise RuntimeError("boom-unhandled")

    client = TestClient(app, raise_server_exceptions=False)
    res = client.get("/_test_boom")
    assert res.status_code == 500
    assert len(fake_client.sent_messages) == 1
    alert = fake_client.sent_messages[0]
    assert alert["kind"] == "admin_alert"
    assert alert["to"] == "+15550009999"
    assert "boom-unhandled" in alert["reason"]


def test_job_runner_terminal_failure_triggers_admin_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _get_session_factory()
    monkeypatch.setenv("ADMIN_WHATSAPP_PHONE", "+15550008888")

    fake_client = FakeWhatsAppClient()
    registry = JobRegistry()

    def _always_fail(session: Session, job: Job) -> None:
        raise RuntimeError("permanent-crash")

    job_type = f"test_crash_{uuid.uuid4().hex[:8]}"
    registry.register(job_type, _always_fail)

    runner = JobRunner(
        session_factory=factory,
        registry=registry,
        config=WorkerConfig(max_attempts=1, base_delay_seconds=0.0),
        on_terminal_failure=build_job_terminal_failure_alerter(client=fake_client),
    )

    with factory() as session:
        job = SystemJobRepository(session).enqueue(
            job_type=job_type,
            payload={"k": "v"},
            run_at=datetime.now(UTC),
        )
        session.commit()
        job_id = job.id

    try:
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.FAILED
        assert len(fake_client.sent_messages) == 1
        alert = fake_client.sent_messages[0]
        assert alert["kind"] == "admin_alert"
        assert alert["to"] == "+15550008888"
        assert "permanent-crash" in alert["reason"]
    finally:
        with factory() as session:
            session.query(Job).filter(Job.id == job_id).delete()
            session.commit()
