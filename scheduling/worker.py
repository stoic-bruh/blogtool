from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy.orm import Session

from app.db.models import Clinic, Job, PlanItem, PostStatus
from app.db.repositories import (
    ClinicRepository,
    JobRepository,
    NotificationRepository,
    PostRepository,
)
from drafting.generator import generate_article_draft
from drafting.schemas import DraftResult
from publish.worker import enqueue_publish_post
from scheduling.slots import (
    DEFAULT_DRAFT_LEAD_TIME,
    DEFAULT_PREVIEW_LEAD_TIME,
    compute_monthly_slots,
    compute_next_month_plan_run_at,
    compute_stage_times,
    format_year_month,
    next_month_ym,
    parse_year_month,
)
from verify.schemas import FactCheckDecision
from verify.verifier import VerificationReport
from workers.registry import JobHandler, JobRegistry

PLAN_MONTH_JOB_TYPE = "plan_month"
DRAFT_POST_JOB_TYPE = "draft_post"
VERIFY_POST_JOB_TYPE = "verify_post"
SEND_POST_PREVIEW_JOB_TYPE = "send_post_preview"
SEND_ADMIN_ALERT_JOB_TYPE = "send_admin_alert"

POST_PREVIEW_NOTIFICATION_TYPE = "post_preview"
QUALITY_GATE_ALERT_NOTIFICATION_TYPE = "quality_gate_alert"


class SchedulerError(RuntimeError):
    """Raised when a scheduler job cannot proceed due to invalid state or payload."""


class PlanGenerator(Protocol):
    def __call__(
        self,
        session: Session,
        clinic_id: uuid.UUID,
        month: str,
        slots: Sequence[datetime],
    ) -> Sequence[PlanItem]: ...


class DraftGenerator(Protocol):
    def __call__(
        self,
        session: Session,
        clinic_id: uuid.UUID,
        plan_item_id: uuid.UUID,
    ) -> DraftResult: ...


class PostVerifier(Protocol):
    def __call__(
        self,
        session: Session,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
    ) -> VerificationReport: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _require_clinic_id(job: Job) -> uuid.UUID:
    if job.clinic_id is None:
        raise SchedulerError(f"Job {job.id} ({job.type}) is missing clinic_id")
    return job.clinic_id


def _load_active_clinic(session: Session, clinic_id: uuid.UUID) -> Clinic | None:
    clinic = ClinicRepository(session).get_by_id(clinic_id)
    if clinic is None:
        raise SchedulerError(f"Clinic {clinic_id} not found")
    if clinic.paused:
        return None
    return clinic


def _extract_clinic_schedule(clinic: Clinic) -> tuple[list[str], str, str | None]:
    profile = clinic.profile if isinstance(clinic.profile, dict) else {}
    raw_days = profile.get("posting_days") or []
    posting_days = [str(day) for day in raw_days]
    posting_time = str(profile.get("posting_time") or "09:00")
    timezone_name = clinic.timezone
    return posting_days, posting_time, timezone_name


def enqueue_plan_month(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    month: str,
    run_at: datetime,
) -> Job:
    """Idempotently enqueue a monthly planning job for a clinic."""
    parse_year_month(month)
    return job_repo.enqueue(
        clinic_id,
        job_type=PLAN_MONTH_JOB_TYPE,
        payload={"month": month},
        run_at=run_at.astimezone(UTC),
        idempotency_key=f"{PLAN_MONTH_JOB_TYPE}:{clinic_id}:{month}",
    )


def enqueue_draft_post(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    plan_item_id: uuid.UUID,
    publish_at: datetime,
    run_at: datetime,
) -> Job:
    """Idempotently enqueue a draft generation job for a planned slot."""
    return job_repo.enqueue(
        clinic_id,
        job_type=DRAFT_POST_JOB_TYPE,
        payload={
            "plan_item_id": str(plan_item_id),
            "publish_at": publish_at.astimezone(UTC).isoformat(),
        },
        run_at=run_at.astimezone(UTC),
        idempotency_key=f"{DRAFT_POST_JOB_TYPE}:{clinic_id}:{plan_item_id}",
    )


def enqueue_verify_post(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    publish_at: datetime,
    run_at: datetime,
) -> Job:
    """Idempotently enqueue the quality gate job for a drafted post."""
    return job_repo.enqueue(
        clinic_id,
        job_type=VERIFY_POST_JOB_TYPE,
        payload={
            "post_id": str(post_id),
            "publish_at": publish_at.astimezone(UTC).isoformat(),
        },
        run_at=run_at.astimezone(UTC),
        idempotency_key=f"{VERIFY_POST_JOB_TYPE}:{clinic_id}:{post_id}",
    )


def enqueue_post_preview(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    publish_at: datetime,
    run_at: datetime,
) -> Job:
    """Idempotently enqueue the 24-hour WhatsApp preview job."""
    return job_repo.enqueue(
        clinic_id,
        job_type=SEND_POST_PREVIEW_JOB_TYPE,
        payload={
            "post_id": str(post_id),
            "publish_at": publish_at.astimezone(UTC).isoformat(),
        },
        run_at=run_at.astimezone(UTC),
        idempotency_key=f"{SEND_POST_PREVIEW_JOB_TYPE}:{clinic_id}:{post_id}",
    )


def enqueue_admin_alert(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    reason: str,
    flags: Sequence[str],
    run_at: datetime,
) -> Job:
    """Idempotently enqueue an admin alert when the quality gate holds a post."""
    return job_repo.enqueue(
        clinic_id,
        job_type=SEND_ADMIN_ALERT_JOB_TYPE,
        payload={
            "post_id": str(post_id),
            "reason": reason,
            "flags": list(flags),
        },
        run_at=run_at.astimezone(UTC),
        idempotency_key=f"{SEND_ADMIN_ALERT_JOB_TYPE}:{clinic_id}:{post_id}",
    )


def _default_draft_generator(
    session: Session,
    clinic_id: uuid.UUID,
    plan_item_id: uuid.UUID,
) -> DraftResult:
    return generate_article_draft(
        session=session,
        clinic_id=clinic_id,
        plan_item_id=plan_item_id,
    )


def make_plan_month_handler(
    *,
    plan_generator: PlanGenerator | None = None,
    clock: Callable[[], datetime] = _utc_now,
    draft_lead_time: timedelta = DEFAULT_DRAFT_LEAD_TIME,
    next_month_day: int = 1,
    next_month_hour: int = 6,
) -> JobHandler:
    """Create the monthly planning job handler."""

    def handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        clinic = _load_active_clinic(session, clinic_id)
        if clinic is None:
            return

        month_str = str(job.payload["month"])
        year, month_num = parse_year_month(month_str)
        posting_days, posting_time, timezone_name = _extract_clinic_schedule(clinic)
        now = clock().astimezone(UTC)

        slots = compute_monthly_slots(
            year=year,
            month=month_num,
            posting_days=posting_days,
            posting_time=posting_time,
            timezone_name=timezone_name,
            not_before=now,
        )

        job_repo = JobRepository(session)
        if slots:
            if plan_generator is None:
                raise SchedulerError("plan_generator must be configured for plan_month worker")
            plan_items = plan_generator(session, clinic_id, month_str, slots)
            for item, slot in zip(plan_items, slots, strict=False):
                draft_at, _preview_at = compute_stage_times(
                    publish_at=slot,
                    now=now,
                    draft_lead_time=draft_lead_time,
                )
                enqueue_draft_post(
                    job_repo,
                    clinic_id=clinic_id,
                    plan_item_id=item.id,
                    publish_at=slot,
                    run_at=draft_at,
                )

        next_year, next_month = next_month_ym(year, month_num)
        next_run_at = compute_next_month_plan_run_at(
            year=year,
            month=month_num,
            timezone_name=timezone_name,
            day_of_month=next_month_day,
            hour=next_month_hour,
        )
        enqueue_plan_month(
            job_repo,
            clinic_id=clinic_id,
            month=format_year_month(next_year, next_month),
            run_at=next_run_at,
        )

    return handle


def make_draft_post_handler(
    *,
    draft_generator: DraftGenerator | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> JobHandler:
    """Create the draft_post job handler that drafts an article and queues verification."""
    generator = draft_generator or _default_draft_generator

    def handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        clinic = _load_active_clinic(session, clinic_id)
        if clinic is None:
            return

        plan_item_id = uuid.UUID(str(job.payload["plan_item_id"]))
        publish_at = datetime.fromisoformat(str(job.payload["publish_at"]))
        now = clock().astimezone(UTC)

        draft_result = generator(session, clinic_id, plan_item_id)
        enqueue_verify_post(
            JobRepository(session),
            clinic_id=clinic_id,
            post_id=draft_result.post_id,
            publish_at=publish_at,
            run_at=now,
        )

    return handle


def make_verify_post_handler(
    *,
    verifier: PostVerifier | None = None,
    clock: Callable[[], datetime] = _utc_now,
    preview_lead_time: timedelta = DEFAULT_PREVIEW_LEAD_TIME,
) -> JobHandler:
    """Create the verify_post job handler that runs the quality gate and branches."""

    def handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        clinic = _load_active_clinic(session, clinic_id)
        if clinic is None:
            return

        if verifier is None:
            raise SchedulerError("verifier must be configured for verify_post worker")

        post_id = uuid.UUID(str(job.payload["post_id"]))
        publish_at = datetime.fromisoformat(str(job.payload["publish_at"]))
        now = clock().astimezone(UTC)

        report = verifier(session, clinic_id, post_id)
        job_repo = JobRepository(session)
        notification_repo = NotificationRepository(session)

        if report.decision in (
            FactCheckDecision.PASSED,
            FactCheckDecision.REGENERATED_PASSED,
        ):
            PostRepository(session).transition_status(clinic_id, post_id, PostStatus.SCHEDULED)
            _draft_at, preview_at = compute_stage_times(
                publish_at=publish_at,
                now=now,
                preview_lead_time=preview_lead_time,
            )
            notification_repo.create(
                clinic_id,
                post_id=post_id,
                notification_type=POST_PREVIEW_NOTIFICATION_TYPE,
                status="queued",
            )
            enqueue_post_preview(
                job_repo,
                clinic_id=clinic_id,
                post_id=post_id,
                publish_at=publish_at,
                run_at=preview_at,
            )
            enqueue_publish_post(
                job_repo,
                clinic_id=clinic_id,
                post_id=post_id,
                run_at=publish_at,
            )
            return

        flags = list(report.scorecard.flags)
        reject_reasons = list(report.scorecard.reject_reasons)
        reason = (
            f"Quality gate held post {post_id} for review "
            f"(support_rate={report.scorecard.support_rate:.2f}, "
            f"reasons={reject_reasons}, flags={flags})"
        )
        notification_repo.create(
            clinic_id,
            post_id=post_id,
            notification_type=QUALITY_GATE_ALERT_NOTIFICATION_TYPE,
            status="queued",
        )
        enqueue_admin_alert(
            job_repo,
            clinic_id=clinic_id,
            post_id=post_id,
            reason=reason,
            flags=flags,
            run_at=now,
        )

    return handle


def register_scheduler_workers(
    registry: JobRegistry,
    *,
    plan_generator: PlanGenerator | None = None,
    draft_generator: DraftGenerator | None = None,
    verifier: PostVerifier | None = None,
    clock: Callable[[], datetime] = _utc_now,
    draft_lead_time: timedelta = DEFAULT_DRAFT_LEAD_TIME,
    preview_lead_time: timedelta = DEFAULT_PREVIEW_LEAD_TIME,
    next_month_day: int = 1,
    next_month_hour: int = 6,
) -> None:
    """Register plan_month, draft_post, and verify_post handlers on a JobRegistry."""
    registry.register(
        PLAN_MONTH_JOB_TYPE,
        make_plan_month_handler(
            plan_generator=plan_generator,
            clock=clock,
            draft_lead_time=draft_lead_time,
            next_month_day=next_month_day,
            next_month_hour=next_month_hour,
        ),
    )
    registry.register(
        DRAFT_POST_JOB_TYPE,
        make_draft_post_handler(
            draft_generator=draft_generator,
            clock=clock,
        ),
    )
    registry.register(
        VERIFY_POST_JOB_TYPE,
        make_verify_post_handler(
            verifier=verifier,
            clock=clock,
            preview_lead_time=preview_lead_time,
        ),
    )
