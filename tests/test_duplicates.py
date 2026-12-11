from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

import llm
from app.clinic_profile import ClinicProfileCreate
from app.db.models import Clinic, Post, PostStatus
from app.db.repositories import ClinicRepository, PostRepository
from planning.dataforseo import FakeDataForSEOClient, KeywordIdea
from planning.duplicates import (
    DuplicateMatch,
    DuplicateTopicError,
    assert_not_duplicate_before_drafting,
    build_duplicate_embedding_text,
    embed_post_text,
    find_duplicate_posts,
    load_duplicate_threshold,
)
from planning.keyword_plan import (
    TopicCandidate,
    TopicPlanLLMOutput,
    generate_keyword_plan,
)
from sources.embeddings import FakeEmbeddingProvider


def _create_clinic(db_session: Session, slug_prefix: str = "clinic") -> Clinic:
    suffix = uuid4().hex[:8]
    profile = ClinicProfileCreate(
        name=f"Clinic {slug_prefix} {suffix}",
        website=f"https://{slug_prefix}-{suffix}.example.com",
        specialty="General Dentistry",
        services=["dental implants", "root canal therapy"],
        locations=["Austin, TX"],
        common_patient_questions=[
            "How long do dental implants last?",
            "Does a root canal hurt?",
            "What is the recovery time for implants?",
            "How much does a crown cost?",
            "Do you accept dental insurance?",
        ],
        posting_frequency="weekly",
        posting_days=["Monday"],
        posting_time="09:00",
    )
    created = ClinicRepository(db_session).create_with_profile(profile)
    clinic = ClinicRepository(db_session).get_by_id(created.id)
    assert clinic is not None
    return clinic


def _create_embedded_post(
    db_session: Session,
    *,
    clinic_id: UUID,
    title: str,
    primary_keyword: str,
    summary: str,
    embedder: FakeEmbeddingProvider,
    slug: str | None = None,
) -> Post:
    post_repo = PostRepository(db_session)
    post = post_repo.create(
        clinic_id,
        title=title,
        slug=slug or f"{uuid4().hex[:8]}-post",
        meta_description=summary[:150],
        h1=title,
        summary=summary,
        sections=[{"heading": "Overview", "body": summary}],
        faqs=[],
        internal_links=[],
        cta={"text": "Book an appointment today."},
        claims=[],
        scorecard={},
        status=PostStatus.PUBLISHED,
    )
    text = build_duplicate_embedding_text(
        title=title,
        primary_keyword=primary_keyword,
        summary=summary,
    )
    vector = embedder.embed_texts([text])[0]
    return post_repo.set_embedding(clinic_id, post.id, vector)


def test_load_duplicate_threshold_from_config() -> None:
    threshold = load_duplicate_threshold()
    assert isinstance(threshold, float)
    assert threshold == pytest.approx(0.60)


def test_find_duplicate_posts_flags_near_duplicates_and_allows_distinct(
    db_session: Session,
) -> None:
    clinic = _create_clinic(db_session, "dental")
    embedder = FakeEmbeddingProvider()

    existing = _create_embedded_post(
        db_session,
        clinic_id=clinic.id,
        title="Dental Implants in Austin",
        primary_keyword="dental implants austin",
        summary="Learn how dental implants restore missing teeth and jaw stability in Austin.",
        embedder=embedder,
    )

    near_dup_matches = find_duplicate_posts(
        db_session,
        clinic.id,
        title="Complete Guide to Dental Implants in Austin",
        primary_keyword="dental implants austin guide",
        summary="A complete guide to dental implants and long-term tooth replacement in Austin.",
        embedder=embedder,
    )
    assert len(near_dup_matches) >= 1
    assert isinstance(near_dup_matches[0], DuplicateMatch)
    assert near_dup_matches[0].post_id == existing.id
    assert near_dup_matches[0].similarity >= 0.60

    distinct_matches = find_duplicate_posts(
        db_session,
        clinic.id,
        title="Pediatric Asthma Triggers During Spring Pollen Season",
        primary_keyword="pediatric asthma spring triggers",
        summary="Practical steps for parents managing children's asthma symptoms outdoors.",
        embedder=embedder,
    )
    assert distinct_matches == []


def test_assert_not_duplicate_before_drafting_raises_and_passes(
    db_session: Session,
) -> None:
    clinic = _create_clinic(db_session, "endo")
    embedder = FakeEmbeddingProvider()

    _create_embedded_post(
        db_session,
        clinic_id=clinic.id,
        title="7 Early Warning Signs You Might Need a Root Canal",
        primary_keyword="root canal warning signs",
        summary=(
            "Spot tooth pain, heat sensitivity, and gum swelling that can indicate pulp infection."
        ),
        embedder=embedder,
    )

    with pytest.raises(DuplicateTopicError) as exc_info:
        assert_not_duplicate_before_drafting(
            db_session,
            clinic.id,
            title="Warning Signs You Might Need Root Canal Therapy",
            primary_keyword="root canal therapy warning signs",
            summary="Key warning signs and symptoms showing when root canal therapy may be needed.",
            embedder=embedder,
        )
    assert len(exc_info.value.matches) >= 1
    assert exc_info.value.matches[0].similarity >= 0.60

    assert_not_duplicate_before_drafting(
        db_session,
        clinic.id,
        title="How Physical Therapy Helps Lower Back Strain After Desk Work",
        primary_keyword="physical therapy lower back desk strain",
        summary="Targeted mobility and core exercises to relieve lower back stiffness.",
        embedder=embedder,
    )


def test_tenant_isolation_in_duplicate_detection(
    db_session: Session,
) -> None:
    clinic_a = _create_clinic(db_session, "clinic-a")
    clinic_b = _create_clinic(db_session, "clinic-b")
    embedder = FakeEmbeddingProvider()

    _create_embedded_post(
        db_session,
        clinic_id=clinic_a.id,
        title="Dental Implants in Austin",
        primary_keyword="dental implants austin",
        summary="Complete guide to dental implants and tooth restoration in Austin.",
        embedder=embedder,
    )

    matches_for_b = find_duplicate_posts(
        db_session,
        clinic_b.id,
        title="Dental Implants in Austin",
        primary_keyword="dental implants austin",
        summary="Complete guide to dental implants and tooth restoration in Austin.",
        embedder=embedder,
    )
    assert matches_for_b == []

    assert_not_duplicate_before_drafting(
        db_session,
        clinic_b.id,
        title="Dental Implants in Austin",
        primary_keyword="dental implants austin",
        summary="Complete guide to dental implants and tooth restoration in Austin.",
        embedder=embedder,
    )


def test_generate_keyword_plan_skips_semantic_near_duplicates(
    db_session: Session,
) -> None:
    clinic = _create_clinic(db_session, "planner")
    embedder = FakeEmbeddingProvider()

    _create_embedded_post(
        db_session,
        clinic_id=clinic.id,
        title="Dental Implants in Austin",
        primary_keyword="dental implants austin",
        summary=(
            "Comprehensive overview of dental implants procedure, recovery, and care in Austin."
        ),
        embedder=embedder,
    )

    candidates = [
        TopicCandidate(
            topic="Complete Guide to Dental Implants in Austin",
            primary_keyword="dental implants austin guide",
            secondary_keywords=["implants"],
            intent="informational",
            local_angle="Austin clinic care",
            reason=(
                "Comprehensive overview of dental implants procedure, recovery, and care in Austin."
            ),
        ),
        TopicCandidate(
            topic="Teeth Whitening Safety Tips for Sensitive Enamel",
            primary_keyword="teeth whitening safety tips",
            secondary_keywords=["enamel whitening"],
            intent="informational",
            local_angle="Austin cosmetic dentistry",
            reason="How to whiten teeth safely without triggering long-term sensitivity.",
        ),
    ]

    dataforseo = FakeDataForSEOClient(
        keyword_ideas=[
            KeywordIdea(keyword="dental implants austin", search_volume=1200),
            KeywordIdea(keyword="teeth whitening safety tips", search_volume=850),
        ]
    )
    provider = llm.FakeLLMProvider(payload=TopicPlanLLMOutput(topics=candidates).model_dump_json())

    result = generate_keyword_plan(
        db_session,
        clinic.id,
        month="2027-01",
        dataforseo_client=dataforseo,
        target_count=1,
        serp_top_n=1,
        llm_provider=provider,
        embedder=embedder,
    )

    assert len(result.items) == 1
    assert result.items[0].primary_keyword == "teeth whitening safety tips"
    assert result.skipped_duplicates == ["Complete Guide to Dental Implants in Austin"]

    embedded_vec = embed_post_text(
        title="Teeth Whitening Safety Tips for Sensitive Enamel",
        primary_keyword="teeth whitening safety tips",
        summary="How to whiten teeth safely without triggering long-term sensitivity.",
        embedder=embedder,
    )
    assert len(embedded_vec) == 1536
