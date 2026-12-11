from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clinic_profile import ClinicProfile, ClinicProfileCreate
from app.db.models import (
    PlanItem,
    PostStatus,
    PostVersion,
    SourceChunk,
    SourceDocument,
)
from app.db.repositories import (
    ClinicRepository,
    ContentPlanRepository,
    PlanItemRepository,
    PostRepository,
)
from drafting import (
    ArticleBrief,
    ArticleDraft,
    ArticleOutline,
    CallToAction,
    ClinicalClaim,
    DraftSection,
    FAQItem,
    InsufficientSourcesError,
    InternalLinkSuggestion,
    InvalidClaimSourceError,
    MissingClinicProfileError,
    MissingPlanItemError,
    OutlineSection,
    generate_article_draft,
)
from llm.providers import ProviderResponse, TaskModelConfig
from planning.duplicates import DuplicateTopicError, build_duplicate_embedding_text
from sources.embeddings import FakeEmbeddingProvider


class SequenceLLMProvider:
    """Deterministic multi-step LLMProvider returning canned structured outputs in order."""

    def __init__(self, responses: list[BaseModel]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse:
        self.calls.append(
            {
                "model": config.model,
                "messages": [dict(m) for m in messages],
                "schema": schema,
            }
        )
        if not self._responses:
            raise AssertionError("SequenceLLMProvider ran out of configured responses")
        item = self._responses.pop(0)
        return ProviderResponse(
            raw_json=item.model_dump_json(),
            input_tokens=120,
            output_tokens=240,
        )


def _sample_profile_create(name: str = "Apex Physio & Spine Clinic") -> ClinicProfileCreate:
    suffix = uuid4().hex[:8]
    return ClinicProfileCreate(
        name=name,
        website=f"https://apexphysio-{suffix}.example.com",
        specialty="Orthopedic & Sports Physiotherapy",
        niche="physiotherapy",
        services=[
            "Lower back pain rehabilitation",
            "Post-operative knee rehab",
            "Dry needling and manual therapy",
        ],
        locations=["Koramangala Center, Bengaluru, Karnataka"],
        doctors=["Dr. Meera Nair, MPT (Spine & Sports Rehabilitation)"],
        tone="Empathetic, clear, evidence-informed, and locally grounded",
        topics_to_include=["Active recovery", "Ergonomic posture habits"],
        topics_and_claims_to_avoid=[
            "Guaranteed permanent cure",
            "Specific painkiller dosages",
        ],
        common_patient_questions=[
            "How many physiotherapy sessions are typically needed for lower back pain?",
            "Should I rest completely or stay gently active during acute back stiffness?",
            "When should back pain be evaluated by a clinician?",
            "What happens during a first physiotherapy assessment?",
            "Can posture adjustments help desk workers prevent flare-ups?",
        ],
        posting_frequency="weekly",
        posting_days=["Monday", "Thursday"],
        posting_time="09:00",
    )


def _seed_clinic_and_plan_item(
    session: Session,
    *,
    topic: str = "Physiotherapy for Non-Specific Lower Back Pain",
    primary_keyword: str = "physiotherapy for lower back pain",
    month: str = "2026-12",
) -> tuple[ClinicProfile, PlanItem]:
    profile_create = _sample_profile_create()
    clinic_profile = ClinicRepository(session).create_with_profile(profile_create)
    plan = ContentPlanRepository(session).create(clinic_profile.id, month=month, status="draft")
    plan_item = PlanItemRepository(session).create(
        clinic_profile.id,
        content_plan_id=plan.id,
        topic=topic,
        primary_keyword=primary_keyword,
        secondary_keywords=["lower back exercises", "lumbar rehab Bengaluru"],
        reasoning="High local search volume from desk workers in Koramangala.",
    )
    return clinic_profile, plan_item


def _seed_approved_source_chunks(
    session: Session,
    embedder: FakeEmbeddingProvider,
    *,
    niche: str = "physiotherapy",
) -> list[SourceChunk]:
    doc = SourceDocument(
        clinic_id=None,
        niche=niche,
        title="Clinical Practice Guidelines for Low Back Pain",
        url=f"https://guidelines.example.org/lbp-{uuid4().hex[:8]}",
        publisher="Journal of Orthopaedic & Sports Physical Therapy",
        license_note="CC-BY 4.0",
        approved=True,
        added_by="test",
    )
    session.add(doc)
    session.flush()

    texts = [
        (
            "Structured exercise therapy and patient education improve function and reduce "
            "disability in adults with chronic non-specific low back pain."
        ),
        (
            "Remaining moderately active within tolerable symptom limits supports faster "
            "functional recovery than prolonged bed rest in acute low back pain."
        ),
    ]
    embeddings = embedder.embed_texts(texts)
    chunks: list[SourceChunk] = []
    for idx, (text, emb) in enumerate(zip(texts, embeddings, strict=True)):
        chunk = SourceChunk(
            document_id=doc.id,
            chunk_index=idx,
            text=text,
            embedding=emb,
        )
        session.add(chunk)
        chunks.append(chunk)
    session.flush()
    return chunks


def _build_valid_step_outputs(chunk_ids: list[UUID]) -> list[BaseModel]:
    c0 = chunk_ids[0]
    c1 = chunk_ids[1] if len(chunk_ids) > 1 else chunk_ids[0]

    brief = ArticleBrief(
        target_audience=(
            "Desk professionals and active adults in Bengaluru experiencing lower back stiffness"
        ),
        search_intent="Informational and local care evaluation",
        core_angle="How guided physiotherapy and gradual movement restore function safely",
        key_questions_to_answer=[
            "Should I rest completely or stay gently active during acute back stiffness?",
            "How many physiotherapy sessions are typically needed for lower back pain?",
        ],
        allowed_clinical_facts=[
            ClinicalClaim(
                statement=(
                    "Structured exercise therapy and patient education improve function "
                    "in chronic non-specific low back pain."
                ),
                source_chunk_id=c0,
                evidence_quote=(
                    "Structured exercise therapy and patient education improve function "
                    "and reduce disability"
                ),
            ),
            ClinicalClaim(
                statement=(
                    "Staying moderately active within tolerable limits supports faster "
                    "functional recovery than prolonged bed rest."
                ),
                source_chunk_id=c1,
                evidence_quote=(
                    "Remaining moderately active within tolerable symptom limits supports "
                    "faster functional recovery than prolonged bed rest"
                ),
            ),
        ],
        clinic_differentiators=[
            "One-on-one assessment at Koramangala Center in Bengaluru",
            "Integrated lower back pain rehabilitation and manual therapy",
        ],
        compliance_notes=["Avoid cure claims and medication dosages."],
    )

    outline = ArticleOutline(
        working_title="Physiotherapy for Lower Back Pain: What Actually Helps",
        h1="Physiotherapy for Non-Specific Lower Back Pain: An Evidence-Based Guide",
        sections=[
            OutlineSection(
                h2="Why Gentle Movement Beats Prolonged Bed Rest",
                goal="Explain activity modification using clinical guideline evidence.",
                planned_source_chunk_ids=[c1],
                key_points=["Avoid prolonged bed rest", "Stay within tolerable limits"],
            ),
            OutlineSection(
                h2="How Structured Exercise Rehabilitation Restores Function",
                goal="Detail structured exercise and education benefits.",
                planned_source_chunk_ids=[c0],
                key_points=["Targeted strength and mobility", "Patient self-management"],
            ),
        ],
        planned_faqs=[
            "Should I rest completely or stay gently active during acute back stiffness?"
        ],
        internal_link_angles=["Lower back pain rehabilitation service page"],
    )

    draft = ArticleDraft(
        title="Physiotherapy for Lower Back Pain: Evidence-Based Care",
        meta_description=(
            "Learn how structured physiotherapy and guided movement help manage lower back "
            "pain safely at Apex Physio & Spine Clinic in Bengaluru."
        ),
        slug="physiotherapy-for-lower-back-pain-guide",
        h1="Physiotherapy for Non-Specific Lower Back Pain: An Evidence-Based Guide",
        summary=(
            "Guided physiotherapy combines tolerable daily movement and structured "
            "exercise education to restore lower back function."
        ),
        sections=[
            DraftSection(
                h2="Why Gentle Movement Beats Prolonged Bed Rest",
                body_markdown=(
                    "When lower back stiffness flares up, staying moderately active within "
                    "tolerable symptom limits supports faster functional recovery than prolonged "
                    "bed rest. At our Koramangala Center in Bengaluru, Dr. Meera Nair, MPT helps "
                    "patients pace daily movement safely."
                ),
                claims=[
                    ClinicalClaim(
                        statement=(
                            "Staying moderately active within tolerable symptom limits supports "
                            "faster functional recovery than prolonged bed rest."
                        ),
                        source_chunk_id=c1,
                        evidence_quote=(
                            "Remaining moderately active within tolerable symptom limits "
                            "supports faster functional recovery than prolonged bed rest"
                        ),
                    )
                ],
            ),
            DraftSection(
                h2="How Structured Exercise Rehabilitation Restores Function",
                body_markdown=(
                    "For ongoing symptoms, structured exercise therapy paired with patient "
                    "education improves physical function and reduces disability. Our lower back "
                    "pain rehabilitation programs tailor progressive mobility and core stability "
                    "to your work routine."
                ),
                claims=[
                    ClinicalClaim(
                        statement=(
                            "Structured exercise therapy and patient education improve function "
                            "and reduce disability in chronic non-specific low back pain."
                        ),
                        source_chunk_id=c0,
                        evidence_quote=(
                            "Structured exercise therapy and patient education improve function "
                            "and reduce disability"
                        ),
                    )
                ],
            ),
        ],
        faqs=[
            FAQItem(
                question=(
                    "Should I rest completely or stay gently active during acute back stiffness?"
                ),
                answer=(
                    "Clinical guidelines indicate that remaining moderately active within "
                    "tolerable symptom limits supports faster functional recovery than prolonged "
                    "bed rest."
                ),
                source_chunk_id=c1,
            )
        ],
        internal_links=[
            InternalLinkSuggestion(
                anchor_text="lower back pain rehabilitation in Bengaluru",
                target_topic_or_path="/services/lower-back-pain-rehabilitation",
                rationale=(
                    "Connects informational readers to the clinic's core spine rehab service."
                ),
            )
        ],
        cta=CallToAction(
            text=(
                "Book an individualized spine assessment at Apex Physio & Spine Clinic "
                "in Koramangala."
            ),
            action_url="https://apexphysio.example.com/book-appointment",
        ),
    )
    return [brief, outline, draft]


def test_article_draft_schema_enforces_lengths_slug_and_summary() -> None:
    valid_chunk = uuid4()
    base_kwargs: dict[str, Any] = {
        "title": "Short SEO Title Under 60 Chars",
        "meta_description": (
            "Concise meta description well under 155 characters for local patients."
        ),
        "slug": "valid-seo-slug-123",
        "h1": "Main Article Heading",
        "summary": "Single line summary of the article.",
        "sections": [
            DraftSection(
                h2="Section Heading",
                body_markdown="Body text grounded in clinical sources.",
                claims=[
                    ClinicalClaim(
                        statement="Exercise improves function.",
                        source_chunk_id=valid_chunk,
                        evidence_quote="exercise therapy improves function",
                    )
                ],
            )
        ],
        "faqs": [],
        "internal_links": [],
        "cta": CallToAction(
            text="Schedule a consultation.",
            action_url="https://clinic.example.com/book",
        ),
    }

    draft = ArticleDraft(**base_kwargs)
    assert len(draft.title) <= 60
    assert len(draft.meta_description) <= 155

    with pytest.raises(ValidationError):
        ArticleDraft(**{**base_kwargs, "title": "x" * 61})

    with pytest.raises(ValidationError):
        ArticleDraft(**{**base_kwargs, "meta_description": "x" * 156})

    with pytest.raises(ValidationError):
        ArticleDraft(**{**base_kwargs, "slug": "Invalid Slug With Spaces!"})

    with pytest.raises(ValidationError):
        ArticleDraft(**{**base_kwargs, "summary": "Line one\nLine two"})


def test_generate_article_draft_runs_three_steps_and_persists_post(
    db_session: Session,
) -> None:
    embedder = FakeEmbeddingProvider()
    clinic, plan_item = _seed_clinic_and_plan_item(db_session)
    chunks = _seed_approved_source_chunks(db_session, embedder, niche="physiotherapy")
    chunk_ids = [c.id for c in chunks]
    provider = SequenceLLMProvider(_build_valid_step_outputs(chunk_ids))

    result = generate_article_draft(
        db_session,
        clinic.id,
        plan_item.id,
        embedder=embedder,
        llm_provider=provider,
    )

    assert result.status == PostStatus.DRAFTED
    assert len(result.draft.title) <= 60
    assert len(result.draft.meta_description) <= 155
    assert all(
        claim.source_chunk_id in set(chunk_ids)
        for section in result.draft.sections
        for claim in section.claims
    )

    assert len(provider.calls) == 3
    assert provider.calls[0]["schema"] is ArticleBrief
    assert provider.calls[1]["schema"] is ArticleOutline
    assert provider.calls[2]["schema"] is ArticleDraft

    system_prompt = provider.calls[2]["messages"][0]["content"]
    user_prompt = provider.calls[2]["messages"][1]["content"]
    assert "Clinical facts MUST come ONLY from the provided approved source chunks" in system_prompt
    assert "Never invent studies, citations, statistics" in system_prompt
    assert "Apex Physio & Spine Clinic" in user_prompt
    assert "Koramangala" in user_prompt
    assert str(chunk_ids[0]) in user_prompt

    saved_post = PostRepository(db_session).get_by_id(clinic.id, result.post_id)
    assert saved_post is not None
    assert saved_post.status == PostStatus.DRAFTED
    assert saved_post.plan_item_id == plan_item.id
    assert saved_post.title == result.draft.title
    assert saved_post.slug == result.draft.slug
    assert saved_post.meta_description == result.draft.meta_description
    assert saved_post.h1 == result.draft.h1
    assert saved_post.summary == result.draft.summary
    assert len(saved_post.sections) == 2
    assert len(saved_post.faqs) == 1
    assert len(saved_post.internal_links) == 1
    assert saved_post.cta["action_url"] == "https://apexphysio.example.com/book-appointment"
    assert len(saved_post.claims) == 2
    assert {UUID(c["source_chunk_id"]) for c in saved_post.claims} == set(chunk_ids)

    versions = list(
        db_session.scalars(
            select(PostVersion).where(
                PostVersion.clinic_id == clinic.id,
                PostVersion.post_id == saved_post.id,
            )
        )
    )
    assert len(versions) == 1
    assert versions[0].version == 1
    assert versions[0].snapshot["slug"] == result.draft.slug


def test_generate_article_draft_rejects_unapproved_claim_source_id(
    db_session: Session,
) -> None:
    embedder = FakeEmbeddingProvider()
    clinic, plan_item = _seed_clinic_and_plan_item(db_session)
    chunks = _seed_approved_source_chunks(db_session, embedder, niche="physiotherapy")
    outputs = _build_valid_step_outputs([c.id for c in chunks])

    bad_draft = outputs[2]
    assert isinstance(bad_draft, ArticleDraft)
    bad_draft.sections[0].claims[0].source_chunk_id = uuid4()

    provider = SequenceLLMProvider(outputs)

    with pytest.raises(InvalidClaimSourceError):
        generate_article_draft(
            db_session,
            clinic.id,
            plan_item.id,
            embedder=embedder,
            llm_provider=provider,
        )


def test_generate_article_draft_raises_when_no_sources_found(
    db_session: Session,
) -> None:
    embedder = FakeEmbeddingProvider()
    clinic, plan_item = _seed_clinic_and_plan_item(db_session)
    provider = SequenceLLMProvider([])

    with pytest.raises(InsufficientSourcesError):
        generate_article_draft(
            db_session,
            clinic.id,
            plan_item.id,
            embedder=embedder,
            llm_provider=provider,
        )
    assert provider.calls == []


def test_generate_article_draft_enforces_tenant_scoping_and_duplicates(
    db_session: Session,
) -> None:
    embedder = FakeEmbeddingProvider()
    clinic_a, plan_item_a = _seed_clinic_and_plan_item(db_session)
    clinic_b, _ = _seed_clinic_and_plan_item(
        db_session,
        topic="Different Topic",
        primary_keyword="different keyword",
        month="2026-12",
    )

    with pytest.raises(MissingPlanItemError):
        generate_article_draft(
            db_session,
            clinic_b.id,
            plan_item_a.id,
            embedder=embedder,
            llm_provider=SequenceLLMProvider([]),
        )

    with pytest.raises(MissingClinicProfileError):
        generate_article_draft(
            db_session,
            uuid4(),
            plan_item_a.id,
            embedder=embedder,
            llm_provider=SequenceLLMProvider([]),
        )

    chunks = _seed_approved_source_chunks(db_session, embedder, niche="physiotherapy")
    provider = SequenceLLMProvider(_build_valid_step_outputs([c.id for c in chunks]))
    first = generate_article_draft(
        db_session,
        clinic_a.id,
        plan_item_a.id,
        embedder=embedder,
        llm_provider=provider,
    )
    post = PostRepository(db_session).get_by_id(clinic_a.id, first.post_id)
    assert post is not None
    dup_text = build_duplicate_embedding_text(
        title=plan_item_a.topic,
        primary_keyword=plan_item_a.primary_keyword,
        summary=plan_item_a.reasoning,
    )
    PostRepository(db_session).set_embedding(
        clinic_a.id,
        post.id,
        embedder.embed_texts([dup_text])[0],
    )

    dup_plan = ContentPlanRepository(db_session).create(
        clinic_a.id, month="2027-01", status="draft"
    )
    duplicate_plan_item = PlanItemRepository(session=db_session).create(
        clinic_a.id,
        content_plan_id=dup_plan.id,
        topic=plan_item_a.topic,
        primary_keyword=plan_item_a.primary_keyword,
        reasoning=plan_item_a.reasoning,
    )
    with pytest.raises(DuplicateTopicError):
        generate_article_draft(
            db_session,
            clinic_a.id,
            duplicate_plan_item.id,
            embedder=embedder,
            llm_provider=SequenceLLMProvider([]),
        )


@pytest.mark.e2e
@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_TESTS") != "1" or not os.environ.get("OPENAI_API_KEY"),
    reason="Set RUN_LIVE_TESTS=1 and OPENAI_API_KEY to run live drafting test",
)
def test_generate_article_draft_live_reads_well(db_session: Session) -> None:
    embedder = FakeEmbeddingProvider()
    clinic, plan_item = _seed_clinic_and_plan_item(db_session)
    chunks = _seed_approved_source_chunks(db_session, embedder, niche="physiotherapy")
    allowed_ids = {c.id for c in chunks}

    result = generate_article_draft(
        db_session,
        clinic.id,
        plan_item.id,
        embedder=embedder,
    )

    assert result.status == PostStatus.DRAFTED
    assert 10 <= len(result.draft.title) <= 60
    assert 40 <= len(result.draft.meta_description) <= 155
    assert len(result.draft.sections) >= 2
    assert any(len(sec.claims) > 0 for sec in result.draft.sections)
    for sec in result.draft.sections:
        for claim in sec.claims:
            assert claim.source_chunk_id in allowed_ids
