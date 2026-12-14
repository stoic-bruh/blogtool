from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Clinic, ContentPlan, Job, JobStatus, PlanItem
from app.db.repositories import LLMUsageRepository


def list_all_clinics(session: Session) -> list[Clinic]:
    stmt = select(Clinic).order_by(Clinic.created_at.desc())
    return list(session.scalars(stmt).all())


def list_content_plans_for_clinic(session: Session, clinic_id: UUID) -> list[ContentPlan]:
    stmt = (
        select(ContentPlan)
        .where(ContentPlan.clinic_id == clinic_id)
        .order_by(ContentPlan.month.desc())
    )
    return list(session.scalars(stmt).all())


def list_plan_items_for_clinic(session: Session, clinic_id: UUID) -> list[PlanItem]:
    stmt = (
        select(PlanItem).where(PlanItem.clinic_id == clinic_id).order_by(PlanItem.created_at.desc())
    )
    return list(session.scalars(stmt).all())


def get_clinic_ai_cost_usd(session: Session, clinic_id: UUID) -> Decimal:
    usages = LLMUsageRepository(session).list_for_clinic(clinic_id)
    total = Decimal("0.0000")
    for usage in usages:
        total += Decimal(str(usage.cost))
    return total


def reschedule_job_now(
    session: Session,
    clinic_id: UUID,
    job_id: UUID,
    *,
    now: datetime,
) -> Job | None:
    stmt = select(Job).where(Job.clinic_id == clinic_id, Job.id == job_id)
    job = session.scalar(stmt)
    if job is None:
        return None
    job.status = JobStatus.QUEUED.value
    job.run_at = now
    session.flush()
    return job
