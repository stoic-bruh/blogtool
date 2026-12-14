from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Clinic, Job, JobStatus, Notification, Post, PostStatus
from app.db.repositories import JobRepository
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from whatsapp.client import (
    FakeWhatsAppClient,
    HttpWhatsAppClient,
    WhatsAppConfig,
    load_whatsapp_config,
)
from whatsapp.preview import (
    PreviewTokenError,
    PreviewTokenExpiredError,
    build_preview_url,
    create_preview_token,
    verify_preview_token,
)
from whatsapp.webhook import PREVIEW_CSP_HEADER, compute_webhook_signature, parse_hold_payload
from whatsapp.worker import (
    SEND_ADMIN_ALERT_JOB_TYPE,
    SEND_POST_PREVIEW_JOB_TYPE,
    SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
    SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
    make_send_admin_alert_handler,
    make_send_post_preview_handler,
    make_send_publish_confirmation_handler,
    make_send_publish_failure_alert_handler,
    register_whatsapp_workers,
)
from workers.registry import JobRegistry
from workers.runner import JobRunner

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")


def _get_session_factory() -> sessionmaker[Session]:
    if not TEST_DB_URL:
        pytest.skip("DATABASE_URL / TEST_DATABASE_URL not set")
    engine = create_db_engine(TEST_DB_URL)
    return create_session_factory(engine)


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    factory = _get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _create_clinic(
    session: Session,
    *,
    whatsapp_number: str | None = "+15551234567",
    whatsapp_consent: bool = True,
) -> Clinic:
    clinic = Clinic(
        id=uuid.uuid4(),
        name="Apex Physio Clinic",
        website="https://apex-physio.example.com",
        niche="physiotherapy",
        timezone="Asia/Kolkata",
        whatsapp_number=whatsapp_number or "",
        whatsapp_consent=whatsapp_consent,
        whatsapp_consent_at=datetime.now(UTC) if whatsapp_consent else None,
        bridge_url="https://apex-physio.example.com/bridge.php",
        bridge_secret_encrypted="encrypted-secret-placeholder",
    )
    session.add(clinic)
    session.flush()
    return clinic


def _create_post(
    session: Session,
    clinic_id: uuid.UUID,
    *,
    status: PostStatus = PostStatus.SCHEDULED,
    title: str = "5 Stretches for Lower Back Relief",
    summary: str | None = None,
    sections: list[dict[str, Any]] | None = None,
) -> Post:
    post = Post(
        id=uuid.uuid4(),
        clinic_id=clinic_id,
        title=title,
        slug=f"lower-back-relief-{uuid.uuid4().hex[:8]}",
        status=status.value,
        summary=summary,
        sections=sections or [],
    )
    session.add(post)
    session.flush()
    return post


def _make_job(
    clinic_id: uuid.UUID,
    job_type: str,
    payload: dict[str, Any],
) -> Job:
    return Job(
        id=uuid.uuid4(),
        clinic_id=clinic_id,
        type=job_type,
        payload=payload,
    )


def _sign_body(secret: str, body: bytes) -> str:
    return compute_webhook_signature(secret, body)


def test_load_whatsapp_config() -> None:
    config = load_whatsapp_config(Path("config/whatsapp.yaml"))
    assert config.graph_api_version == "v21.0"
    assert config.language_code
    assert config.templates.preview
    assert config.templates.confirmation
    assert config.templates.failure_alert
    assert config.templates.admin_alert


def test_preview_token_sign_verify_and_expiry() -> None:
    secret = "test-preview-secret"
    clinic_id = uuid.uuid4()
    post_id = uuid.uuid4()
    now = 1_700_000_000

    token = create_preview_token(
        clinic_id=clinic_id,
        post_id=post_id,
        secret=secret,
        now_ts=now,
    )
    claims = verify_preview_token(token, secret=secret, now_ts=now + 3600)
    assert claims.clinic_id == clinic_id
    assert claims.post_id == post_id
    assert claims.exp == now + 48 * 3600

    with pytest.raises(PreviewTokenExpiredError):
        verify_preview_token(token, secret=secret, now_ts=now + 48 * 3600 + 1)

    with pytest.raises(PreviewTokenError):
        create_preview_token(
            clinic_id=clinic_id,
            post_id=post_id,
            secret=secret,
            ttl_seconds=0,
        )

    with pytest.raises(PreviewTokenError):
        build_preview_url(
            clinic_id=clinic_id,
            post_id=post_id,
            base_url="http://insecure.example.com",
            secret=secret,
        )

    tampered = token[:-4] + "AAAA"
    with pytest.raises(PreviewTokenError):
        verify_preview_token(tampered, secret=secret, now_ts=now + 10)


def test_http_client_builds_v21_template_and_text_payloads() -> None:
    captured: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def fake_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        captured.append((url, headers, json.loads(body.decode("utf-8"))))
        return 200, json.dumps({"messages": [{"id": "wamid.test123"}]}).encode("utf-8")

    config = load_whatsapp_config(Path("config/whatsapp.yaml"))
    client = HttpWhatsAppClient(
        access_token="tok_secret",
        phone_number_id="1234567890",
        config=config,
        transport=fake_transport,
    )

    clinic_id = uuid.uuid4()
    post_id = uuid.uuid4()
    hold_payload = f"HOLD:{clinic_id}:{post_id}"

    res1 = client.send_preview(
        to="+15550001111",
        title="Back Pain\nTips",
        summary="Simple     daily\tstretches.",
        preview_url="https://app.example.com/preview/abc",
        hold_payload=hold_payload,
    )
    assert res1.message_id == "wamid.test123"
    url1, headers1, payload1 = captured[0]
    assert url1 == "https://graph.facebook.com/v21.0/1234567890/messages"
    assert headers1["Authorization"] == "Bearer tok_secret"
    assert payload1["type"] == "template"
    assert payload1["template"]["name"] == config.templates.preview
    assert payload1["template"]["language"]["code"] == config.language_code
    components = payload1["template"]["components"]
    assert components[0]["type"] == "body"
    assert len(components[0]["parameters"]) == 3
    assert components[0]["parameters"][0]["text"] == "Back Pain Tips"
    assert components[0]["parameters"][1]["text"] == "Simple daily stretches."
    assert components[1]["type"] == "button"
    assert components[1]["sub_type"] == "quick_reply"
    assert components[1]["parameters"][0]["payload"] == hold_payload

    res2 = client.send_text(to="+15550001111", body="Post placed on hold.")
    assert res2.message_id == "wamid.test123"
    _, _, payload2 = captured[1]
    assert payload2["type"] == "text"
    assert payload2["text"]["body"] == "Post placed on hold."


def test_parse_hold_payload() -> None:
    clinic_id = uuid.uuid4()
    post_id = uuid.uuid4()
    parsed = parse_hold_payload(f"HOLD:{clinic_id}:{post_id}")
    assert parsed == (clinic_id, post_id)
    assert parse_hold_payload("OTHER:123") is None
    assert parse_hold_payload("HOLD:not-a-uuid:also-bad") is None


def test_worker_preview_confirmation_and_consent_enforcement(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PREVIEW_SIGNING_SECRET", "unit-preview-secret")
    monkeypatch.setenv("APP_BASE_URL", "https://clinic-blog.example.com")
    monkeypatch.setenv("ADMIN_WHATSAPP_PHONE", "+15559990000")

    fake_client = FakeWhatsAppClient()

    # Clinic WITH consent
    clinic_ok = _create_clinic(db_session, whatsapp_consent=True)
    post_ok = _create_post(db_session, clinic_ok.id, status=PostStatus.SCHEDULED)

    preview_handler = make_send_post_preview_handler(client=fake_client)
    preview_job = _make_job(
        clinic_ok.id,
        SEND_POST_PREVIEW_JOB_TYPE,
        {"post_id": str(post_ok.id), "summary": "Gentle mobility routine."},
    )
    preview_handler(db_session, preview_job)

    db_session.refresh(post_ok)
    assert post_ok.status == PostStatus.PREVIEW_SENT.value
    assert len(fake_client.sent_messages) == 1
    msg = fake_client.sent_messages[0]
    assert msg["kind"] == "preview"
    assert msg["to"] == clinic_ok.whatsapp_number
    assert msg["hold_payload"] == f"HOLD:{clinic_ok.id}:{post_ok.id}"
    assert str(msg["preview_url"]).startswith("https://clinic-blog.example.com/preview/")

    # Retry is idempotent: no duplicate send
    preview_handler(db_session, preview_job)
    assert len(fake_client.sent_messages) == 1

    notif = (
        db_session.query(Notification)
        .filter(
            Notification.clinic_id == clinic_ok.id,
            Notification.post_id == post_ok.id,
        )
        .first()
    )
    assert notif is not None
    assert notif.type == SEND_POST_PREVIEW_JOB_TYPE

    # Confirmation
    confirm_handler = make_send_publish_confirmation_handler(client=fake_client)
    confirm_job = _make_job(
        clinic_ok.id,
        SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
        {"post_id": str(post_ok.id), "public_url": "https://apex.example.com/blog/back"},
    )
    confirm_handler(db_session, confirm_job)
    assert fake_client.sent_messages[-1]["kind"] == "confirmation"
    assert fake_client.sent_messages[-1]["public_url"] == "https://apex.example.com/blog/back"

    # Clinic WITHOUT consent: preview & confirmation skipped, failure alert goes ONLY to admin
    clinic_no = _create_clinic(db_session, whatsapp_consent=False)
    post_no = _create_post(db_session, clinic_no.id, status=PostStatus.SCHEDULED)

    before_count = len(fake_client.sent_messages)
    preview_handler(
        db_session,
        _make_job(clinic_no.id, SEND_POST_PREVIEW_JOB_TYPE, {"post_id": str(post_no.id)}),
    )
    assert len(fake_client.sent_messages) == before_count

    fail_handler = make_send_publish_failure_alert_handler(client=fake_client)
    fail_handler(
        db_session,
        _make_job(
            clinic_no.id,
            SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
            {"post_id": str(post_no.id), "error": "Bridge HTTP 502"},
        ),
    )
    assert len(fake_client.sent_messages) == before_count + 1
    assert fake_client.sent_messages[-1]["kind"] == "failure_alert"
    assert fake_client.sent_messages[-1]["to"] == "+15559990000"

    # Admin alert
    admin_handler = make_send_admin_alert_handler(client=fake_client)
    admin_handler(
        db_session,
        _make_job(
            clinic_no.id,
            SEND_ADMIN_ALERT_JOB_TYPE,
            {"post_id": str(post_no.id), "reason": "held_for_review", "flags": ["dosage"]},
        ),
    )
    assert fake_client.sent_messages[-1]["kind"] == "admin_alert"
    assert fake_client.sent_messages[-1]["to"] == "+15559990000"


def test_job_registry_and_runner_whatsapp_integration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _get_session_factory()
    monkeypatch.setenv("PREVIEW_SIGNING_SECRET", "runner-preview-secret")
    monkeypatch.setenv("APP_BASE_URL", "https://clinic-blog.example.com")

    fake_client = FakeWhatsAppClient()
    registry = JobRegistry()
    register_whatsapp_workers(registry, client=fake_client)
    runner = JobRunner(session_factory=factory, registry=registry)

    with factory() as session:
        clinic = _create_clinic(session, whatsapp_consent=True)
        post = _create_post(session, clinic.id, status=PostStatus.SCHEDULED)
        JobRepository(session).enqueue(
            clinic_id=clinic.id,
            job_type=SEND_POST_PREVIEW_JOB_TYPE,
            payload={"post_id": str(post.id)},
        )
        session.commit()
        clinic_id = clinic.id
        post_id = post.id

    try:
        processed = runner.run_once()
        assert processed is not None
        assert processed.status == JobStatus.COMPLETED
        assert len(fake_client.sent_messages) == 1
        assert fake_client.sent_messages[0]["kind"] == "preview"

        with factory() as session:
            refreshed = session.query(Post).filter(Post.id == post_id).one()
            assert refreshed.status == PostStatus.PREVIEW_SENT.value
    finally:
        with factory() as session:
            session.query(Notification).filter(Notification.clinic_id == clinic_id).delete()
            session.query(Job).filter(Job.clinic_id == clinic_id).delete()
            session.query(Post).filter(Post.clinic_id == clinic_id).delete()
            session.query(Clinic).filter(Clinic.id == clinic_id).delete()
            session.commit()


def test_webhook_handshake_forged_rejection_hold_and_preview_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _get_session_factory()
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "verify-me-123")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "super-app-secret")
    monkeypatch.setenv("PREVIEW_SIGNING_SECRET", "preview-secret-xyz")

    fake_client = FakeWhatsAppClient()
    app = create_app()
    app.state.session_factory = factory
    app.state.whatsapp_client = fake_client

    client = TestClient(app)

    # 1. GET verification handshake
    ok_res = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "verify-me-123",
            "hub.challenge": "987654321",
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.text == "987654321"

    bad_res = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "987654321",
        },
    )
    assert bad_res.status_code == 403

    # Seed clinic + post in DB (including XSS payload in summary/sections)
    with factory() as session:
        clinic = _create_clinic(session, whatsapp_consent=True)
        post = _create_post(
            session,
            clinic.id,
            status=PostStatus.PREVIEW_SENT,
            summary="<script>alert('xss')</script>",
            sections=[
                {
                    "h2": "Overview <b>safe</b>",
                    "body_markdown": "<img src=x onerror=alert(1)>",
                }
            ],
        )
        session.commit()
        clinic_id = clinic.id
        post_id = post.id

    try:
        # 2. Preview page valid / XSS auto-escaped / CSP header / tampered / expired
        token = create_preview_token(
            clinic_id=clinic_id,
            post_id=post_id,
            secret="preview-secret-xyz",
        )
        preview_res = client.get(f"/preview/{token}")
        assert preview_res.status_code == 200
        assert preview_res.headers.get("Content-Security-Policy") == PREVIEW_CSP_HEADER
        assert "5 Stretches for Lower Back Relief" in preview_res.text
        assert "<script>alert('xss')</script>" not in preview_res.text
        assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in preview_res.text
        assert "<img src=x onerror=alert(1)>" not in preview_res.text
        assert "&lt;img src=x onerror=alert(1)&gt;" in preview_res.text

        bad_preview = client.get(f"/preview/{token}tampered")
        assert bad_preview.status_code == 403

        expired_token = create_preview_token(
            clinic_id=clinic_id,
            post_id=post_id,
            secret="preview-secret-xyz",
            now_ts=int(time.time()) - 49 * 3600,
        )
        expired_res = client.get(f"/preview/{expired_token}")
        assert expired_res.status_code == 410

        now_ts = int(time.time())

        # 3. Forged POST webhook rejected
        webhook_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "15551234567",
                                        "timestamp": str(now_ts),
                                        "type": "button",
                                        "button": {
                                            "payload": f"HOLD:{clinic_id}:{post_id}",
                                            "text": "HOLD",
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }
        raw_body = json.dumps(webhook_payload).encode("utf-8")
        forged_res = client.post(
            "/webhooks/whatsapp",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": "sha256=" + "0" * 64,
            },
        )
        assert forged_res.status_code == 403

        # 3b. Unauthorized sender HOLD rejected
        unauth_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "19998887777",
                                        "timestamp": str(now_ts),
                                        "type": "button",
                                        "button": {
                                            "payload": f"HOLD:{clinic_id}:{post_id}",
                                            "text": "HOLD",
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }
        raw_unauth = json.dumps(unauth_payload).encode("utf-8")
        unauth_res = client.post(
            "/webhooks/whatsapp",
            content=raw_unauth,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": _sign_body("super-app-secret", raw_unauth),
            },
        )
        assert unauth_res.status_code == 200
        assert unauth_res.json() == {"status": "ignored"}

        # 3c. Stale webhook timestamp (>300s old) rejected
        stale_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "15551234567",
                                        "timestamp": str(now_ts - 600),
                                        "type": "button",
                                        "button": {
                                            "payload": f"HOLD:{clinic_id}:{post_id}",
                                            "text": "HOLD",
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }
        raw_stale = json.dumps(stale_payload).encode("utf-8")
        stale_res = client.post(
            "/webhooks/whatsapp",
            content=raw_stale,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": _sign_body("super-app-secret", raw_stale),
            },
        )
        assert stale_res.status_code == 200
        assert stale_res.json() == {"status": "ignored"}

        # Post must still be PREVIEW_SENT
        with factory() as session:
            row = session.query(Post).filter(Post.id == post_id).one()
            assert row.status == PostStatus.PREVIEW_SENT.value

        # 4. Valid signed HOLD webhook transitions post to ON_HOLD and sends confirmation text
        valid_sig = _sign_body("super-app-secret", raw_body)
        hold_res = client.post(
            "/webhooks/whatsapp",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": valid_sig,
            },
        )
        assert hold_res.status_code == 200

        with factory() as session:
            row = session.query(Post).filter(Post.id == post_id).one()
            assert row.status == PostStatus.ON_HOLD.value
            notif_count_after_first = (
                session.query(Notification)
                .filter(Notification.clinic_id == clinic_id, Notification.post_id == post_id)
                .count()
            )
            assert notif_count_after_first == 1

        sent_count_after_first = len(fake_client.sent_messages)
        assert any(
            m["kind"] == "text" and m["to"] == "15551234567" for m in fake_client.sent_messages
        )

        # 5. Re-delivering HOLD (interactive format) is idempotent: no new message or notification
        interactive_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "15551234567",
                                        "timestamp": str(now_ts),
                                        "type": "interactive",
                                        "interactive": {
                                            "type": "button_reply",
                                            "button_reply": {
                                                "id": f"HOLD:{clinic_id}:{post_id}",
                                                "title": "HOLD",
                                            },
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }
        raw_interactive = json.dumps(interactive_payload).encode("utf-8")
        idem_res = client.post(
            "/webhooks/whatsapp",
            content=raw_interactive,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": _sign_body("super-app-secret", raw_interactive),
            },
        )
        assert idem_res.status_code == 200
        assert len(fake_client.sent_messages) == sent_count_after_first

        with factory() as session:
            notif_count_after_dup = (
                session.query(Notification)
                .filter(Notification.clinic_id == clinic_id, Notification.post_id == post_id)
                .count()
            )
            assert notif_count_after_dup == notif_count_after_first
    finally:
        with factory() as session:
            session.query(Notification).filter(Notification.clinic_id == clinic_id).delete()
            session.query(Post).filter(Post.clinic_id == clinic_id).delete()
            session.query(Clinic).filter(Clinic.id == clinic_id).delete()
            session.commit()


@pytest.mark.e2e
def test_live_meta_test_number_preview() -> None:
    if os.getenv("RUN_LIVE_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_TESTS=1 to run live Meta WhatsApp test")

    access_token = os.getenv("WHATSAPP_ACCESS_TOKEN")
    phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
    recipient = os.getenv("WHATSAPP_TEST_RECIPIENT")
    if not (access_token and phone_number_id and recipient):
        pytest.skip(
            "Missing WHATSAPP_ACCESS_TOKEN, WHATSAPP_PHONE_NUMBER_ID, or WHATSAPP_TEST_RECIPIENT"
        )

    config: WhatsAppConfig = load_whatsapp_config(Path("config/whatsapp.yaml"))
    client = HttpWhatsAppClient(
        access_token=access_token,
        phone_number_id=phone_number_id,
        config=config,
    )
    result = client.send_preview(
        to=recipient,
        title="Live Test: 5 Stretches for Lower Back Relief",
        summary="A quick preview test from the autonomous clinic blog.",
        preview_url="https://example.com/preview/test",
        hold_payload=f"HOLD:{uuid.uuid4()}:{uuid.uuid4()}",
    )
    assert result.message_id
