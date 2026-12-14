from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.clinic_profile import encrypt_bridge_secret
from app.db.models import (
    Clinic,
    ContentPlan,
    Job,
    JobStatus,
    LLMUsage,
    Notification,
    PlanItem,
    Post,
    PostStatus,
    PostVersion,
    PublishLog,
)
from app.db.repositories import JobRepository
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.rate_limit import reset_rate_limiters
from publish.publisher import PublishPayload, PublishResult, UnpublishResult, VerifyResult
from publish.worker import (
    PUBLISH_POST_JOB_TYPE,
    make_publish_post_handler,
)
from whatsapp.client import FakeWhatsAppClient
from whatsapp.preview import create_preview_token
from whatsapp.webhook import PREVIEW_CSP_HEADER
from whatsapp.worker import (
    SEND_POST_PREVIEW_JOB_TYPE,
    SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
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


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _StubPublisher:
    """In-process fallback publisher used only if PHP CLI is not installed."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/")

    def publish(self, payload: PublishPayload) -> PublishResult:
        return PublishResult(
            slug=payload.slug,
            url=f"{self._base_url}/blog/{payload.slug}.html",
            action="publish",
        )

    def update(self, payload: PublishPayload) -> PublishResult:
        return self.publish(payload)

    def unpublish(self, slug: str) -> UnpublishResult:
        return UnpublishResult(slug=slug, removed=True)

    def verify(self, slug: str) -> VerifyResult:
        return VerifyResult(
            slug=slug,
            url=f"{self._base_url}/blog/{slug}.html",
            exists=True,
            status_code=200,
        )


@pytest.mark.e2e
def test_offline_full_flow_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline E2E: encrypted clinic -> preview -> live/stub publish -> confirmation."""
    factory = _get_session_factory()
    reset_rate_limiters(webhook_max_requests=60, preview_max_requests=30)

    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("BRIDGE_ENCRYPTION_KEY", fernet_key)
    monkeypatch.setenv("PREVIEW_SIGNING_SECRET", "e2e-preview-secret")
    monkeypatch.setenv("APP_BASE_URL", "https://clinic-blog.example.com")
    monkeypatch.setenv("ADMIN_WHATSAPP_PHONE", "+15559990000")

    clinic_id = uuid.uuid4()
    bridge_secret = "e2e-bridge-shared-secret"
    encrypted_secret = encrypt_bridge_secret(bridge_secret)

    php_bin = shutil.which("php")
    php_proc: subprocess.Popen[bytes] | None = None
    use_real_php = False
    bridge_url = "https://e2e-clinic.example.com/bridge.php"
    website_url = "https://e2e-clinic.example.com"

    if php_bin and Path("bridge/bridge.php").exists():
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        nonce_dir = outside_dir / "nonces"
        nonce_dir.mkdir()
        state_dir = outside_dir / "state"
        state_dir.mkdir()
        docroot = tmp_path / "docroot"
        docroot.mkdir()
        shutil.copy2("bridge/bridge.php", docroot / "bridge.php")
        template_outside = outside_dir / "template.html"
        if Path("bridge/template.html").exists():
            shutil.copy2("bridge/template.html", template_outside)
        secret_file = outside_dir / "bridge_secret.txt"
        secret_file.write_text(bridge_secret, encoding="utf-8")

        port = _find_free_port()
        base_url = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env["CLINIC_BRIDGE_SECRET_FILE"] = str(secret_file)
        env["CLINIC_BRIDGE_CLINIC_ID"] = str(clinic_id)
        env["CLINIC_BRIDGE_NONCE_DIR"] = str(nonce_dir)
        env["CLINIC_BRIDGE_STATE_DIR"] = str(state_dir)
        env["CLINIC_BRIDGE_DOCROOT"] = str(docroot)
        env["CLINIC_BRIDGE_TEMPLATE"] = str(template_outside)
        env["CLINIC_BRIDGE_BASE_URL"] = base_url
        php_proc = subprocess.Popen(
            [php_bin, "-S", f"127.0.0.1:{port}", "-t", str(docroot)],
            cwd=str(docroot),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.5)
        if php_proc.poll() is None:
            use_real_php = True
            website_url = base_url
            bridge_url = f"{website_url}/bridge.php"

    fake_wa = FakeWhatsAppClient()
    registry = JobRegistry()
    register_whatsapp_workers(registry, client=fake_wa)

    if use_real_php:
        registry.register(
            PUBLISH_POST_JOB_TYPE,
            make_publish_post_handler(allow_private_hosts=True),
        )
    else:
        stub_pub = _StubPublisher(website_url)
        monkeypatch.setattr("publish.worker.verify_live_page", lambda *args, **kwargs: None)
        registry.register(
            PUBLISH_POST_JOB_TYPE,
            make_publish_post_handler(
                publisher_factory=lambda _session, _clinic_id: stub_pub,
                allow_private_hosts=True,
            ),
        )

    runner = JobRunner(session_factory=factory, registry=registry)
    post_id = uuid.uuid4()

    with factory() as session:
        clinic = Clinic(
            id=clinic_id,
            name="E2E Spine & Physio Clinic",
            website=website_url,
            niche="physiotherapy",
            timezone="Asia/Kolkata",
            whatsapp_number="+15551234567",
            whatsapp_consent=True,
            whatsapp_consent_at=datetime.now(UTC),
            bridge_url=bridge_url,
            bridge_secret_encrypted=encrypted_secret,
        )
        post = Post(
            id=post_id,
            clinic_id=clinic_id,
            title="Evidence-Based Exercises for Lower Back Pain",
            slug=f"lower-back-pain-{uuid.uuid4().hex[:6]}",
            status=PostStatus.SCHEDULED.value,
            summary="Gentle daily mobility exercises supported by physiotherapy guidelines.",
            meta_description="Gentle daily mobility exercises for lower back pain relief.",
            sections=[
                {
                    "heading": "Why Gentle Mobility Helps",
                    "body": "Controlled movement reduces stiffness and supports recovery.",
                }
            ],
        )
        session.add_all([clinic, post])
        session.flush()

        JobRepository(session).enqueue(
            clinic_id=clinic_id,
            job_type=SEND_POST_PREVIEW_JOB_TYPE,
            payload={"post_id": str(post_id)},
            run_at=datetime.now(UTC),
        )
        session.commit()

    try:
        # 1. Process preview job
        preview_res = runner.run_once()
        assert preview_res is not None
        assert preview_res.job_type == SEND_POST_PREVIEW_JOB_TYPE
        assert any(m["kind"] == "preview" for m in fake_wa.sent_messages)

        # 2. Verify HTML preview page renders with CSP header
        app = create_app()
        app.state.session_factory = factory
        app.state.whatsapp_client = fake_wa
        http_client = TestClient(app)

        token = create_preview_token(
            clinic_id=clinic_id,
            post_id=post_id,
            secret="e2e-preview-secret",
        )
        page = http_client.get(f"/preview/{token}")
        assert page.status_code == 200
        assert page.headers.get("Content-Security-Policy") == PREVIEW_CSP_HEADER
        assert "Evidence-Based Exercises for Lower Back Pain" in page.text

        # 3. Enqueue & run publish_post -> automatically enqueues send_publish_confirmation
        with factory() as session:
            JobRepository(session).enqueue(
                clinic_id=clinic_id,
                job_type=PUBLISH_POST_JOB_TYPE,
                payload={"post_id": str(post_id)},
                run_at=datetime.now(UTC),
            )
            session.commit()

        pub_res = runner.run_once()
        assert pub_res is not None
        assert pub_res.job_type == PUBLISH_POST_JOB_TYPE
        assert pub_res.status == JobStatus.COMPLETED, pub_res.last_error

        confirm_res = runner.run_once()
        if confirm_res is None:
            with factory() as session:
                logs = session.query(PublishLog).filter(PublishLog.clinic_id == clinic_id).all()
                details = [(entry.result, entry.detail) for entry in logs]
                pytest.fail(f"No confirmation job enqueued; publish_logs={details}")
        assert confirm_res.job_type == SEND_PUBLISH_CONFIRMATION_JOB_TYPE

        # 4. Assert final DB state & WhatsApp confirmation
        with factory() as session:
            final_post = session.query(Post).filter(Post.id == post_id).one()
            assert final_post.status == PostStatus.PUBLISHED.value
            assert final_post.public_url is not None

        assert any(m["kind"] == "confirmation" for m in fake_wa.sent_messages)
    finally:
        if php_proc is not None:
            php_proc.terminate()
            php_proc.wait(timeout=5)
        with factory() as session:
            session.query(Notification).filter(Notification.clinic_id == clinic_id).delete()
            session.query(PublishLog).filter(PublishLog.clinic_id == clinic_id).delete()
            session.query(PostVersion).filter(PostVersion.clinic_id == clinic_id).delete()
            session.query(Job).filter(Job.clinic_id == clinic_id).delete()
            session.query(LLMUsage).filter(LLMUsage.clinic_id == clinic_id).delete()
            session.query(Post).filter(Post.clinic_id == clinic_id).delete()
            session.query(PlanItem).filter(PlanItem.clinic_id == clinic_id).delete()
            session.query(ContentPlan).filter(ContentPlan.clinic_id == clinic_id).delete()
            session.query(Clinic).filter(Clinic.id == clinic_id).delete()
            session.commit()
