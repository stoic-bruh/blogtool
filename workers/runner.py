from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Job, JobStatus
from workers.registry import JobHandler, JobRegistry

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_error(exc: Exception) -> str:
    message = str(exc).strip()
    if message:
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


def calculate_backoff_seconds(
    attempt: int,
    *,
    base_delay_seconds: float,
    max_backoff_seconds: float,
) -> float:
    """Compute capped exponential backoff delay: base * 2**(attempt - 1)."""
    if attempt < 1:
        raise ValueError("attempt must be at least 1.")
    if base_delay_seconds < 0:
        raise ValueError("base_delay_seconds must be non-negative.")
    if max_backoff_seconds < 0:
        raise ValueError("max_backoff_seconds must be non-negative.")

    exponent = attempt - 1
    delay = base_delay_seconds * (2.0**exponent) if exponent < 1024 else max_backoff_seconds
    return min(delay, max_backoff_seconds)


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    """Configuration for retry limits, exponential backoff, and polling."""

    max_attempts: int = 3
    base_delay_seconds: float = 60.0
    max_backoff_seconds: float = 3600.0
    poll_interval_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if self.base_delay_seconds < 0:
            raise ValueError("base_delay_seconds must be non-negative.")
        if self.max_backoff_seconds < 0:
            raise ValueError("max_backoff_seconds must be non-negative.")
        if self.poll_interval_seconds < 0:
            raise ValueError("poll_interval_seconds must be non-negative.")


@dataclass(frozen=True, slots=True)
class JobExecutionResult:
    """Outcome of claiming and processing a single job."""

    job_id: uuid.UUID
    clinic_id: uuid.UUID | None
    job_type: str
    status: JobStatus
    attempts: int
    next_run_at: datetime | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class _ClaimedJob:
    job_id: uuid.UUID
    clinic_id: uuid.UUID | None
    job_type: str
    attempts: int


class JobRunner:
    """Postgres-backed job worker using FOR UPDATE SKIP LOCKED."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        registry: JobRegistry,
        *,
        config: WorkerConfig | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
        on_terminal_failure: Callable[[JobExecutionResult], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._config = config if config is not None else WorkerConfig()
        self._clock = clock
        self._sleep = sleep
        self._on_terminal_failure = on_terminal_failure

    def _now(self) -> datetime:
        current = self._clock()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime.")
        return current

    def _load_scoped_job(
        self,
        session: Session,
        claimed: _ClaimedJob,
        *,
        for_update: bool,
    ) -> Job:
        clinic_filter = (
            Job.clinic_id == claimed.clinic_id
            if claimed.clinic_id is not None
            else Job.clinic_id.is_(None)
        )
        stmt = select(Job).where(and_(Job.id == claimed.job_id, clinic_filter))
        if for_update:
            stmt = stmt.with_for_update()
        job = session.scalars(stmt).first()
        if job is None:
            raise LookupError(f"Claimed job {claimed.job_id} no longer exists.")
        return job

    def _claim_next_job(self) -> _ClaimedJob | None:
        now = self._now()
        with self._session_factory() as session:
            stmt = (
                select(Job)
                .where(
                    and_(
                        Job.status == JobStatus.QUEUED.value,
                        Job.run_at <= now,
                    )
                )
                .order_by(Job.run_at.asc(), Job.created_at.asc(), Job.id.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            job = session.scalars(stmt).first()
            if job is None:
                session.rollback()
                return None

            job.status = JobStatus.RUNNING.value
            job.locked_at = now
            job.attempts += 1
            claimed = _ClaimedJob(
                job_id=job.id,
                clinic_id=job.clinic_id,
                job_type=job.type,
                attempts=job.attempts,
            )
            session.commit()
            return claimed

    def _execute_handler(self, claimed: _ClaimedJob, handler: JobHandler) -> None:
        with self._session_factory() as session:
            try:
                job = self._load_scoped_job(session, claimed, for_update=False)
                handler(session, job)
                session.commit()
            except Exception:
                session.rollback()
                raise

    def _mark_completed(self, claimed: _ClaimedJob) -> JobExecutionResult:
        with self._session_factory() as session:
            job = self._load_scoped_job(session, claimed, for_update=True)
            job.status = JobStatus.COMPLETED.value
            job.locked_at = None
            job.last_error = None
            session.commit()
            return JobExecutionResult(
                job_id=job.id,
                clinic_id=job.clinic_id,
                job_type=job.type,
                status=JobStatus.COMPLETED,
                attempts=job.attempts,
                next_run_at=None,
                last_error=None,
            )

    def _record_failure(
        self,
        claimed: _ClaimedJob,
        *,
        error_message: str,
        allow_retry: bool,
    ) -> JobExecutionResult:
        now = self._now()
        with self._session_factory() as session:
            job = self._load_scoped_job(session, claimed, for_update=True)
            job.last_error = error_message
            job.locked_at = None

            next_run_at: datetime | None
            if allow_retry and job.attempts < self._config.max_attempts:
                delay = calculate_backoff_seconds(
                    job.attempts,
                    base_delay_seconds=self._config.base_delay_seconds,
                    max_backoff_seconds=self._config.max_backoff_seconds,
                )
                retry_at = now + timedelta(seconds=delay)
                next_run_at = retry_at
                job.status = JobStatus.QUEUED.value
                job.run_at = retry_at
                final_status = JobStatus.QUEUED
                logger.warning(
                    "Job %s (%s) attempt %d/%d failed; retrying in %.2fs: %s",
                    job.id,
                    job.type,
                    job.attempts,
                    self._config.max_attempts,
                    delay,
                    error_message,
                    extra={
                        "job_id": str(job.id),
                        "clinic_id": str(job.clinic_id) if job.clinic_id else None,
                        "job_type": job.type,
                    },
                )
            else:
                next_run_at = None
                job.status = JobStatus.FAILED.value
                final_status = JobStatus.FAILED
                logger.error(
                    "Job %s (%s) failed permanently on attempt %d: %s",
                    job.id,
                    job.type,
                    job.attempts,
                    error_message,
                    extra={
                        "job_id": str(job.id),
                        "clinic_id": str(job.clinic_id) if job.clinic_id else None,
                        "job_type": job.type,
                    },
                )

            session.commit()
            result = JobExecutionResult(
                job_id=job.id,
                clinic_id=job.clinic_id,
                job_type=job.type,
                status=final_status,
                attempts=job.attempts,
                next_run_at=next_run_at,
                last_error=job.last_error,
            )

        if final_status == JobStatus.FAILED and self._on_terminal_failure is not None:
            try:
                self._on_terminal_failure(result)
            except Exception:
                logger.exception(
                    "Terminal failure callback raised an error for job %s", result.job_id
                )

        return result

    def run_once(self) -> JobExecutionResult | None:
        """Claim and process at most one due job."""
        claimed = self._claim_next_job()
        if claimed is None:
            return None

        handler = self._registry.lookup(claimed.job_type)
        if handler is None:
            return self._record_failure(
                claimed,
                error_message=f"No handler registered for job type: {claimed.job_type!r}",
                allow_retry=False,
            )

        try:
            self._execute_handler(claimed, handler)
        except Exception as exc:
            return self._record_failure(
                claimed,
                error_message=_format_error(exc),
                allow_retry=True,
            )

        return self._mark_completed(claimed)

    def run_forever(
        self,
        *,
        stop_event: threading.Event | None = None,
        max_jobs: int | None = None,
    ) -> list[JobExecutionResult]:
        """Continuously poll and execute due jobs until stopped or max_jobs reached."""
        if max_jobs is not None and max_jobs < 1:
            raise ValueError("max_jobs must be at least 1 when provided.")

        results: list[JobExecutionResult] = []
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_jobs is not None and len(results) >= max_jobs:
                break

            result = self.run_once()
            if result is not None:
                results.append(result)
                continue

            if stop_event is not None:
                stop_event.wait(self._config.poll_interval_seconds)
            else:
                self._sleep(self._config.poll_interval_seconds)

        return results
