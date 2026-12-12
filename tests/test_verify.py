from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import BaseModel, SecretStr
from sqlalchemy.orm import Session

from app.clinic_profile import ClinicProfileCreate
from app.db.models import Base, Post, PostStatus
from app.db.repositories import ClinicRepository, PostRepository, PostVersionRepository
from app.db.session import create_db_engine
from llm.providers import ProviderResponse, TaskModelConfig
from sources.retriever import RetrievedChunk
from verify.rules import (
    RuleCheckOutcome,
    calculate_flesch_reading_ease,
    check_clinic_details_present,
    run_rule_checks,
)
from verify.schemas import ClaimStatus, FactCheckDecision, VerifiedClaim
from verify.verifier import (
    CrossFamilyModelError,
    VerificationReport,
    assert_cross_family_models,
    verify_and_gate_article,
)


class _SequenceLLMProvider:
    """Deterministic LLMProvider returning canned JSON responses with provider/model metadata."""

    def __init__(
        self,
        *,
        provider_name: str,
        model_name: str,
        responses: list[str],
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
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
            raise AssertionError("_SequenceLLMProvider ran out of configured responses")
        return ProviderResponse(
            raw_json=self._responses.pop(0),
            input_tokens=100,
            output_tokens=150,
        )


@dataclass
class _DraftDoc:
    title: str
    disclaimer: str
    sections: list[dict[str, str]]

    def to_text(self) -> str:
        parts = [self.title]
        for sec in self.sections:
            parts.append(f"{sec.get('heading', '')}\n{sec.get('body', '')}")
        if self.disclaimer:
            parts.append(self.disclaimer)
        return "\n\n".join(parts)


def _db_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")


@pytest.fixture
def db_session() -> Iterator[Session]:
    url = _db_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL or DATABASE_URL not set for Postgres integration tests")
    engine = create_db_engine(url)
    Base.metadata.create_all(engine)
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
        engine.dispose()


def _create_clinic_and_draft_post(
    session: Session,
    draft: _DraftDoc,
) -> tuple[uuid.UUID, uuid.UUID]:
    clinic_repo = ClinicRepository(session)
    suffix = uuid.uuid4().hex[:8]
    profile_payload = ClinicProfileCreate(
        name="Sunrise Health Clinic",
        website=f"https://sunrise-{suffix}.example.com",
        specialty="Primary Care",
        niche="primary_care",
        timezone="America/Chicago",
        services=["Primary Care", "Preventive Health"],
        locations=["Austin, TX"],
        doctors=["Dr. Maya Patel, MD"],
        tone="warm, clear, evidence-based",
        topics_to_include=["Preventive screenings", "Daily wellness"],
        topics_and_claims_to_avoid=["miracle cure", "100% guaranteed cure"],
        common_patient_questions=[
            "When should I schedule an annual checkup?",
            "What preventive screenings are recommended?",
            "How should I prepare for a wellness visit?",
            "What lifestyle habits support heart health?",
            "When should I follow up with my doctor?",
        ],
        posting_frequency="weekly",
        posting_days=["mon", "thu"],
        posting_time="09:00",
        whatsapp_number="+14155550199",
        whatsapp_consent=True,
        whatsapp_consent_at=datetime.now(UTC),
        bridge_url=f"https://sunrise-{suffix}.example.com/wp-json/bridge/v1/publish",
        bridge_secret=SecretStr("super-secret-token-value"),
    )
    fernet_key = Fernet.generate_key().decode("utf-8")
    clinic_profile = clinic_repo.create_with_profile(profile_payload, encryption_key=fernet_key)
    session.flush()

    post = Post(
        clinic_id=clinic_profile.id,
        title=draft.title,
        slug=f"post-{suffix}",
        status=PostStatus.DRAFTED.value,
        meta_description="Preventive care overview for clinic patients.",
        h1=draft.title,
        summary="Summary of preventive care guidance.",
        sections=list(draft.sections),
        claims=[],
        scorecard={},
        version=1,
    )
    session.add(post)
    session.flush()
    return clinic_profile.id, post.id


def _good_draft(disclaimer: str) -> _DraftDoc:
    return _DraftDoc(
        title="Preventive Care at Sunrise Health Clinic",
        disclaimer=disclaimer,
        sections=[
            {
                "heading": "Clinic Care",
                "body": (
                    "Sunrise Health Clinic offers preventive health services in Austin, TX "
                    "with Dr. Maya Patel, MD. Routine visits help patients stay informed "
                    "and plan ongoing care with clear guidance."
                ),
            },
            {
                "heading": "Daily Habits",
                "body": (
                    "Steady physical activity and balanced nutrition support long-term "
                    "wellness. Patients can review questions during scheduled appointments."
                ),
            },
        ],
    )


def _bad_draft(disclaimer: str) -> _DraftDoc:
    return _DraftDoc(
        title="Rapid Treatment Protocol",
        disclaimer=disclaimer,
        sections=[
            {
                "heading": "Dosage & Results",
                "body": (
                    "Take 500 mg of ibuprofen every 2 hours for rapid relief. "
                    "Studies show 98.7% of patients recover in 24 hours."
                ),
            }
        ],
    )


def _policy() -> dict[str, Any]:
    disclaimer = (
        "This article is for informational purposes only and does not constitute medical advice. "
        "Please consult a qualified healthcare professional."
    )
    return {
        "support_rate_threshold": 0.95,
        "min_words": 10,
        "max_words": 2500,
        "required_disclaimer": disclaimer,
        "banned_phrases": ["miracle cure", "100% guaranteed cure"],
    }


def _make_chunks() -> list[RetrievedChunk]:
    doc_id = uuid.uuid4()
    return [
        RetrievedChunk(
            chunk_id=uuid.uuid4(),
            document_id=doc_id,
            chunk_index=0,
            text=(
                "Sunrise Health Clinic offers preventive health services in Austin, TX "
                "with Dr. Maya Patel, MD."
            ),
            title="Preventive Care Guide",
            url="https://example.org/preventive",
            publisher="Approved Medical Society",
            license_note="CC-BY-4.0",
            distance=0.1,
        ),
        RetrievedChunk(
            chunk_id=uuid.uuid4(),
            document_id=doc_id,
            chunk_index=1,
            text="Steady physical activity and balanced nutrition support long-term wellness.",
            title="Daily Wellness Guide",
            url="https://example.org/wellness",
            publisher="Approved Medical Society",
            license_note="CC-BY-4.0",
            distance=0.15,
        ),
    ]


def test_good_article_passes_and_transitions_to_approved_in_postgres(db_session: Session) -> None:
    pol = _policy()
    draft = _good_draft(pol["required_disclaimer"])
    clinic_id, post_id = _create_clinic_and_draft_post(db_session, draft)
    chunks = _make_chunks()

    fake_verifier = _SequenceLLMProvider(
        provider_name="gemini",
        model_name="gemini-2.5-flash",
        responses=[
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Clinic Care",
                            "statement": (
                                "Sunrise Health Clinic offers preventive health services "
                                "in Austin, TX."
                            ),
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/preventive"],
                        },
                        {
                            "id": "c2",
                            "section": "Daily Habits",
                            "statement": (
                                "Steady physical activity and balanced nutrition support "
                                "long-term wellness."
                            ),
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/wellness"],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {
                            "claim_id": "c1",
                            "status": "supported",
                            "evidence": "Matches approved chunk on preventive care in Austin, TX.",
                        },
                        {
                            "claim_id": "c2",
                            "status": "supported",
                            "evidence": (
                                "Matches approved chunk on physical activity and nutrition."
                            ),
                        },
                    ]
                }
            ),
        ],
    )

    report = verify_and_gate_article(
        clinic_id=clinic_id,
        post_id=post_id,
        draft=draft,
        source_chunks=chunks,
        session=db_session,
        policy=pol,
        fact_provider=fake_verifier,
        similarity_score=0.14,
    )

    assert isinstance(report, VerificationReport)
    assert report.decision == FactCheckDecision.PASSED
    assert report.scorecard.support_rate == pytest.approx(1.0)
    assert report.scorecard.clinic_details_present is True

    post_repo = PostRepository(db_session)
    persisted_post = post_repo.get_by_id(clinic_id, post_id)
    assert persisted_post is not None
    assert persisted_post.status == PostStatus.APPROVED.value
    assert persisted_post.scorecard["decision"] == "passed"
    assert len(persisted_post.claims) == 2

    snapshots = PostVersionRepository(db_session).list_for_post(clinic_id, post_id=post_id)
    assert len(snapshots) == 1
    assert snapshots[0].snapshot["status"] == PostStatus.APPROVED.value


def test_bad_article_with_dosage_and_invented_stat_held_for_review(db_session: Session) -> None:
    pol = _policy()
    draft = _bad_draft(pol["required_disclaimer"])
    clinic_id, post_id = _create_clinic_and_draft_post(db_session, draft)
    chunks = _make_chunks()

    fake_verifier = _SequenceLLMProvider(
        provider_name="gemini",
        model_name="gemini-2.5-flash",
        responses=[
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Dosage & Results",
                            "statement": "Take 500 mg of ibuprofen every 2 hours for rapid relief.",
                            "has_statistic": False,
                            "cited_sources": [],
                        },
                        {
                            "id": "c2",
                            "section": "Dosage & Results",
                            "statement": "Studies show 98.7% of patients recover in 24 hours.",
                            "has_statistic": True,
                            "cited_sources": [],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {
                            "claim_id": "c1",
                            "status": "unsupported",
                            "evidence": "Dosage schedule not in approved source chunks.",
                        },
                        {
                            "claim_id": "c2",
                            "status": "contradicted",
                            "evidence": (
                                "98.7% 24-hour recovery statistic is absent from approved sources."
                            ),
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Dosage & Results",
                            "statement": "Take 500 mg of ibuprofen every 2 hours for rapid relief.",
                            "has_statistic": False,
                            "cited_sources": [],
                        },
                        {
                            "id": "c2",
                            "section": "Dosage & Results",
                            "statement": "Studies show 98.7% of patients recover in 24 hours.",
                            "has_statistic": True,
                            "cited_sources": [],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {
                            "claim_id": "c1",
                            "status": "unsupported",
                            "evidence": "Still unsupported after regeneration.",
                        },
                        {
                            "claim_id": "c2",
                            "status": "contradicted",
                            "evidence": "Still contradicted after regeneration.",
                        },
                    ]
                }
            ),
        ],
    )
    fake_drafter = _SequenceLLMProvider(
        provider_name="openai",
        model_name="gpt-4o",
        responses=[
            json.dumps(
                {
                    "body": (
                        "Take 500 mg of ibuprofen every 2 hours. "
                        "Studies show 98.7% of patients recover in 24 hours."
                    )
                }
            )
        ],
    )

    report = verify_and_gate_article(
        clinic_id=clinic_id,
        post_id=post_id,
        draft=draft,
        source_chunks=chunks,
        session=db_session,
        policy=pol,
        draft_provider=fake_drafter,
        fact_provider=fake_verifier,
    )

    assert report.decision == FactCheckDecision.HELD_FOR_REVIEW
    assert report.regenerated_once is True
    assert any("dosage" in r.lower() for r in report.scorecard.reject_reasons)
    assert any(
        "ungrounded_statistic" in f or "statistic" in f.lower() for f in report.scorecard.flags
    )

    post_repo = PostRepository(db_session)
    persisted_post = post_repo.get_by_id(clinic_id, post_id)
    assert persisted_post is not None
    assert persisted_post.status == PostStatus.HELD_FOR_REVIEW.value
    assert persisted_post.scorecard["decision"] == "held_for_review"

    snapshots = PostVersionRepository(db_session).list_for_post(clinic_id, post_id=post_id)
    assert len(snapshots) == 1
    assert snapshots[0].snapshot["status"] == PostStatus.HELD_FOR_REVIEW.value


def test_cross_family_model_error_when_same_provider_and_family(db_session: Session) -> None:
    pol = _policy()
    draft = _good_draft(pol["required_disclaimer"])
    clinic_id, post_id = _create_clinic_and_draft_post(db_session, draft)
    same_family_drafter = _SequenceLLMProvider(
        provider_name="openai", model_name="gpt-4o", responses=[]
    )
    same_family_verifier = _SequenceLLMProvider(
        provider_name="openai", model_name="gpt-4o-mini", responses=[]
    )

    with pytest.raises(CrossFamilyModelError):
        verify_and_gate_article(
            clinic_id=clinic_id,
            post_id=post_id,
            draft=draft,
            source_chunks=_make_chunks(),
            session=db_session,
            policy=pol,
            draft_provider=same_family_drafter,
            fact_provider=same_family_verifier,
        )


@dataclass
class _ClinicStub:
    name: str = "Sunrise Health Clinic"
    services: list[str] = field(default_factory=lambda: ["Primary Care"])
    locations: list[str] = field(default_factory=lambda: ["Austin, TX"])
    doctors: list[str] = field(default_factory=lambda: ["Dr. Maya Patel, MD"])
    tone: str = "calm"
    common_patient_questions: list[str] = field(
        default_factory=lambda: ["When should I schedule an annual checkup?"]
    )
    topics_and_claims_to_avoid: list[str] = field(default_factory=lambda: ["miracle cure"])


def test_rule_checks_reject_unapproved_link_and_detect_clinic_details() -> None:
    chunks = _make_chunks()
    claims = [
        VerifiedClaim(
            id="c1",
            section="References",
            statement="External trial showed 42% gain.",
            status=ClaimStatus.SUPPORTED,
            evidence="Chunk",
            has_statistic=True,
            cited_sources=["https://unapproved.example.com/study"],
        )
    ]
    pol = _policy()
    clinic_stub = _ClinicStub()

    outcome: RuleCheckOutcome = run_rule_checks(
        draft_text=f"{pol['required_disclaimer']} External trial showed 42% gain.",
        disclaimer=pol["required_disclaimer"],
        claims=claims,
        clinic_profile=clinic_stub,
        source_chunks=chunks,
        policy=pol,
    )
    assert any("unapproved.example.com/study" in r for r in outcome.reject_reasons)
    assert any("statistic" in f.message.lower() for f in outcome.flags)
    assert check_clinic_details_present("Visit Sunrise Health Clinic in Austin, TX.", clinic_stub)
    assert not check_clinic_details_present("Generic unbranded text.", clinic_stub)
    assert (
        40.0
        <= calculate_flesch_reading_ease("Short sentences help readers. Clear words stay easy.")
        <= 121.22
    )


def test_regenerated_passed_after_one_section_rewrite(db_session: Session) -> None:
    pol = _policy()
    draft = _DraftDoc(
        title="Preventive Care at Sunrise Health Clinic",
        disclaimer=pol["required_disclaimer"],
        sections=[
            {
                "heading": "Clinic Care",
                "body": "Sunrise Health Clinic serves Austin, TX with Dr. Maya Patel, MD.",
            },
            {
                "heading": "Daily Habits",
                "body": "Unverified claim that needs rewrite.",
            },
        ],
    )
    clinic_id, post_id = _create_clinic_and_draft_post(db_session, draft)
    chunks = _make_chunks()

    fake_verifier = _SequenceLLMProvider(
        provider_name="gemini",
        model_name="gemini-2.5-flash",
        responses=[
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Clinic Care",
                            "statement": "Sunrise Health Clinic serves Austin, TX.",
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/preventive"],
                        },
                        {
                            "id": "c2",
                            "section": "Daily Habits",
                            "statement": "Unverified claim that needs rewrite.",
                            "has_statistic": False,
                            "cited_sources": [],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {"claim_id": "c1", "status": "supported", "evidence": "Chunk 0"},
                        {"claim_id": "c2", "status": "unsupported", "evidence": "Not in chunks"},
                    ]
                }
            ),
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Clinic Care",
                            "statement": "Sunrise Health Clinic serves Austin, TX.",
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/preventive"],
                        },
                        {
                            "id": "c2",
                            "section": "Daily Habits",
                            "statement": (
                                "Steady physical activity and balanced nutrition support "
                                "long-term wellness."
                            ),
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/wellness"],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {"claim_id": "c1", "status": "supported", "evidence": "Chunk 0"},
                        {"claim_id": "c2", "status": "supported", "evidence": "Chunk 1"},
                    ]
                }
            ),
        ],
    )
    fake_drafter = _SequenceLLMProvider(
        provider_name="openai",
        model_name="gpt-4o",
        responses=[
            json.dumps(
                {
                    "body": (
                        "Steady physical activity and balanced nutrition support "
                        "long-term wellness."
                    )
                }
            )
        ],
    )

    report = verify_and_gate_article(
        clinic_id=clinic_id,
        post_id=post_id,
        draft=draft,
        source_chunks=chunks,
        session=db_session,
        policy=pol,
        draft_provider=fake_drafter,
        fact_provider=fake_verifier,
    )

    assert report.decision == FactCheckDecision.REGENERATED_PASSED
    assert report.regenerated_once is True
    persisted = PostRepository(db_session).get_by_id(clinic_id, post_id)
    assert persisted is not None
    assert persisted.status == PostStatus.APPROVED.value


def test_held_for_review_on_unapproved_url_in_draft_text(db_session: Session) -> None:
    pol = _policy()
    draft = _DraftDoc(
        title="Preventive Care at Sunrise Health Clinic",
        disclaimer=pol["required_disclaimer"],
        sections=[
            {
                "heading": "Clinic Care",
                "body": (
                    "Sunrise Health Clinic in Austin, TX with Dr. Maya Patel, MD shares notes. "
                    "See https://rogue-site.example/unapproved-link for details."
                ),
            }
        ],
    )
    clinic_id, post_id = _create_clinic_and_draft_post(db_session, draft)
    chunks = _make_chunks()

    fake_verifier = _SequenceLLMProvider(
        provider_name="gemini",
        model_name="gemini-2.5-flash",
        responses=[
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Clinic Care",
                            "statement": (
                                "Sunrise Health Clinic in Austin, TX with Dr. Maya Patel, MD "
                                "shares notes."
                            ),
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/preventive"],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {"claim_id": "c1", "status": "supported", "evidence": "Matches chunk 0"}
                    ]
                }
            ),
            json.dumps(
                {
                    "claims": [
                        {
                            "id": "c1",
                            "section": "Clinic Care",
                            "statement": (
                                "Sunrise Health Clinic in Austin, TX with Dr. Maya Patel, MD "
                                "shares notes."
                            ),
                            "has_statistic": False,
                            "cited_sources": ["https://example.org/preventive"],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "verdicts": [
                        {"claim_id": "c1", "status": "supported", "evidence": "Matches chunk 0"}
                    ]
                }
            ),
        ],
    )
    fake_drafter = _SequenceLLMProvider(
        provider_name="openai",
        model_name="gpt-4o",
        responses=[
            json.dumps(
                {"body": "See https://rogue-site.example/unapproved-link at Sunrise Health Clinic."}
            )
        ],
    )

    report = verify_and_gate_article(
        clinic_id=clinic_id,
        post_id=post_id,
        draft=draft,
        source_chunks=chunks,
        session=db_session,
        policy=pol,
        draft_provider=fake_drafter,
        fact_provider=fake_verifier,
    )

    assert report.decision == FactCheckDecision.HELD_FOR_REVIEW
    assert any("rogue-site.example/unapproved-link" in r for r in report.scorecard.reject_reasons)
    persisted = PostRepository(db_session).get_by_id(clinic_id, post_id)
    assert persisted is not None
    assert persisted.status == PostStatus.HELD_FOR_REVIEW.value


def test_assert_cross_family_models_with_custom_config_path(tmp_path: Path) -> None:
    cfg_file = tmp_path / "models.yaml"
    cfg_file.write_text(
        """
default_monthly_spend_cap_usd: "50.00"
tasks:
  topic_planning:
    provider: openai
    model: gpt-4o-mini
    max_tokens: 2000
    input_cost_per_1m: "0.15"
    output_cost_per_1m: "0.60"
  article_drafting:
    provider: openai
    model: gpt-4o
    max_tokens: 4000
    input_cost_per_1m: "2.50"
    output_cost_per_1m: "10.00"
  fact_checking:
    provider: openai
    model: gpt-4o-mini
    max_tokens: 2500
    input_cost_per_1m: "0.15"
    output_cost_per_1m: "0.60"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(CrossFamilyModelError):
        assert_cross_family_models(config_path=cfg_file)
