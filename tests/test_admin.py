from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.clinic_profile import BRIDGE_ENCRYPTION_ENV_VAR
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
    PublishLog,
)
from app.db.repositories import (
    ClinicRepository,
    JobRepository,
    PostRepository,
    PostVersionRepository,
)
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app


def _get_test_database_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")


@pytest.fixture()
def db_session_factory() -> Iterator[sessionmaker[Session]]:
    url = _get_test_database_url()
    if not url:
        if os.environ.get("ALLOW_DB_SKIP") == "1":
            pytest.skip("No TEST_DATABASE_URL or DATABASE_URL configured")
        pytest.fail("TEST_DATABASE_URL or DATABASE_URL must be set to run admin tests")
    engine = create_db_engine(url)
    factory = create_session_factory(engine)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def admin_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    creds = {
        "ADMIN_USERNAME": "operator",
        "ADMIN_PASSWORD": "s3cure-admin-password",
        "ADMIN_SESSION_SECRET": "test-session-secret-key-0123456789",
        BRIDGE_ENCRYPTION_ENV_VAR: Fernet.generate_key().decode("ascii"),
    }
    for key, value in creds.items():
        monkeypatch.setenv(key, value)
    return creds


@pytest.fixture()
def client(
    db_session_factory: sessionmaker[Session],
    admin_env: dict[str, str],
) -> Iterator[TestClient]:
    app = create_app()
    app.state.session_factory = db_session_factory
    with TestClient(app) as test_client:
        yield test_client


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "Expected csrf_token hidden input in HTML form"
    return match.group(1)


def _login(
    client: TestClient,
    username: str = "operator",
    password: str = "s3cure-admin-password",
) -> None:
    response = client.post(
        "/admin/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/clinics"


def _create_clinic_via_ui(client: TestClient, *, name: str) -> UUID:
    form_page = client.get("/admin/clinics/new")
    assert form_page.status_code == 200
    csrf = _extract_csrf(form_page.text)

    response = client.post(
        "/admin/clinics/new",
        data={
            "csrf_token": csrf,
            "name": name,
            "niche": "physiotherapy",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "address": "12 MG Road, Bengaluru",
            "phone": "+919876543210",
            "website_url": "https://physio-example.in",
            "whatsapp_number": "+919876543210",
            "whatsapp_consent": "on",
            "timezone": "Asia/Kolkata",
            "posting_days": "mon,thu",
            "posting_time": "09:30",
            "posts_per_month": "8",
            "tone": "warm and clinical",
            "avoid_list": "miracle cure, guaranteed results",
            "question_1": "How long does knee rehab take?",
            "question_2": "Do I need a referral for physiotherapy?",
            "question_3": "What should I wear to my first session?",
            "question_4": "Can physiotherapy help lower back pain?",
            "question_5": "How many sessions will I need?",
            "bridge_url": "https://physio-example.in/bridge.php",
            "bridge_secret": "super-secret-hmac-key",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    list_page = client.get("/admin/clinics")
    assert list_page.status_code == 200
    assert name in list_page.text

    match = re.search(
        r"/admin/clinics/([0-9a-f-]{36})/edit",
        list_page.text,
    )
    assert match is not None
    return UUID(match.group(1))


def test_app_boots_and_health_works_without_admin_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_SESSION_SECRET", raising=False)

    app = create_app()
    with TestClient(app) as test_client:
        health = test_client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        login_resp = test_client.post(
            "/admin/login",
            data={"username": "admin", "password": "pw"},
            follow_redirects=False,
        )
        assert login_resp.status_code == 503


def test_admin_auth_redirect_and_login_logout(client: TestClient) -> None:
    unauth = client.get("/admin/clinics", follow_redirects=False)
    assert unauth.status_code == 303
    assert unauth.headers["location"] == "/admin/login"

    bad = client.post(
        "/admin/login",
        data={"username": "operator", "password": "wrong-password"},
        follow_redirects=False,
    )
    assert bad.status_code == 401

    _login(client)
    clinics_page = client.get("/admin/clinics")
    assert clinics_page.status_code == 200
    csrf = _extract_csrf(clinics_page.text)

    logout = client.post(
        "/admin/logout",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert logout.status_code == 303
    assert logout.headers["location"] == "/admin/login"

    after_logout = client.get("/admin/clinics", follow_redirects=False)
    assert after_logout.status_code == 303


def test_onboard_edit_and_pause_clinic_via_admin_ui(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    _login(client)
    unique_name = f"Apex Physio {uuid4().hex[:8]}"
    clinic_id = _create_clinic_via_ui(client, name=unique_name)

    try:
        edit_page = client.get(f"/admin/clinics/{clinic_id}/edit")
        assert edit_page.status_code == 200
        assert unique_name in edit_page.text
        csrf = _extract_csrf(edit_page.text)

        updated_name = f"Apex Physio Updated {uuid4().hex[:6]}"
        update_resp = client.post(
            f"/admin/clinics/{clinic_id}/edit",
            data={
                "csrf_token": csrf,
                "name": updated_name,
                "niche": "physiotherapy",
                "city": "Bengaluru",
                "state": "Karnataka",
                "country": "India",
                "address": "12 MG Road, Bengaluru",
                "phone": "+919876543210",
                "website_url": "https://physio-example.in",
                "whatsapp_number": "+919876543210",
                "whatsapp_consent": "on",
                "timezone": "Asia/Kolkata",
                "posting_days": "mon,thu",
                "posting_time": "10:00",
                "posts_per_month": "8",
                "tone": "calm and informative",
                "avoid_list": "miracle cure",
                "question_1": "How long does knee rehab take?",
                "question_2": "Do I need a referral for physiotherapy?",
                "question_3": "What should I wear to my first session?",
                "question_4": "Can physiotherapy help lower back pain?",
                "question_5": "How many sessions will I need?",
                "bridge_url": "https://physio-example.in/bridge.php",
                "bridge_secret": "",
            },
            follow_redirects=False,
        )
        assert update_resp.status_code == 303, update_resp.text

        clinics_page = client.get("/admin/clinics")
        assert updated_name in clinics_page.text
        csrf_pause = _extract_csrf(clinics_page.text)

        pause_resp = client.post(
            f"/admin/clinics/{clinic_id}/pause",
            data={"csrf_token": csrf_pause, "paused": "true"},
            follow_redirects=False,
        )
        assert pause_resp.status_code == 303

        with db_session_factory() as session:
            clinic = ClinicRepository(session).get_by_id(clinic_id)
            assert clinic is not None
            assert clinic.paused is True
    finally:
        with db_session_factory() as session:
            clinic = session.get(Clinic, clinic_id)
            if clinic is not None:
                session.delete(clinic)
                session.commit()


def test_plan_view_and_post_management_lifecycle(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    _login(client)
    unique_name = f"Dental Care {uuid4().hex[:8]}"
    clinic_id = _create_clinic_via_ui(client, name=unique_name)

    try:
        with db_session_factory() as session:
            plan = ContentPlan(
                clinic_id=clinic_id,
                month="2026-12",
                status="active",
            )
            session.add(plan)
            session.flush()

            plan_item = PlanItem(
                clinic_id=clinic_id,
                content_plan_id=plan.id,
                topic="Root Canal Recovery Guide",
                primary_keyword="root canal recovery",
                intent="informational",
                reasoning="High local search demand.",
                planned_slot=datetime.now(UTC) + timedelta(days=2),
                status="drafted",
            )
            session.add(plan_item)
            session.flush()

            scheduled_post = Post(
                clinic_id=clinic_id,
                plan_item_id=plan_item.id,
                title="Root Canal Recovery Guide",
                slug=f"root-canal-recovery-{uuid4().hex[:6]}",
                status=PostStatus.SCHEDULED.value,
                sections=[
                    {
                        "h2": "First 24 Hours",
                        "body_markdown": "Rest and avoid chewing on the treated side.",
                    },
                ],
                scorecard={
                    "decision": "APPROVED",
                    "support_rate": 0.98,
                    "word_count": 950,
                },
            )
            published_post = Post(
                clinic_id=clinic_id,
                plan_item_id=plan_item.id,
                title="Already Published Article",
                slug=f"already-published-{uuid4().hex[:6]}",
                status=PostStatus.PUBLISHED.value,
                sections=[{"h2": "Intro", "body_markdown": "Live content."}],
                scorecard={"decision": "APPROVED", "support_rate": 1.0},
            )
            session.add_all([scheduled_post, published_post])
            session.commit()
            scheduled_post_id = scheduled_post.id
            published_post_id = published_post.id

        # 1. Plan view
        plan_page = client.get(f"/admin/clinics/{clinic_id}/plans")
        assert plan_page.status_code == 200
        assert "2026-12" in plan_page.text
        assert "Root Canal Recovery Guide" in plan_page.text

        # 2. Posts list + detail/preview/scorecard
        posts_page = client.get(f"/admin/clinics/{clinic_id}/posts")
        assert posts_page.status_code == 200
        assert "Root Canal Recovery Guide" in posts_page.text

        detail_page = client.get(f"/admin/clinics/{clinic_id}/posts/{scheduled_post_id}")
        assert detail_page.status_code == 200
        assert "First 24 Hours" in detail_page.text
        assert "0.98" in detail_page.text or "98%" in detail_page.text
        csrf = _extract_csrf(detail_page.text)

        # 3. Edit before publishing
        edit_resp = client.post(
            f"/admin/clinics/{clinic_id}/posts/{scheduled_post_id}/edit",
            data={
                "csrf_token": csrf,
                "title": "Root Canal Recovery Guide (Updated)",
                "section_h2_0": "First 24 Hours",
                "section_body_0": "Rest, take prescribed analgesics, and avoid hard foods.",
            },
            follow_redirects=False,
        )
        assert edit_resp.status_code == 303

        with db_session_factory() as session:
            post = PostRepository(session).get_by_id(clinic_id, scheduled_post_id)
            assert post is not None
            assert post.title == "Root Canal Recovery Guide (Updated)"
            versions = PostVersionRepository(session).list_for_post(clinic_id, scheduled_post_id)
            assert any(v.reason == "admin_edit" for v in versions)

        # Editing a PUBLISHED post must be rejected
        pub_detail = client.get(f"/admin/clinics/{clinic_id}/posts/{published_post_id}")
        pub_csrf = _extract_csrf(pub_detail.text)
        pub_edit = client.post(
            f"/admin/clinics/{clinic_id}/posts/{published_post_id}/edit",
            data={
                "csrf_token": pub_csrf,
                "title": "Should Fail",
                "section_h2_0": "Intro",
                "section_body_0": "Blocked.",
            },
            follow_redirects=False,
        )
        assert pub_edit.status_code == 400

        # 4. Hold -> ON_HOLD
        hold_resp = client.post(
            f"/admin/clinics/{clinic_id}/posts/{scheduled_post_id}/hold",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert hold_resp.status_code == 303
        with db_session_factory() as session:
            post = PostRepository(session).get_by_id(clinic_id, scheduled_post_id)
            assert post is not None
            assert post.status == PostStatus.ON_HOLD.value

        # 5. Release -> SCHEDULED + publish_post enqueued
        release_resp = client.post(
            f"/admin/clinics/{clinic_id}/posts/{scheduled_post_id}/release",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert release_resp.status_code == 303
        with db_session_factory() as session:
            post = PostRepository(session).get_by_id(clinic_id, scheduled_post_id)
            assert post is not None
            assert post.status == PostStatus.SCHEDULED.value
            jobs = JobRepository(session).list_for_clinic(clinic_id)
            assert any(j.type == "publish_post" for j in jobs)

        # 6. Regenerate -> snapshot + draft_post job with run_at <= now
        regen_resp = client.post(
            f"/admin/clinics/{clinic_id}/posts/{scheduled_post_id}/regenerate",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert regen_resp.status_code == 303
        with db_session_factory() as session:
            versions = PostVersionRepository(session).list_for_post(clinic_id, scheduled_post_id)
            assert any(v.reason == "admin_regenerate" for v in versions)
            jobs = JobRepository(session).list_for_clinic(clinic_id)
            regen_jobs = [j for j in jobs if j.type == "draft_post"]
            assert len(regen_jobs) >= 1
            assert regen_jobs[-1].run_at <= datetime.now(UTC) + timedelta(seconds=5)
    finally:
        with db_session_factory() as session:
            clinic = session.get(Clinic, clinic_id)
            if clinic is not None:
                session.delete(clinic)
                session.commit()


def test_logs_ai_cost_and_run_job_now(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    _login(client)
    unique_name = f"Ortho Clinic {uuid4().hex[:8]}"
    clinic_id = _create_clinic_via_ui(client, name=unique_name)

    try:
        future_time = datetime.now(UTC) + timedelta(hours=6)
        with db_session_factory() as session:
            post = Post(
                clinic_id=clinic_id,
                title="ACL Rehab Basics",
                slug=f"acl-rehab-{uuid4().hex[:6]}",
                status=PostStatus.PUBLISHED.value,
                sections=[],
                scorecard={},
            )
            session.add(post)
            session.flush()

            session.add(
                PublishLog(
                    clinic_id=clinic_id,
                    post_id=post.id,
                    action="publish",
                    result="success",
                    detail={"url": "https://physio-example.in/blog/acl-rehab", "http_status": 200},
                )
            )
            session.add(
                Notification(
                    clinic_id=clinic_id,
                    post_id=post.id,
                    type="publish_confirmation",
                    status="sent",
                )
            )
            session.add(
                LLMUsage(
                    clinic_id=clinic_id,
                    task="article_drafting",
                    model="gpt-4o-mini",
                    input_tokens=1000,
                    output_tokens=500,
                    cost=Decimal("0.1250"),
                )
            )
            future_job = Job(
                clinic_id=clinic_id,
                type="plan_month",
                status=JobStatus.FAILED.value,
                payload={"month": "2027-01"},
                idempotency_key=f"plan_month:{clinic_id}:2027-01:{uuid4().hex[:6]}",
                run_at=future_time,
            )
            session.add(future_job)
            session.commit()
            future_job_id = future_job.id

        logs_page = client.get(f"/admin/logs?clinic_id={clinic_id}")
        assert logs_page.status_code == 200
        assert "0.1250" in logs_page.text or "$0.1250" in logs_page.text
        assert "publish_confirmation" in logs_page.text
        assert "https://physio-example.in/blog/acl-rehab" in logs_page.text
        csrf = _extract_csrf(logs_page.text)

        # Reschedule existing failed/future job to run now
        run_existing = client.post(
            f"/admin/clinics/{clinic_id}/jobs/run-now",
            data={"csrf_token": csrf, "job_id": str(future_job_id)},
            follow_redirects=False,
        )
        assert run_existing.status_code == 303

        with db_session_factory() as session:
            refreshed = session.get(Job, future_job_id)
            assert refreshed is not None
            assert refreshed.status == JobStatus.QUEUED.value
            assert refreshed.run_at <= datetime.now(UTC) + timedelta(seconds=5)

        # Enqueue a brand-new plan_month job to run now
        run_new = client.post(
            f"/admin/clinics/{clinic_id}/jobs/run-now",
            data={"csrf_token": csrf, "job_type": "plan_month", "month": "2027-02"},
            follow_redirects=False,
        )
        assert run_new.status_code == 303

        with db_session_factory() as session:
            jobs = JobRepository(session).list_for_clinic(clinic_id)
            new_jobs = [j for j in jobs if j.type == "plan_month" and j.id != future_job_id]
            assert len(new_jobs) >= 1
            assert new_jobs[-1].status == JobStatus.QUEUED.value
            assert new_jobs[-1].run_at <= datetime.now(UTC) + timedelta(seconds=5)
    finally:
        with db_session_factory() as session:
            clinic = session.get(Clinic, clinic_id)
            if clinic is not None:
                session.delete(clinic)
                session.commit()
