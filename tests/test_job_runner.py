from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Clinic, Job, JobStatus
from app.db.repositories import (
    ClinicRepository,
    JobRepository,
    NotificationRepository,
    SystemJobRepository,
)
from app.db.session import create_session_factory
from workers.registry import JobHandlerRegistrationError, JobRegistry
from workers.runner import JobExecutionResult, JobRunner, WorkerConfig


class FakeClock:
    """Controllable UTC clock for deterministic backoff tests."""

    def __init__(self, current: datetime) -> None:
        self._current = current

    def __call__(self) -> datetime:
        return self._current

    def advance(self, seconds: float) -> datetime:
        self._current = self._current + timedelta(seconds=seconds)
        return self._current


@dataclass
class JobTestContext:
    """Committed DB helper that cleans up created clinics and system jobs on teardown."""

    session_factory: sessionmaker[Session]
    clinic_ids: list[uuid.UUID] = field(default_factory=list)
    system_job_ids: list[uuid.UUID] = field(default_factory=list)

    def create_clinic(self, name: str = "Riverstone Dental") -> Clinic:
        with self.session_factory() as session:
            clinic = ClinicRepository(session).create(
                name=name,
                website="https://riverstone.example.com",
                niche="dentistry",
                timezone="UTC",
                whatsapp_number="+15550001111",
                bridge_url="https://riverstone.example.com/bridge.php",
                bridge_secret_encrypted="enc-test-secret",
            )
            session.commit()
            self.clinic_ids.append(clinic.id)
            return clinic

    def enqueue_clinic_job(
        self,
        clinic_id: uuid.UUID,
        *,
        job_type: str,
        payload: dict[str, object],
        run_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        with self.session_factory() as session:
            job = JobRepository(session).enqueue(
                clinic_id,
                job_type=job_type,
                payload=payload,
                run_at=run_at,
                idempotency_key=idempotency_key,
            )
            session.commit()
            return job

    def enqueue_system_job(
        self,
        *,
        job_type: str,
        payload: dict[str, object],
        run_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        with self.session_factory() as session:
            job = SystemJobRepository(session).enqueue(
                job_type=job_type,
                payload=payload,
                run_at=run_at,
                idempotency_key=idempotency_key,
            )
            session.commit()
            self.system_job_ids.append(job.id)
            return job

    def cleanup(self) -> None:
        with self.session_factory() as session:
            if self.system_job_ids:
                session.execute(delete(Job).where(Job.id.in_(self.system_job_ids)))
            if self.clinic_ids:
                session.execute(delete(Clinic).where(Clinic.id.in_(self.clinic_ids)))
            session.commit()


@pytest.fixture
def job_ctx(db_engine: Engine) -> Generator[JobTestContext, None, None]:
    """Provide a real committed session context for multi-connection worker tests."""
    factory = create_session_factory(db_engine)
    ctx = JobTestContext(session_factory=factory)
    try:
        yield ctx
    finally:
        ctx.cleanup()


def test_two_workers_run_single_job_exactly_once(job_ctx: JobTestContext) -> None:
    clinic = job_ctx.create_clinic("Concurrent Care Clinic")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    job = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="send_preview",
        payload={"post_id": "post-1"},
        run_at=now,
    )

    executions: list[uuid.UUID] = []
    exec_lock = threading.Lock()
    start_barrier = threading.Barrier(2)

    def handle_preview(session: Session, claimed_job: Job) -> None:
        assert claimed_job.clinic_id == clinic.id
        NotificationRepository(session).create(
            clinic.id,
            post_id=None,
            notification_type="preview_test",
            status="sent",
        )
        with exec_lock:
            executions.append(claimed_job.id)

    registry = JobRegistry()
    registry.register("send_preview", handle_preview)

    clock = FakeClock(now)
    worker_a = JobRunner(job_ctx.session_factory, registry, clock=clock)
    worker_b = JobRunner(job_ctx.session_factory, registry, clock=clock)

    def run_worker(worker: JobRunner) -> JobExecutionResult | None:
        start_barrier.wait(timeout=5.0)
        return worker.run_once()

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a: Future[JobExecutionResult | None] = pool.submit(run_worker, worker_a)
        future_b: Future[JobExecutionResult | None] = pool.submit(run_worker, worker_b)
        results = [future_a.result(timeout=10.0), future_b.result(timeout=10.0)]

    completed_results = [res for res in results if res is not None]
    assert len(completed_results) == 1
    assert completed_results[0].job_id == job.id
    assert completed_results[0].status == JobStatus.COMPLETED
    assert completed_results[0].attempts == 1
    assert executions == [job.id]

    with job_ctx.session_factory() as session:
        stored_job = JobRepository(session).get_by_id_for_clinic(clinic.id, job.id)
        assert stored_job is not None
        assert stored_job.status == JobStatus.COMPLETED.value
        assert stored_job.attempts == 1
        assert stored_job.locked_at is None
        assert stored_job.last_error is None

        notifications = NotificationRepository(session).list_for_clinic(clinic.id)
        assert len(notifications) == 1


def test_two_workers_process_batch_with_each_job_run_once(job_ctx: JobTestContext) -> None:
    clinic = job_ctx.create_clinic("Batch Clinic")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    expected_ids = {
        job_ctx.enqueue_clinic_job(
            clinic.id,
            job_type="batch_task",
            payload={"index": idx},
            run_at=now + timedelta(seconds=idx),
        ).id
        for idx in range(6)
    }

    executed_ids: list[uuid.UUID] = []
    exec_lock = threading.Lock()
    stop_event = threading.Event()

    def handle_batch(session: Session, claimed_job: Job) -> None:
        with exec_lock:
            executed_ids.append(claimed_job.id)
            if len(executed_ids) == len(expected_ids):
                stop_event.set()

    registry = JobRegistry()
    registry.register("batch_task", handle_batch)
    config = WorkerConfig(poll_interval_seconds=0.01)
    clock = FakeClock(now + timedelta(seconds=10))

    worker_a = JobRunner(job_ctx.session_factory, registry, config=config, clock=clock)
    worker_b = JobRunner(job_ctx.session_factory, registry, config=config, clock=clock)

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(worker_a.run_forever, stop_event=stop_event)
        future_b = pool.submit(worker_b.run_forever, stop_event=stop_event)
        results_a = future_a.result(timeout=10.0)
        results_b = future_b.result(timeout=10.0)

    all_results = results_a + results_b
    assert len(all_results) == len(expected_ids)
    assert len(executed_ids) == len(expected_ids)
    assert set(executed_ids) == expected_ids


def test_claim_uses_for_update_skip_locked_under_row_lock(job_ctx: JobTestContext) -> None:
    clinic = job_ctx.create_clinic("Skip Locked Clinic")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    job_1 = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="ordered_task",
        payload={"order": 1},
        run_at=now,
    )
    job_2 = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="ordered_task",
        payload={"order": 2},
        run_at=now + timedelta(seconds=1),
    )

    executed: list[uuid.UUID] = []
    registry = JobRegistry()
    registry.register("ordered_task", lambda _session, j: executed.append(j.id))

    worker = JobRunner(
        job_ctx.session_factory,
        registry,
        clock=FakeClock(now + timedelta(seconds=5)),
    )

    locker_session = job_ctx.session_factory()
    try:
        locked_row = locker_session.scalars(
            select(Job).where(Job.id == job_1.id).with_for_update()
        ).first()
        assert locked_row is not None

        # job_1 is due earlier than job_2, but locked: SKIP LOCKED must claim job_2 immediately.
        first_result = worker.run_once()
        assert first_result is not None
        assert first_result.job_id == job_2.id
        assert first_result.status == JobStatus.COMPLETED
    finally:
        locker_session.rollback()
        locker_session.close()

    second_result = worker.run_once()
    assert second_result is not None
    assert second_result.job_id == job_1.id
    assert second_result.status == JobStatus.COMPLETED
    assert executed == [job_2.id, job_1.id]


def test_failing_job_retries_with_exponential_backoff_and_ends_failed(
    job_ctx: JobTestContext,
) -> None:
    clinic = job_ctx.create_clinic("Retry Clinic")
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    clock = FakeClock(t0)

    job = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="flaky_publish",
        payload={"attempt_test": True},
        run_at=t0,
    )

    def always_fail(session: Session, claimed_job: Job) -> None:
        # Write a tenant record before failing to prove handler writes roll back on error.
        NotificationRepository(session).create(
            clinic.id,
            post_id=None,
            notification_type="should_rollback",
            status="queued",
        )
        raise RuntimeError(f"bridge timeout on attempt {claimed_job.attempts}")

    registry = JobRegistry()
    registry.register("flaky_publish", always_fail)
    config = WorkerConfig(
        max_attempts=3,
        base_delay_seconds=60.0,
        max_backoff_seconds=3600.0,
    )
    worker = JobRunner(job_ctx.session_factory, registry, config=config, clock=clock)

    # Attempt 1 fails -> queued with 60s backoff (60 * 2^0).
    res1 = worker.run_once()
    assert res1 is not None
    assert res1.status == JobStatus.QUEUED
    assert res1.attempts == 1
    assert res1.next_run_at == t0 + timedelta(seconds=60)
    assert res1.last_error == "RuntimeError: bridge timeout on attempt 1"

    # Not due yet at +59s.
    clock.advance(59)
    assert worker.run_once() is None

    # Attempt 2 fails at +60s -> queued with 120s backoff (60 * 2^1).
    clock.advance(1)
    res2 = worker.run_once()
    assert res2 is not None
    assert res2.status == JobStatus.QUEUED
    assert res2.attempts == 2
    assert res2.next_run_at == t0 + timedelta(seconds=180)
    assert res2.last_error == "RuntimeError: bridge timeout on attempt 2"

    # Not due yet at +179s.
    clock.advance(119)
    assert worker.run_once() is None

    # Attempt 3 fails at +180s -> terminal failed.
    clock.advance(1)
    res3 = worker.run_once()
    assert res3 is not None
    assert res3.status == JobStatus.FAILED
    assert res3.attempts == 3
    assert res3.next_run_at is None
    assert res3.last_error == "RuntimeError: bridge timeout on attempt 3"

    # Terminal failed job is never claimed again.
    clock.advance(10_000)
    assert worker.run_once() is None

    with job_ctx.session_factory() as session:
        stored = JobRepository(session).get_by_id_for_clinic(clinic.id, job.id)
        assert stored is not None
        assert stored.status == JobStatus.FAILED.value
        assert stored.attempts == 3
        assert stored.locked_at is None
        assert stored.last_error == "RuntimeError: bridge timeout on attempt 3"

        # Every failed handler attempt rolled back its partial DB writes.
        assert NotificationRepository(session).list_for_clinic(clinic.id) == []


def test_retry_backoff_respects_max_backoff_cap(job_ctx: JobTestContext) -> None:
    clinic = job_ctx.create_clinic("Backoff Cap Clinic")
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    clock = FakeClock(t0)

    job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="capped_retry",
        payload={},
        run_at=t0,
    )

    def fail_always(_session: Session, _job: Job) -> None:
        raise ValueError("rate limited")

    registry = JobRegistry()
    registry.register("capped_retry", fail_always)
    config = WorkerConfig(
        max_attempts=4,
        base_delay_seconds=60.0,
        max_backoff_seconds=100.0,
    )
    worker = JobRunner(job_ctx.session_factory, registry, config=config, clock=clock)

    res1 = worker.run_once()
    assert res1 is not None
    assert res1.next_run_at == t0 + timedelta(seconds=60)

    clock.advance(60)
    res2 = worker.run_once()
    assert res2 is not None
    assert res2.next_run_at == t0 + timedelta(seconds=160)

    clock.advance(100)
    res3 = worker.run_once()
    assert res3 is not None
    assert res3.next_run_at == t0 + timedelta(seconds=260)

    clock.advance(100)
    res4 = worker.run_once()
    assert res4 is not None
    assert res4.status == JobStatus.FAILED
    assert res4.attempts == 4


def test_transient_failure_succeeds_on_retry_and_clears_last_error(
    job_ctx: JobTestContext,
) -> None:
    clinic = job_ctx.create_clinic("Transient Recovery Clinic")
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    clock = FakeClock(t0)

    job = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="recovering_job",
        payload={},
        run_at=t0,
    )

    def fail_then_succeed(_session: Session, claimed_job: Job) -> None:
        if claimed_job.attempts == 1:
            raise RuntimeError("temporary outage")

    registry = JobRegistry()
    registry.register("recovering_job", fail_then_succeed)
    config = WorkerConfig(max_attempts=3, base_delay_seconds=30.0)
    worker = JobRunner(job_ctx.session_factory, registry, config=config, clock=clock)

    res1 = worker.run_once()
    assert res1 is not None
    assert res1.status == JobStatus.QUEUED
    assert res1.attempts == 1

    clock.advance(30)
    res2 = worker.run_once()
    assert res2 is not None
    assert res2.status == JobStatus.COMPLETED
    assert res2.attempts == 2
    assert res2.last_error is None

    with job_ctx.session_factory() as session:
        stored = JobRepository(session).get_by_id_for_clinic(clinic.id, job.id)
        assert stored is not None
        assert stored.status == JobStatus.COMPLETED.value
        assert stored.attempts == 2
        assert stored.last_error is None
        assert stored.locked_at is None


def test_unregistered_job_type_fails_immediately_without_retry(
    job_ctx: JobTestContext,
) -> None:
    clinic = job_ctx.create_clinic("Unknown Handler Clinic")
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    clock = FakeClock(t0)

    job = job_ctx.enqueue_clinic_job(
        clinic.id,
        job_type="unregistered_type",
        payload={},
        run_at=t0,
    )

    registry = JobRegistry()
    worker = JobRunner(
        job_ctx.session_factory,
        registry,
        config=WorkerConfig(max_attempts=3, base_delay_seconds=10.0),
        clock=clock,
    )

    res = worker.run_once()
    assert res is not None
    assert res.status == JobStatus.FAILED
    assert res.attempts == 1
    assert res.next_run_at is None
    assert res.last_error is not None
    assert "unregistered_type" in res.last_error

    clock.advance(3600)
    assert worker.run_once() is None

    with job_ctx.session_factory() as session:
        stored = JobRepository(session).get_by_id_for_clinic(clinic.id, job.id)
        assert stored is not None
        assert stored.status == JobStatus.FAILED.value
        assert stored.attempts == 1
        assert stored.locked_at is None


def test_idempotency_key_prevents_duplicates_across_clinic_concurrency_and_system_jobs(
    job_ctx: JobTestContext,
) -> None:
    clinic_a = job_ctx.create_clinic("Clinic A")
    clinic_b = job_ctx.create_clinic("Clinic B")
    key = f"plan:2026-12:{uuid.uuid4().hex}"

    # Duplicate clinic enqueue returns the same job.
    job_a1 = job_ctx.enqueue_clinic_job(
        clinic_a.id,
        job_type="plan_month",
        payload={"month": "2026-12"},
        idempotency_key=key,
    )
    job_a2 = job_ctx.enqueue_clinic_job(
        clinic_a.id,
        job_type="plan_month",
        payload={"month": "2026-12"},
        idempotency_key=key,
    )
    assert job_a1.id == job_a2.id

    # Same idempotency key for a different clinic is isolated and allowed.
    job_b = job_ctx.enqueue_clinic_job(
        clinic_b.id,
        job_type="plan_month",
        payload={"month": "2026-12"},
        idempotency_key=key,
    )
    assert job_b.id != job_a1.id

    # Concurrent enqueue with the same (clinic_id, idempotency_key) creates only one row.
    concurrent_key = f"concurrent:{uuid.uuid4().hex}"
    barrier = threading.Barrier(2)

    def concurrent_enqueue() -> uuid.UUID:
        barrier.wait(timeout=5.0)
        created = job_ctx.enqueue_clinic_job(
            clinic_a.id,
            job_type="draft_post",
            payload={"slot": 1},
            idempotency_key=concurrent_key,
        )
        return created.id

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(concurrent_enqueue)
        f2 = pool.submit(concurrent_enqueue)
        id1 = f1.result(timeout=10.0)
        id2 = f2.result(timeout=10.0)

    assert id1 == id2

    with job_ctx.session_factory() as session:
        clinic_a_jobs = JobRepository(session).list_for_clinic(clinic_a.id)
        assert len(clinic_a_jobs) == 2

    # System jobs deduplicate independently when clinic_id is NULL.
    sys_key = f"sys:cleanup:{uuid.uuid4().hex}"
    sys_1 = job_ctx.enqueue_system_job(
        job_type="system_cleanup",
        payload={},
        idempotency_key=sys_key,
    )
    sys_2 = job_ctx.enqueue_system_job(
        job_type="system_cleanup",
        payload={},
        idempotency_key=sys_key,
    )
    assert sys_1.id == sys_2.id
    assert sys_1.clinic_id is None


def test_registry_rejects_duplicate_and_empty_job_types() -> None:
    registry = JobRegistry()

    with pytest.raises(JobHandlerRegistrationError):
        registry.register("   ", lambda _session, _job: None)

    registry.register("publish_post", lambda _session, _job: None)
    with pytest.raises(JobHandlerRegistrationError):
        registry.register("publish_post", lambda _session, _job: None)
