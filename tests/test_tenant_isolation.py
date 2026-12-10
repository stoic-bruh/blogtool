from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.db.models import PostStatus
from app.db.repositories import (
    ClinicRepository,
    ContentPlanRepository,
    InvalidPostStatusTransitionError,
    JobRepository,
    LLMUsageRepository,
    NotificationRepository,
    PlanItemRepository,
    PostRepository,
    PostVersionRepository,
    PublishLogRepository,
    SourceRepository,
    SystemSourceRepository,
)


def _create_clinic_pair(session: Session) -> tuple[object, object]:
    repo = ClinicRepository(session)
    clinic_a = repo.create(
        name="Apex Dental Studio",
        website="https://apexdental.example.com",
        niche="dentistry",
        timezone="Asia/Kolkata",
        whatsapp_number="+919800000001",
        bridge_url="https://apexdental.example.com/wp-bridge.php",
        bridge_secret_encrypted="enc-secret-a",
        whatsapp_consent=True,
        whatsapp_consent_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )
    clinic_b = repo.create(
        name="Peak Ortho Care",
        website="https://peakortho.example.com",
        niche="orthopedics",
        timezone="Asia/Kolkata",
        whatsapp_number="+919800000002",
        bridge_url="https://peakortho.example.com/wp-bridge.php",
        bridge_secret_encrypted="enc-secret-b",
        whatsapp_consent=True,
        whatsapp_consent_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    return clinic_a, clinic_b


def test_query_for_clinic_a_never_returns_clinic_b_rows(db_session: Session) -> None:
    """Prove every tenant repository query for Clinic A excludes Clinic B rows."""
    clinic_a, clinic_b = _create_clinic_pair(db_session)
    a_id = clinic_a.id  # type: ignore[attr-defined]
    b_id = clinic_b.id  # type: ignore[attr-defined]

    system_source_repo = SystemSourceRepository(db_session)
    shared_doc_a = system_source_repo.create_shared_document(
        niche="dentistry",
        url="https://example.org/shared-dental",
        title="Shared Dental Standard",
        publisher="ADA",
        license_note="Public",
        added_by="admin@system.test",
        approved=True,
    )

    source_repo = SourceRepository(db_session)
    doc_a = source_repo.create_document(
        a_id,
        url="https://example.org/dental-guideline",
        title="Dental Caries Prevention",
        publisher="WHO",
        license_note="CC BY 4.0",
        added_by="curator@clinic.test",
        approved=True,
    )
    doc_b = source_repo.create_document(
        b_id,
        url="https://example.org/ortho-guideline",
        title="Knee Rehab Protocol",
        publisher="NHS",
        license_note="OGL",
        added_by="curator@clinic.test",
        approved=True,
    )
    chunk_a = source_repo.add_chunk(
        a_id,
        document_id=doc_a.id,
        chunk_index=0,
        text="Brushing twice daily with fluoride reduces enamel demineralization.",
        embedding=[0.01] * 1536,
    )
    source_repo.add_chunk(
        b_id,
        document_id=doc_b.id,
        chunk_index=0,
        text="Progressive quadriceps loading supports patellofemoral recovery.",
        embedding=[0.02] * 1536,
    )

    plan_repo = ContentPlanRepository(db_session)
    item_repo = PlanItemRepository(db_session)
    plan_a = plan_repo.create(a_id, month="2026-12", status="active")
    plan_b = plan_repo.create(b_id, month="2026-12", status="active")
    item_a = item_repo.create(
        a_id,
        content_plan_id=plan_a.id,
        topic="Root canal recovery timeline",
        primary_keyword="root canal recovery",
    )
    item_b = item_repo.create(
        b_id,
        content_plan_id=plan_b.id,
        topic="Rotator cuff physical therapy",
        primary_keyword="rotator cuff rehab",
    )

    post_repo = PostRepository(db_session)
    version_repo = PostVersionRepository(db_session)
    post_a = post_repo.create(
        a_id,
        plan_item_id=item_a.id,
        title="What to Expect After a Root Canal",
        slug="what-to-expect-after-root-canal",
    )
    post_b = post_repo.create(
        b_id,
        plan_item_id=item_b.id,
        title="Rotator Cuff Recovery Guide",
        slug="rotator-cuff-recovery-guide",
    )
    version_repo.create_snapshot(
        a_id,
        post_id=post_a.id,
        version=1,
        snapshot={"title": post_a.title},
        reason="initial_draft",
    )
    version_repo.create_snapshot(
        b_id,
        post_id=post_b.id,
        version=1,
        snapshot={"title": post_b.title},
        reason="initial_draft",
    )

    job_repo = JobRepository(db_session)
    job_a = job_repo.enqueue(a_id, job_type="draft_post", payload={"post_id": str(post_a.id)})
    job_b = job_repo.enqueue(b_id, job_type="draft_post", payload={"post_id": str(post_b.id)})

    notif_repo = NotificationRepository(db_session)
    notif_repo.create(
        a_id,
        post_id=post_a.id,
        notification_type="whatsapp_preview",
        status="sent",
        provider_message_id="wamid.a1",
    )
    notif_repo.create(
        b_id,
        post_id=post_b.id,
        notification_type="whatsapp_preview",
        status="sent",
        provider_message_id="wamid.b1",
    )

    log_repo = PublishLogRepository(db_session)
    log_repo.create(a_id, post_id=post_a.id, action="publish", result="success")
    log_repo.create(b_id, post_id=post_b.id, action="publish", result="success")

    usage_repo = LLMUsageRepository(db_session)
    usage_repo.record(
        a_id,
        task="drafting",
        model="gpt-4o-mini",
        input_tokens=500,
        output_tokens=900,
        cost=Decimal("0.001250"),
    )
    usage_repo.record(
        b_id,
        task="drafting",
        model="gpt-4o-mini",
        input_tokens=800,
        output_tokens=1200,
        cost=Decimal("0.002000"),
    )

    approved_docs_a = source_repo.list_approved_documents(a_id)
    assert [d.id for d in approved_docs_a] == [shared_doc_a.id, doc_a.id]
    assert [c.id for c in source_repo.list_chunks_for_document(a_id, doc_a.id)] == [chunk_a.id]
    assert source_repo.list_chunks_for_document(a_id, doc_b.id) == []

    assert [p.id for p in plan_repo.list_for_clinic(a_id)] == [plan_a.id]
    assert plan_repo.get_by_id(a_id, plan_b.id) is None
    assert item_repo.get_by_id(a_id, item_a.id) is not None
    assert item_repo.get_by_id(a_id, item_b.id) is None
    assert item_repo.list_for_plan(a_id, plan_b.id) == []

    assert [p.id for p in post_repo.list_for_clinic(a_id)] == [post_a.id]
    assert post_repo.get_by_id(a_id, post_b.id) is None

    assert len(version_repo.list_for_post(a_id, post_a.id)) == 1
    assert version_repo.list_for_post(a_id, post_b.id) == []

    assert [j.id for j in job_repo.list_for_clinic(a_id)] == [job_a.id]
    assert job_repo.get_by_id_for_clinic(a_id, job_a.id) is not None
    assert job_repo.get_by_id_for_clinic(a_id, job_b.id) is None

    notifs_a = notif_repo.list_for_clinic(a_id)
    assert len(notifs_a) == 1
    assert all(n.clinic_id == a_id for n in notifs_a)

    logs_a = log_repo.list_for_clinic(a_id)
    assert len(logs_a) == 1
    assert all(entry.clinic_id == a_id for entry in logs_a)

    usages_a = usage_repo.list_for_clinic(a_id)
    assert len(usages_a) == 1
    assert all(u.clinic_id == a_id for u in usages_a)

    # Cross-tenant write rejections
    with pytest.raises(LookupError):
        source_repo.add_chunk(a_id, document_id=doc_b.id, chunk_index=1, text="Cross-tenant chunk")
    with pytest.raises(LookupError):
        source_repo.add_chunk(a_id, document_id=shared_doc_a.id, chunk_index=1, text="Shared chunk")
    with pytest.raises(LookupError):
        post_repo.create(a_id, plan_item_id=item_b.id, title="Leaked", slug="leaked-item")
    with pytest.raises(LookupError):
        version_repo.create_snapshot(
            a_id, post_id=post_b.id, version=2, snapshot={}, reason="cross_tenant"
        )
    with pytest.raises(LookupError):
        notif_repo.create(a_id, post_id=post_b.id, notification_type="whatsapp_preview")
    with pytest.raises(LookupError):
        log_repo.create(a_id, post_id=post_b.id, action="publish", result="failed")


def test_post_status_flow_and_on_hold_blocks_publishing(db_session: Session) -> None:
    """Verify Section 5 status transitions and publish/preview eligibility rules."""
    clinic_a, _ = _create_clinic_pair(db_session)
    post_repo = PostRepository(db_session)
    post = post_repo.create(clinic_a.id, title="Fluoride Facts", slug="fluoride-facts")  # type: ignore[attr-defined]

    with pytest.raises(InvalidPostStatusTransitionError):
        post_repo.assert_can_preview_or_publish(clinic_a.id, post.id, action="publish")  # type: ignore[attr-defined]

    post_repo.transition_status(clinic_a.id, post.id, PostStatus.DRAFTING)  # type: ignore[attr-defined]
    post_repo.transition_status(clinic_a.id, post.id, PostStatus.DRAFTED)  # type: ignore[attr-defined]
    post_repo.transition_status(clinic_a.id, post.id, PostStatus.CHECKING)  # type: ignore[attr-defined]
    post_repo.transition_status(clinic_a.id, post.id, PostStatus.APPROVED)  # type: ignore[attr-defined]
    post_repo.assert_can_preview_or_publish(clinic_a.id, post.id, action="preview")  # type: ignore[attr-defined]

    post_repo.transition_status(clinic_a.id, post.id, PostStatus.PREVIEW_SENT)  # type: ignore[attr-defined]
    post_repo.transition_status(clinic_a.id, post.id, PostStatus.ON_HOLD)  # type: ignore[attr-defined]

    with pytest.raises(InvalidPostStatusTransitionError):
        post_repo.assert_can_preview_or_publish(clinic_a.id, post.id, action="publish")  # type: ignore[attr-defined]

    post_repo.transition_status(clinic_a.id, post.id, PostStatus.PUBLISHING)  # type: ignore[attr-defined]
    post_repo.transition_status(clinic_a.id, post.id, PostStatus.PUBLISHED)  # type: ignore[attr-defined]
    assert post.status == PostStatus.PUBLISHED.value
