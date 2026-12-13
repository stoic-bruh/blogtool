from __future__ import annotations

import time
import uuid
from collections.abc import Generator, Sequence
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    Clinic,
    ContentPlan,
    Job,
    JobStatus,
    Notification,
    PlanItem,
    Post,
    PostStatus,
)
from app.db.repositories import (
    ClinicRepository,
    ContentPlanRepository,
    JobRepository,
    PlanItemRepository,
    PostRepository,
)
from app.db.session import create_db_engine, create_session_factory, get_database_url
from drafting.schemas import ArticleDraft, CallToAction, DraftResult, DraftSection
from publish.worker import PUBLISH_POST_JOB_TYPE
from scheduling.slots import (
    DEFAULT_TIMEZONE,
    compute_monthly_slots,
    compute_next_month_plan_run_at,
    compute_stage_times,
)
from scheduling.worker import (
    DRAFT_POST_JOB_TYPE,
    PLAN_MONTH_JOB_TYPE,
    POST_PREVIEW_NOTIFICATION_TYPE,
    QUALITY_GATE_ALERT_NOTIFICATION_TYPE,
    SEND_ADMIN_ALERT_JOB_TYPE,
    SEND_POST_PREVIEW_JOB_TYPE,
    VERIFY_POST_JOB_TYPE,
    enqueue_plan_month,
    register_scheduler_workers,
)
from verify.schemas import FactCheckDecision, QualityScorecard
from verify.verifier import VerificationReport
from workers.registry import JobRegistry
from workers.runner import JobRunner, WorkerConfig


class SimulatedClock:
    """Mutable UTC clock for deterministic fast-forward scheduling tests."""

    def __init__(self, start: datetime) -> None:
        self._now = start.astimezone(UTC)

    def __call__(self) -> datetime:
        return self._now

    def advance_to(self, target: datetime) -> None:
        target_utc = target.astimezone(UTC)
        if target_utc > self._now:
            self._now = target_utc


@pytest.fixture(scope="module")
def db_engine() -> Generator[Engine, None, None]:
    engine = create_db_engine(get_database_url())
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


def _cleanup_clinic(session_factory: sessionmaker[Session], clinic_id: uuid.UUID) -> None:
    with session_factory() as session:
        session.execute(delete(Notification).where(Notification.clinic_id == clinic_id))
        session.execute(delete(Job).where(Job.clinic_id == clinic_id))
        session.execute(delete(Post).where(Post.clinic_id == clinic_id))
        session.execute(delete(PlanItem).where(PlanItem.clinic_id == clinic_id))
        session.execute(delete(ContentPlan).where(ContentPlan.clinic_id == clinic_id))
        session.execute(delete(Clinic).where(Clinic.id == clinic_id))
        session.commit()


def _create_test_clinic(
    session: Session,
    *,
    name: str = "Test Physio Clinic",
    posting_days: Sequence[str] = ("tuesday", "friday"),
    posting_time: str = "10:00",
    timezone_name: str = "",
    paused: bool = False,
) -> Clinic:
    clinic = Clinic(
        name=name,
        website="https://clinic.example.com",
        niche="physiotherapy",
        timezone=timezone_name,
        paused=paused,
        whatsapp_number="+919876543210",
        whatsapp_consent=True,
        bridge_url="https://clinic.example.com/bridge.php",
        bridge_secret_encrypted="encrypted-secret-placeholder",
        profile={
            "posting_days": list(posting_days),
            "posting_time": posting_time,
        },
    )
    session.add(clinic)
    session.flush()
    return clinic


def _make_stub_draft(post_id: uuid.UUID, title: str) -> ArticleDraft:
    return ArticleDraft(
        title=title,
        meta_description="Evidence-based physiotherapy guide for patients.",
        slug=f"slug-{post_id.hex[:8]}",
        h1=title,
        summary="Physiotherapy helps restore movement and reduce pain.",
        sections=[
            DraftSection(
                h2="What to Expect",
                body_markdown=(
                    "A licensed physiotherapist evaluates your mobility and builds a plan."
                ),
                claims=[],
            )
        ],
        cta=CallToAction(
            text="Schedule a visit with our physiotherapy team.",
            action_url="https://clinic.example.com/book",
        ),
    )


def _make_scorecard(
    *,
    passed: bool,
    flags: list[str] | None = None,
    reject_reasons: list[str] | None = None,
) -> QualityScorecard:
    return QualityScorecard(
        support_rate=1.0 if passed else 0.5,
        total_claims=2,
        supported_claims=2 if passed else 1,
        partially_supported_claims=0,
        unsupported_claims=0 if passed else 1,
        contradicted_claims=0,
        flags=flags or ([] if passed else ["unsupported_claim"]),
        reject_reasons=reject_reasons or ([] if passed else ["low_support_rate"]),
        readability_score=65.0,
        word_count=900,
        similarity_to_existing_posts=0.1,
        clinic_details_present=True,
    )


def _next_pending_job_time(
    session_factory: sessionmaker[Session],
    clinic_id: uuid.UUID,
    cutoff: datetime,
) -> datetime | None:
    with session_factory() as session:
        stmt = (
            select(Job.run_at)
            .where(
                Job.clinic_id == clinic_id,
                Job.status == JobStatus.QUEUED.value,
                Job.run_at <= cutoff,
            )
            .order_by(Job.run_at.asc())
            .limit(1)
        )
        return session.scalar(stmt)


# ---------------------------------------------------------------------------
# Unit tests: slot calculation & timezones
# ---------------------------------------------------------------------------


def test_compute_monthly_slots_defaults_to_asia_kolkata() -> None:
    slots = compute_monthly_slots(
        year=2026,
        month=6,
        posting_days=["tuesday", "friday"],
        posting_time="10:00",
        timezone_name="",
    )

    # June 2026 has Tuesdays (2, 9, 16, 23, 30) and Fridays (5, 12, 19, 26) -> 9 slots
    assert len(slots) == 9
    ist = ZoneInfo(DEFAULT_TIMEZONE)
    for slot in slots:
        assert slot.tzinfo == UTC
        local = slot.astimezone(ist)
        assert local.year == 2026
        assert local.month == 6
        assert local.hour == 10
        assert local.minute == 0
        assert local.weekday() in {1, 4}
        # 10:00 IST == 04:30 UTC
        assert slot.hour == 4
        assert slot.minute == 30


def test_compute_monthly_slots_respects_custom_timezone_and_not_before() -> None:
    not_before = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    slots = compute_monthly_slots(
        year=2026,
        month=6,
        posting_days=["monday"],
        posting_time="09:00",
        timezone_name="America/New_York",
        not_before=not_before,
    )

    # Mondays in June 2026 on/after June 15: June 15, 22, 29
    assert len(slots) == 3
    ny = ZoneInfo("America/New_York")
    for slot in slots:
        assert slot >= not_before
        local = slot.astimezone(ny)
        assert local.weekday() == 0
        assert local.hour == 9
        assert local.minute == 0


def test_compute_stage_times_clamps_to_now() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    publish_at = datetime(2026, 6, 2, 12, 0, tzinfo=UTC)

    draft_at, preview_at = compute_stage_times(publish_at=publish_at, now=now)
    assert draft_at == now
    assert preview_at == now

    later_publish = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    draft_at_2, preview_at_2 = compute_stage_times(publish_at=later_publish, now=now)
    assert draft_at_2 == later_publish - timedelta(hours=72)
    assert preview_at_2 == later_publish - timedelta(hours=24)


def test_compute_next_month_plan_run_at_rolls_over_year() -> None:
    run_at = compute_next_month_plan_run_at(year=2026, month=12, timezone_name="")
    ist = ZoneInfo(DEFAULT_TIMEZONE)
    local = run_at.astimezone(ist)
    assert local.year == 2027
    assert local.month == 1
    assert local.day == 1
    assert local.hour == 6
    assert local.minute == 0


# ---------------------------------------------------------------------------
# Integration tests: simulated-clock full month, gate failure, paused, isolation
# ---------------------------------------------------------------------------


def test_full_month_simulated_clock_runs_in_seconds(
    db_session_factory: sessionmaker[Session],
) -> None:
    with db_session_factory() as session:
        clinic = _create_test_clinic(
            session,
            name=f"Clock Clinic {uuid.uuid4().hex[:6]}",
            posting_days=["tuesday", "friday"],
            posting_time="10:00",
            timezone_name="",  # Must default to Asia/Kolkata
        )
        clinic_id = clinic.id
        session.commit()

    clock = SimulatedClock(datetime(2026, 6, 1, 0, 0, tzinfo=UTC))
    month_end = datetime(2026, 6, 30, 23, 59, 59, tzinfo=UTC)

    preview_events: list[tuple[uuid.UUID, datetime]] = []
    published_events: list[tuple[uuid.UUID, datetime]] = []

    def fake_plan_generator(
        session: Session,
        clinic_id: uuid.UUID,
        month: str,
        slots: Sequence[datetime],
    ) -> Sequence[PlanItem]:
        plan_repo = ContentPlanRepository(session)
        item_repo = PlanItemRepository(session)
        plan = plan_repo.create(clinic_id, month=month, status="active")
        items: list[PlanItem] = []
        for idx, slot in enumerate(slots, start=1):
            item = item_repo.create(
                clinic_id,
                content_plan_id=plan.id,
                topic=f"Physiotherapy Topic {idx}",
                primary_keyword=f"physio keyword {idx}",
                planned_slot=slot,
            )
            items.append(item)
        return items

    def fake_draft_generator(
        session: Session,
        clinic_id: uuid.UUID,
        plan_item_id: uuid.UUID,
    ) -> DraftResult:
        post_repo = PostRepository(session)
        post = post_repo.create(
            clinic_id,
            plan_item_id=plan_item_id,
            title=f"Draft for {plan_item_id.hex[:6]}",
            slug=f"draft-{plan_item_id.hex[:8]}",
            status=PostStatus.DRAFTED,
        )
        draft = _make_stub_draft(post.id, post.title)
        return DraftResult(post_id=post.id, status=PostStatus.DRAFTED, draft=draft)

    def fake_verifier(
        session: Session,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
    ) -> VerificationReport:
        post_repo = PostRepository(session)
        post_repo.transition_status(clinic_id, post_id, PostStatus.CHECKING)
        post_repo.transition_status(clinic_id, post_id, PostStatus.APPROVED)
        return VerificationReport(
            decision=FactCheckDecision.PASSED,
            scorecard=_make_scorecard(passed=True),
            claims=[],
        )

    def preview_handler(session: Session, job: Job) -> None:
        assert job.clinic_id is not None
        post_id = uuid.UUID(str(job.payload["post_id"]))
        PostRepository(session).transition_status(job.clinic_id, post_id, PostStatus.PREVIEW_SENT)
        preview_events.append((post_id, clock()))

    def publish_handler(session: Session, job: Job) -> None:
        assert job.clinic_id is not None
        post_id = uuid.UUID(str(job.payload["post_id"]))
        post_repo = PostRepository(session)
        post_repo.transition_status(job.clinic_id, post_id, PostStatus.PUBLISHING)
        post_repo.transition_status(job.clinic_id, post_id, PostStatus.PUBLISHED)
        published_events.append((post_id, clock()))

    registry = JobRegistry()
    register_scheduler_workers(
        registry,
        plan_generator=fake_plan_generator,
        draft_generator=fake_draft_generator,
        verifier=fake_verifier,
        clock=clock,
    )
    registry.register(SEND_POST_PREVIEW_JOB_TYPE, preview_handler)
    registry.register(PUBLISH_POST_JOB_TYPE, publish_handler)

    runner = JobRunner(
        session_factory=db_session_factory,
        registry=registry,
        config=WorkerConfig(poll_interval_seconds=0.0),
        clock=clock,
        sleep=lambda _seconds: None,
    )

    with db_session_factory() as session:
        enqueue_plan_month(
            JobRepository(session),
            clinic_id=clinic_id,
            month="2026-06",
            run_at=clock(),
        )
        session.commit()

    try:
        # Fast-forward through every job due in June 2026
        sim_start = time.monotonic()
        executed = 0
        while True:
            next_due = _next_pending_job_time(db_session_factory, clinic_id, month_end)
            if next_due is None:
                break
            clock.advance_to(next_due)
            result = runner.run_once()
            assert result is not None
            assert result.status == JobStatus.COMPLETED, (
                f"Job {result.job_id} failed: {result.last_error}"
            )
            executed += 1

        elapsed = time.monotonic() - sim_start
        assert elapsed < 15.0, f"Full month simulation took too long: {elapsed:.2f}s"

        # June 2026 has 9 Tuesday/Friday slots
        assert len(preview_events) == 9
        assert len(published_events) == 9
        # 1 plan_month + 9 * (draft_post + verify_post + send_post_preview + publish_post) = 37
        assert executed == 37

        with db_session_factory() as session:
            posts = list(session.scalars(select(Post).where(Post.clinic_id == clinic_id)))
            assert len(posts) == 9
            assert all(p.status == PostStatus.PUBLISHED.value for p in posts)

            notifications = list(
                session.scalars(
                    select(Notification).where(
                        Notification.clinic_id == clinic_id,
                        Notification.type == POST_PREVIEW_NOTIFICATION_TYPE,
                    )
                )
            )
            assert len(notifications) == 9
            assert all(n.status == "queued" for n in notifications)

            # Next month's plan_month job must be scheduled for July 1, 2026 in Asia/Kolkata
            next_plan_job = session.scalar(
                select(Job).where(
                    Job.clinic_id == clinic_id,
                    Job.type == PLAN_MONTH_JOB_TYPE,
                    Job.status == JobStatus.QUEUED.value,
                )
            )
            assert next_plan_job is not None
            assert next_plan_job.payload["month"] == "2026-07"
            assert next_plan_job.run_at.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).month == 7
            assert next_plan_job.run_at.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).day == 1
    finally:
        _cleanup_clinic(db_session_factory, clinic_id)


def test_failed_quality_gate_holds_post_and_alerts_admin(
    db_session_factory: sessionmaker[Session],
) -> None:
    with db_session_factory() as session:
        clinic = _create_test_clinic(
            session,
            name=f"Gate Fail Clinic {uuid.uuid4().hex[:6]}",
            posting_days=["wednesday"],
            posting_time="11:00",
            timezone_name="Asia/Kolkata",
        )
        clinic_id = clinic.id
        session.commit()

    clock = SimulatedClock(datetime(2026, 6, 1, 0, 0, tzinfo=UTC))
    cutoff = datetime(2026, 6, 30, 23, 59, 59, tzinfo=UTC)
    alerts_received: list[dict[str, object]] = []

    def fake_plan_generator(
        session: Session,
        clinic_id: uuid.UUID,
        month: str,
        slots: Sequence[datetime],
    ) -> Sequence[PlanItem]:
        plan = ContentPlanRepository(session).create(clinic_id, month=month, status="active")
        item = PlanItemRepository(session).create(
            clinic_id,
            content_plan_id=plan.id,
            topic="Unverified Claim Topic",
            primary_keyword="unverified physio",
            planned_slot=slots[0],
        )
        return [item]

    def fake_draft_generator(
        session: Session,
        clinic_id: uuid.UUID,
        plan_item_id: uuid.UUID,
    ) -> DraftResult:
        post = PostRepository(session).create(
            clinic_id,
            plan_item_id=plan_item_id,
            title="Risky Draft",
            slug=f"risky-{plan_item_id.hex[:8]}",
            status=PostStatus.DRAFTED,
        )
        return DraftResult(
            post_id=post.id,
            status=PostStatus.DRAFTED,
            draft=_make_stub_draft(post.id, post.title),
        )

    def failing_verifier(
        session: Session,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
    ) -> VerificationReport:
        post_repo = PostRepository(session)
        post_repo.transition_status(clinic_id, post_id, PostStatus.CHECKING)
        post_repo.transition_status(clinic_id, post_id, PostStatus.HELD_FOR_REVIEW)
        return VerificationReport(
            decision=FactCheckDecision.HELD_FOR_REVIEW,
            scorecard=_make_scorecard(
                passed=False,
                flags=["unsupported_claim", "banned_phrase"],
            ),
            claims=[],
        )

    def alert_handler(_session: Session, job: Job) -> None:
        alerts_received.append(dict(job.payload))

    registry = JobRegistry()
    register_scheduler_workers(
        registry,
        plan_generator=fake_plan_generator,
        draft_generator=fake_draft_generator,
        verifier=failing_verifier,
        clock=clock,
    )
    registry.register(SEND_ADMIN_ALERT_JOB_TYPE, alert_handler)

    runner = JobRunner(
        session_factory=db_session_factory,
        registry=registry,
        config=WorkerConfig(poll_interval_seconds=0.0),
        clock=clock,
        sleep=lambda _seconds: None,
    )

    with db_session_factory() as session:
        enqueue_plan_month(
            JobRepository(session),
            clinic_id=clinic_id,
            month="2026-06",
            run_at=clock(),
        )
        session.commit()

    try:
        while True:
            next_due = _next_pending_job_time(db_session_factory, clinic_id, cutoff)
            if next_due is None:
                break
            clock.advance_to(next_due)
            result = runner.run_once()
            assert result is not None
            assert result.status == JobStatus.COMPLETED, (
                f"Job {result.job_id} failed: {result.last_error}"
            )

        assert len(alerts_received) == 1
        assert alerts_received[0]["flags"] == ["unsupported_claim", "banned_phrase"]

        with db_session_factory() as session:
            posts = list(session.scalars(select(Post).where(Post.clinic_id == clinic_id)))
            assert len(posts) == 1
            assert posts[0].status == PostStatus.HELD_FOR_REVIEW.value

            # No preview or publish jobs should exist
            blocked_jobs = list(
                session.scalars(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type.in_([SEND_POST_PREVIEW_JOB_TYPE, PUBLISH_POST_JOB_TYPE]),
                    )
                )
            )
            assert blocked_jobs == []

            alert_notifications = list(
                session.scalars(
                    select(Notification).where(
                        Notification.clinic_id == clinic_id,
                        Notification.type == QUALITY_GATE_ALERT_NOTIFICATION_TYPE,
                    )
                )
            )
            assert len(alert_notifications) == 1
            assert alert_notifications[0].status == "queued"
    finally:
        _cleanup_clinic(db_session_factory, clinic_id)


def test_paused_clinic_skips_planning(
    db_session_factory: sessionmaker[Session],
) -> None:
    with db_session_factory() as session:
        clinic = _create_test_clinic(
            session,
            name=f"Paused Clinic {uuid.uuid4().hex[:6]}",
            paused=True,
        )
        clinic_id = clinic.id
        session.commit()

    clock = SimulatedClock(datetime(2026, 6, 1, 0, 0, tzinfo=UTC))
    plan_called = False

    def spy_plan_generator(
        session: Session,
        clinic_id: uuid.UUID,
        month: str,
        slots: Sequence[datetime],
    ) -> Sequence[PlanItem]:
        nonlocal plan_called
        plan_called = True
        return []

    registry = JobRegistry()
    register_scheduler_workers(
        registry,
        plan_generator=spy_plan_generator,
        clock=clock,
    )
    runner = JobRunner(
        session_factory=db_session_factory,
        registry=registry,
        config=WorkerConfig(poll_interval_seconds=0.0),
        clock=clock,
        sleep=lambda _seconds: None,
    )

    with db_session_factory() as session:
        enqueue_plan_month(
            JobRepository(session),
            clinic_id=clinic_id,
            month="2026-06",
            run_at=clock(),
        )
        session.commit()

    try:
        result = runner.run_once()
        assert result is not None
        assert result.status == JobStatus.COMPLETED
        assert not plan_called

        with db_session_factory() as session:
            draft_jobs = list(
                session.scalars(
                    select(Job).where(
                        Job.clinic_id == clinic_id,
                        Job.type == DRAFT_POST_JOB_TYPE,
                    )
                )
            )
            assert draft_jobs == []
            assert ClinicRepository(session).get_by_id(clinic_id) is not None
    finally:
        _cleanup_clinic(db_session_factory, clinic_id)


def test_enqueue_plan_month_is_idempotent_and_tenant_scoped(
    db_session_factory: sessionmaker[Session],
) -> None:
    run_at = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    with db_session_factory() as session:
        clinic_a = _create_test_clinic(session, name=f"Clinic A {uuid.uuid4().hex[:6]}")
        clinic_b = _create_test_clinic(session, name=f"Clinic B {uuid.uuid4().hex[:6]}")
        job_repo = JobRepository(session)

        job_a1 = enqueue_plan_month(job_repo, clinic_id=clinic_a.id, month="2026-06", run_at=run_at)
        job_a2 = enqueue_plan_month(job_repo, clinic_id=clinic_a.id, month="2026-06", run_at=run_at)
        job_b1 = enqueue_plan_month(job_repo, clinic_id=clinic_b.id, month="2026-06", run_at=run_at)
        session.commit()

        assert job_a1.id == job_a2.id
        assert job_a1.id != job_b1.id
        assert job_a1.clinic_id == clinic_a.id
        assert job_b1.clinic_id == clinic_b.id
        assert VERIFY_POST_JOB_TYPE == "verify_post"
        clinic_a_id, clinic_b_id = clinic_a.id, clinic_b.id

    _cleanup_clinic(db_session_factory, clinic_a_id)
    _cleanup_clinic(db_session_factory, clinic_b_id)
