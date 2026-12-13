from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    Clinic,
    Job,
    JobStatus,
    Notification,
    Post,
    PostStatus,
    PublishLog,
)
from app.db.repositories import JobRepository
from app.db.session import create_db_engine, create_session_factory, get_database_url
from publish.publisher import (
    BridgeHttpError,
    PublishPayload,
    PublishResult,
    UnpublishResult,
    VerifyResult,
)
from publish.worker import (
    MAX_VERIFY_BYTES,
    PUBLISH_CONFIRMATION_NOTIFICATION,
    PUBLISH_FAILURE_ALERT_NOTIFICATION,
    PUBLISH_POST_JOB_TYPE,
    PUBLISH_RETRY_DELAYS_SECONDS,
    SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
    SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
    LivePageVerificationError,
    enqueue_publish_post,
    make_publish_post_handler,
    register_publish_worker,
    verify_live_page,
)
from workers.registry import JobRegistry
from workers.runner import JobRunner, WorkerConfig


class _FakePublisher:
    def __init__(
        self,
        *,
        result_url: str = "",
        fail_count: int = 0,
        error: Exception | None = None,
    ) -> None:
        self.result_url = result_url
        self.fail_count = fail_count
        self.error = error or BridgeHttpError(502, "bridge returned 502")
        self.calls: list[PublishPayload] = []

    def publish(self, payload: PublishPayload) -> PublishResult:
        self.calls.append(payload)
        if len(self.calls) <= self.fail_count:
            raise self.error
        return PublishResult(
            slug=payload.slug,
            url=self.result_url,
            action="publish",
            ok=True,
        )

    def update(self, payload: PublishPayload) -> PublishResult:
        return self.publish(payload)

    def unpublish(self, slug: str) -> UnpublishResult:
        return UnpublishResult(slug=slug, removed=True, ok=True)

    def verify(self, slug: str) -> VerifyResult:
        return VerifyResult(slug=slug, url=self.result_url, exists=True, status_code=200)


class _TestPageServer:
    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, dict[str, str], str]] = {}
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                route = server_ref.routes.get(self.path)
                if route is None:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"Not found")
                    return
                status_code, headers, body = route
                self.send_response(status_code)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self._httpd.server_address[:2]
        host_str = host.decode("ascii") if isinstance(host, bytes) else host
        self.base_url = f"http://{host_str}:{port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def set_route(
        self,
        path: str,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        body: str = "",
    ) -> None:
        self.routes[path] = (status, headers or {"Content-Type": "text/html"}, body)

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)


@pytest.fixture
def page_server() -> Generator[_TestPageServer, None, None]:
    server = _TestPageServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture(scope="module")
def db_engine() -> Generator[Engine, None, None]:
    db_url = os.environ.get("TEST_DATABASE_URL") or get_database_url()
    engine = create_db_engine(db_url)
    try:
        with engine.connect():
            pass
    except OperationalError as exc:
        if os.environ.get("ALLOW_DB_SKIP") == "1":
            pytest.skip(f"Database unavailable: {exc}")
        raise
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


def _create_clinic_and_post(
    session: Session,
    *,
    website: str,
    status: PostStatus = PostStatus.SCHEDULED,
    paused: bool = False,
    title: str = "Physiotherapy for Lower Back Pain",
    slug: str = "physiotherapy-lower-back-pain",
) -> tuple[Clinic, Post]:
    clinic = Clinic(
        id=uuid.uuid4(),
        name="Harbour Physio Clinic",
        website=website,
        niche="physiotherapy",
        timezone="UTC",
        paused=paused,
        whatsapp_number="+14155550101",
        whatsapp_consent=True,
        bridge_url=f"{website.rstrip('/')}/bridge.php",
        bridge_secret_encrypted="encrypted-placeholder",
        profile={},
    )
    session.add(clinic)
    session.flush()

    post = Post(
        id=uuid.uuid4(),
        clinic_id=clinic.id,
        status=status.value,
        version=1,
        title=title,
        slug=slug,
        meta_description="Evidence-based physiotherapy guide for lower back pain.",
        h1=title,
        summary="A concise guide to managing lower back pain.",
        sections=[
            {
                "heading": "What Causes Lower Back Pain",
                "body": "Mechanical strain and prolonged sitting are common triggers.",
            }
        ],
        faqs=[
            {
                "question": "How long does recovery take?",
                "answer": "Many cases improve within a few weeks of guided movement.",
            }
        ],
        internal_links=[],
        cta={},
        claims=[],
        scorecard={},
    )
    session.add(post)
    session.flush()
    return clinic, post


def _cleanup_clinic(session_factory: sessionmaker[Session], clinic_id: uuid.UUID) -> None:
    with session_factory() as session:
        session.execute(delete(PublishLog).where(PublishLog.clinic_id == clinic_id))
        session.execute(delete(Notification).where(Notification.clinic_id == clinic_id))
        session.execute(delete(Job).where(Job.clinic_id == clinic_id))
        session.execute(delete(Post).where(Post.clinic_id == clinic_id))
        session.execute(delete(Clinic).where(Clinic.id == clinic_id))
        session.commit()


def test_verify_live_page_follows_redirects_and_checks_title_and_canonical(
    page_server: _TestPageServer,
) -> None:
    final_url = f"{page_server.base_url}/blog/final-article"
    page_server.set_route(
        "/old-slug",
        status=301,
        headers={"Location": "/blog/intermediate"},
    )
    page_server.set_route(
        "/blog/intermediate",
        status=302,
        headers={"Location": "/blog/final-article"},
    )
    page_server.set_route(
        "/blog/final-article",
        status=200,
        body=(
            "<!doctype html><html><head>"
            "<title>Physiotherapy for Lower Back Pain | Harbour Physio</title>"
            f'<link rel="canonical" href="{final_url}">'
            "</head><body><h1>Physiotherapy for Lower Back Pain</h1>"
            "<svg><title>Ignored SVG Title</title></svg></body></html>"
        ),
    )

    verified = verify_live_page(
        url=f"{page_server.base_url}/old-slug",
        expected_title="Physiotherapy for Lower Back Pain",
        expected_canonical_url=final_url,
        allow_private_hosts=True,
    )
    assert verified.final_url == final_url
    assert verified.status_code == 200
    assert "Physiotherapy for Lower Back Pain" in verified.title
    assert "Ignored SVG Title" not in verified.title
    assert verified.canonical_url == final_url


def test_verify_live_page_rejects_title_or_canonical_mismatch(
    page_server: _TestPageServer,
) -> None:
    bad_title_url = f"{page_server.base_url}/blog/bad-title"
    page_server.set_route(
        "/blog/bad-title",
        status=200,
        body=(
            "<html><head><title>Unrelated Page</title>"
            f'<link rel="canonical" href="{bad_title_url}">'
            "</head><body></body></html>"
        ),
    )
    with pytest.raises(LivePageVerificationError, match="title"):
        verify_live_page(
            url=bad_title_url,
            expected_title="Expected Post Title",
            expected_canonical_url=bad_title_url,
            allow_private_hosts=True,
        )

    bad_canonical_url = f"{page_server.base_url}/blog/bad-canonical"
    page_server.set_route(
        "/blog/bad-canonical",
        status=200,
        body=(
            "<html><head><title>Expected Post Title</title>"
            '<link rel="canonical" href="https://other.example/wrong">'
            "</head><body></body></html>"
        ),
    )
    with pytest.raises(LivePageVerificationError, match="canonical"):
        verify_live_page(
            url=bad_canonical_url,
            expected_title="Expected Post Title",
            expected_canonical_url=bad_canonical_url,
            allow_private_hosts=True,
        )


def test_verify_live_page_rejects_ssrf_schemes_private_ips_and_oversized_response(
    page_server: _TestPageServer,
) -> None:
    # Reject non-http/https schemes such as file://
    with pytest.raises(LivePageVerificationError, match="Unsupported URL scheme"):
        verify_live_page(
            url="file:///etc/passwd",
            expected_title="Anything",
        )

    # Reject loopback / private IP by default (allow_private_hosts=False)
    page_server.set_route(
        "/blog/private-test",
        status=200,
        body=(
            "<html><head><title>Private Page</title>"
            f'<link rel="canonical" href="{page_server.base_url}/blog/private-test">'
            "</head><body></body></html>"
        ),
    )
    with pytest.raises(LivePageVerificationError, match="non-public IP"):
        verify_live_page(
            url=f"{page_server.base_url}/blog/private-test",
            expected_title="Private Page",
        )

    # Reject oversized response bodies (> MAX_VERIFY_BYTES)
    oversized_url = f"{page_server.base_url}/blog/oversized"
    oversized_body = (
        "<html><head><title>Oversized Post</title>"
        f'<link rel="canonical" href="{oversized_url}">'
        "</head><body>" + ("a" * (MAX_VERIFY_BYTES + 1024)) + "</body></html>"
    )
    page_server.set_route(
        "/blog/oversized",
        status=200,
        body=oversized_body,
    )
    with pytest.raises(LivePageVerificationError, match="exceeded"):
        verify_live_page(
            url=oversized_url,
            expected_title="Oversized Post",
            expected_canonical_url=oversized_url,
            allow_private_hosts=True,
        )


def test_publish_worker_follows_redirect_marks_published_and_queues_confirmation(
    session_factory: sessionmaker[Session],
    page_server: _TestPageServer,
) -> None:
    final_url = f"{page_server.base_url}/blog/physiotherapy-lower-back-pain"
    redirect_url = f"{page_server.base_url}/redirect/physiotherapy-lower-back-pain"
    page_server.set_route(
        "/redirect/physiotherapy-lower-back-pain",
        status=301,
        headers={"Location": "/blog/physiotherapy-lower-back-pain"},
    )
    page_server.set_route(
        "/blog/physiotherapy-lower-back-pain",
        status=200,
        body=(
            "<html><head>"
            "<title>Physiotherapy for Lower Back Pain | Harbour Physio Clinic</title>"
            f'<link rel="canonical" href="{final_url}">'
            "</head><body><p>Live content</p></body></html>"
        ),
    )

    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    fake_publisher = _FakePublisher(result_url=redirect_url)

    with session_factory() as session:
        clinic, post = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=PostStatus.SCHEDULED,
        )
        enqueue_publish_post(
            JobRepository(session),
            clinic_id=clinic.id,
            post_id=post.id,
            run_at=now,
            version=post.version,
        )
        session.commit()
        clinic_id, post_id = clinic.id, post.id

    try:
        registry = JobRegistry()
        register_publish_worker(
            registry,
            publisher_factory=lambda _session, _clinic_id: fake_publisher,
            now_fn=lambda: now,
            allow_private_hosts=True,
        )
        runner = JobRunner(
            session_factory=session_factory,
            registry=registry,
            config=WorkerConfig(),
            clock=lambda: now,
        )
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.COMPLETED
        assert len(fake_publisher.calls) == 1

        with session_factory() as session:
            refreshed = session.execute(
                select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id)
            ).scalar_one()
            assert refreshed.status == PostStatus.PUBLISHED.value
            assert refreshed.public_url == final_url

            notifications = (
                session.execute(
                    select(Notification).where(
                        Notification.clinic_id == clinic_id,
                        Notification.post_id == post_id,
                    )
                )
                .scalars()
                .all()
            )
            assert len(notifications) == 1
            assert notifications[0].type == PUBLISH_CONFIRMATION_NOTIFICATION

            confirm_jobs = (
                session.execute(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type == SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
                    )
                )
                .scalars()
                .all()
            )
            assert len(confirm_jobs) == 1
            assert confirm_jobs[0].payload["public_url"] == final_url
    finally:
        _cleanup_clinic(session_factory, clinic_id)


@pytest.mark.parametrize(
    ("status", "paused"),
    [
        (PostStatus.ON_HOLD, False),
        (PostStatus.HELD_FOR_REVIEW, False),
        (PostStatus.SCHEDULED, True),
    ],
)
def test_held_post_or_paused_clinic_never_publishes(
    session_factory: sessionmaker[Session],
    page_server: _TestPageServer,
    status: PostStatus,
    paused: bool,
) -> None:
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    fake_publisher = _FakePublisher(result_url=f"{page_server.base_url}/blog/should-not-publish")

    with session_factory() as session:
        clinic, post = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=status,
            paused=paused,
        )
        enqueue_publish_post(
            JobRepository(session),
            clinic_id=clinic.id,
            post_id=post.id,
            run_at=now,
            version=post.version,
        )
        session.commit()
        clinic_id, post_id = clinic.id, post.id

    try:
        registry = JobRegistry()
        registry.register(
            PUBLISH_POST_JOB_TYPE,
            make_publish_post_handler(
                publisher_factory=lambda _session, _clinic_id: fake_publisher,
                now_fn=lambda: now,
                allow_private_hosts=True,
            ),
        )
        runner = JobRunner(
            session_factory=session_factory,
            registry=registry,
            config=WorkerConfig(),
            clock=lambda: now,
        )
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.COMPLETED
        assert fake_publisher.calls == []

        with session_factory() as session:
            refreshed = session.execute(
                select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id)
            ).scalar_one()
            assert refreshed.status == status.value
            assert refreshed.public_url is None

            queued_followups = (
                session.execute(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.status == JobStatus.QUEUED.value,
                    )
                )
                .scalars()
                .all()
            )
            assert queued_followups == []
    finally:
        _cleanup_clinic(session_factory, clinic_id)


def test_publish_worker_retries_5m_30m_2h_then_marks_failed_and_alerts(
    session_factory: sessionmaker[Session],
    page_server: _TestPageServer,
) -> None:
    current_time = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    fake_publisher = _FakePublisher(
        result_url=f"{page_server.base_url}/blog/failing-post",
        fail_count=10,
    )

    with session_factory() as session:
        clinic, post = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=PostStatus.PREVIEW_SENT,
        )
        enqueue_publish_post(
            JobRepository(session),
            clinic_id=clinic.id,
            post_id=post.id,
            run_at=current_time,
            version=post.version,
        )
        session.commit()
        clinic_id, post_id = clinic.id, post.id

    try:
        registry = JobRegistry()
        register_publish_worker(
            registry,
            publisher_factory=lambda _session, _clinic_id: fake_publisher,
            now_fn=lambda: current_time,
            allow_private_hosts=True,
        )
        runner = JobRunner(
            session_factory=session_factory,
            registry=registry,
            config=WorkerConfig(),
            clock=lambda: current_time,
        )

        # Attempts 0, 1, 2 should schedule retries at +5m, +30m, +2h.
        for retry_index, expected_delay in enumerate(PUBLISH_RETRY_DELAYS_SECONDS, start=1):
            exec_result = runner.run_once()
            assert exec_result is not None
            assert exec_result.status == JobStatus.COMPLETED

            with session_factory() as session:
                refreshed = session.execute(
                    select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id)
                ).scalar_one()
                assert refreshed.status == PostStatus.PREVIEW_SENT.value

                next_jobs = (
                    session.execute(
                        select(Job).where(
                            Job.clinic_id == clinic_id,
                            Job.type == PUBLISH_POST_JOB_TYPE,
                            Job.status == JobStatus.QUEUED.value,
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(next_jobs) == 1
                assert next_jobs[0].payload["retry_count"] == retry_index
                expected_run_at = current_time + timedelta(seconds=expected_delay)
                assert next_jobs[0].run_at == expected_run_at

            current_time = current_time + timedelta(seconds=expected_delay)

        # Final attempt (retry_count == 3) exhausts retries -> FAILED + alert.
        final_result = runner.run_once()
        assert final_result is not None
        assert final_result.status == JobStatus.COMPLETED
        assert len(fake_publisher.calls) == 4

        with session_factory() as session:
            refreshed = session.execute(
                select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id)
            ).scalar_one()
            assert refreshed.status == PostStatus.FAILED.value

            remaining_publish_jobs = (
                session.execute(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type == PUBLISH_POST_JOB_TYPE,
                        Job.status == JobStatus.QUEUED.value,
                    )
                )
                .scalars()
                .all()
            )
            assert remaining_publish_jobs == []

            alert_jobs = (
                session.execute(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type == SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
                    )
                )
                .scalars()
                .all()
            )
            assert len(alert_jobs) == 1
            assert alert_jobs[0].payload["post_id"] == str(post_id)

            alert_notifications = (
                session.execute(
                    select(Notification).where(
                        Notification.clinic_id == clinic_id,
                        Notification.post_id == post_id,
                        Notification.type == PUBLISH_FAILURE_ALERT_NOTIFICATION,
                    )
                )
                .scalars()
                .all()
            )
            assert len(alert_notifications) == 1
    finally:
        _cleanup_clinic(session_factory, clinic_id)


def test_publish_worker_cross_tenant_isolation_fails_job(
    session_factory: sessionmaker[Session],
    page_server: _TestPageServer,
) -> None:
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    fake_publisher = _FakePublisher(
        result_url=f"{page_server.base_url}/blog/physiotherapy-lower-back-pain"
    )

    with session_factory() as session:
        clinic_a, _post_a = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=PostStatus.SCHEDULED,
            slug="clinic-a-post",
        )
        clinic_b, post_b = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=PostStatus.SCHEDULED,
            slug="clinic-b-post",
        )
        # Enqueue a job scoped to clinic A targeting clinic B's post.
        enqueue_publish_post(
            JobRepository(session),
            clinic_id=clinic_a.id,
            post_id=post_b.id,
            run_at=now,
            version=post_b.version,
        )
        session.commit()
        clinic_a_id, clinic_b_id, post_b_id = clinic_a.id, clinic_b.id, post_b.id

    try:
        registry = JobRegistry()
        register_publish_worker(
            registry,
            publisher_factory=lambda _session, _clinic_id: fake_publisher,
            now_fn=lambda: now,
            allow_private_hosts=True,
        )
        runner = JobRunner(
            session_factory=session_factory,
            registry=registry,
            config=WorkerConfig(max_attempts=1),
            clock=lambda: now,
        )
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.FAILED
        assert fake_publisher.calls == []

        with session_factory() as session:
            refreshed_b = session.execute(
                select(Post).where(Post.id == post_b_id, Post.clinic_id == clinic_b_id)
            ).scalar_one()
            assert refreshed_b.status == PostStatus.SCHEDULED.value
            assert refreshed_b.public_url is None
    finally:
        _cleanup_clinic(session_factory, clinic_a_id)
        _cleanup_clinic(session_factory, clinic_b_id)


def test_publish_worker_schedules_retry_when_live_page_verification_fails(
    session_factory: sessionmaker[Session],
    page_server: _TestPageServer,
) -> None:
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    live_url = f"{page_server.base_url}/blog/physiotherapy-lower-back-pain"
    # Publisher succeeds, but live page returns 404 (route not registered).
    fake_publisher = _FakePublisher(result_url=live_url, fail_count=0)

    with session_factory() as session:
        clinic, post = _create_clinic_and_post(
            session,
            website=page_server.base_url,
            status=PostStatus.SCHEDULED,
        )
        enqueue_publish_post(
            JobRepository(session),
            clinic_id=clinic.id,
            post_id=post.id,
            run_at=now,
            version=post.version,
        )
        session.commit()
        clinic_id, post_id = clinic.id, post.id

    try:
        registry = JobRegistry()
        register_publish_worker(
            registry,
            publisher_factory=lambda _session, _clinic_id: fake_publisher,
            now_fn=lambda: now,
            allow_private_hosts=True,
        )
        runner = JobRunner(
            session_factory=session_factory,
            registry=registry,
            config=WorkerConfig(),
            clock=lambda: now,
        )
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.COMPLETED
        assert len(fake_publisher.calls) == 1

        with session_factory() as session:
            refreshed = session.execute(
                select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id)
            ).scalar_one()
            assert refreshed.status == PostStatus.SCHEDULED.value
            assert refreshed.public_url is None

            retry_jobs = (
                session.execute(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type == PUBLISH_POST_JOB_TYPE,
                        Job.status == JobStatus.QUEUED.value,
                    )
                )
                .scalars()
                .all()
            )
            assert len(retry_jobs) == 1
            assert retry_jobs[0].payload["retry_count"] == 1
            assert retry_jobs[0].run_at == now + timedelta(seconds=PUBLISH_RETRY_DELAYS_SECONDS[0])
    finally:
        _cleanup_clinic(session_factory, clinic_id)
