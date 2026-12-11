from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.orm import Session

import llm
from app.clinic_profile import ClinicProfileCreate
from app.db.models import Post
from app.db.repositories import (
    ClinicRepository,
    ContentPlanRepository,
    PlanItemRepository,
)
from planning.dataforseo import FakeDataForSEOClient, KeywordIdea, SerpResult
from planning.keyword_plan import (
    TopicCandidate,
    TopicPlanLLMOutput,
    generate_keyword_plan,
)


def _create_sample_clinic(
    db_session: Session,
    *,
    name: str = "Sunrise Dental & Implant Clinic",
) -> Any:
    profile = ClinicProfileCreate(
        name=name,
        website="https://sunrise-dental.example.com",
        specialty="General, Restorative, and Cosmetic Dentistry",
        services=[
            "dental implants",
            "root canal therapy",
            "invisalign clear aligners",
            "pediatric dental checkups",
        ],
        locations=["Austin, TX", "Round Rock, TX"],
        topics_to_include=["implant healing timeline", "nervous patient sedation"],
        topics_and_claims_to_avoid=["guaranteed pain-free surgery"],
        common_patient_questions=[
            "How long do dental implants last?",
            "Does a root canal hurt more than a filling?",
            "How much does Invisalign cost compared to braces?",
            "At what age should a child have their first dental visit?",
            "What sedation options are available for anxious patients?",
        ],
        posting_frequency="weekly",
        posting_days=["Monday", "Thursday"],
        posting_time="09:00",
    )
    return ClinicRepository(db_session).create_with_profile(profile)


def _sample_keyword_ideas() -> list[KeywordIdea]:
    return [
        KeywordIdea(
            keyword="dental implants austin",
            search_volume=1600,
            cpc=9.2,
            competition=0.78,
            keyword_difficulty=44,
            main_intent="commercial",
        ),
        KeywordIdea(
            keyword="root canal cost austin",
            search_volume=1200,
            cpc=6.4,
            competition=0.61,
            keyword_difficulty=36,
            main_intent="commercial",
        ),
        KeywordIdea(
            keyword="invisalign vs braces for adults",
            search_volume=950,
            cpc=5.1,
            competition=0.55,
            keyword_difficulty=39,
            main_intent="informational",
        ),
        KeywordIdea(
            keyword="signs you need a root canal",
            search_volume=880,
            cpc=3.8,
            competition=0.42,
            keyword_difficulty=31,
            main_intent="informational",
        ),
        KeywordIdea(
            keyword="dental implant recovery timeline",
            search_volume=720,
            cpc=4.1,
            competition=0.38,
            keyword_difficulty=29,
            main_intent="informational",
        ),
        KeywordIdea(
            keyword="pediatric dentist round rock tx",
            search_volume=640,
            cpc=7.0,
            competition=0.67,
            keyword_difficulty=33,
            main_intent="local",
        ),
        KeywordIdea(
            keyword="cracked tooth emergency care",
            search_volume=590,
            cpc=6.8,
            competition=0.59,
            keyword_difficulty=35,
            main_intent="informational",
        ),
        KeywordIdea(
            keyword="all on 4 dental implants guide",
            search_volume=510,
            cpc=10.5,
            competition=0.81,
            keyword_difficulty=47,
            main_intent="commercial",
        ),
        KeywordIdea(
            keyword="tooth sensitivity after filling",
            search_volume=430,
            cpc=2.4,
            competition=0.29,
            keyword_difficulty=24,
            main_intent="informational",
        ),
        KeywordIdea(
            keyword="sedation dentistry options austin",
            search_volume=390,
            cpc=6.1,
            competition=0.52,
            keyword_difficulty=30,
            main_intent="commercial",
        ),
        KeywordIdea(
            keyword="child first dental visit age",
            search_volume=310,
            cpc=2.1,
            competition=0.25,
            keyword_difficulty=22,
            main_intent="informational",
        ),
    ]


def _build_candidates(count: int, *, prefix: str = "") -> list[TopicCandidate]:
    base = [
        (
            "Complete Guide to Dental Implants in Austin: Cost, Stages, and Candidacy",
            "dental implants austin",
            ["single tooth implant austin", "implant dentist near me"],
            "commercial",
            "Highlight same-day 3D CBCT scans at our Austin and Round Rock offices.",
            "Highest commercial volume (1,600/mo) with local clinic comparison intent.",
        ),
        (
            "Root Canal Cost in Austin: Insurance, Crowns, and What to Expect",
            "root canal cost austin",
            ["endodontist austin tx", "root canal payment options"],
            "commercial",
            "Break down typical Central Texas PPO dental coverage and out-of-pocket ranges.",
            "Strong transactional search demand (1,200/mo) with pricing-focused SERPs.",
        ),
        (
            "Invisalign vs. Braces for Busy Adults: Timeline and Comfort Compared",
            "invisalign vs braces for adults",
            ["clear aligners austin", "adult orthodontics"],
            "informational",
            "Note flexible lunch-hour check-ins for Austin commuters.",
            "950 monthly searches from adults comparing discreet alignment options.",
        ),
        (
            "7 Early Warning Signs You Might Need a Root Canal",
            "signs you need a root canal",
            ["throbbing tooth pain causes", "infected tooth symptoms"],
            "informational",
            "Include guidance on when to book an urgent evaluation in Round Rock.",
            "High informational demand (880/mo) directly matching common patient questions.",
        ),
        (
            "Dental Implant Recovery Timeline: Week-by-Week Healing Guide",
            "dental implant recovery timeline",
            ["osseointegration healing time", "what to eat after dental implant"],
            "informational",
            "Reference follow-up check schedules at both Texas clinic locations.",
            "720 monthly searches and explicitly requested in clinic profile topics.",
        ),
        (
            "How to Choose a Pediatric Dentist in Round Rock for Stress-Free Visits",
            "pediatric dentist round rock tx",
            ["kids dental checkup round rock", "child friendly dentist"],
            "local",
            "Tailored specifically to Round Rock families seeking preventive pediatric care.",
            "High-intent local keyword (640/mo) targeting the clinic's second location.",
        ),
        (
            "Cracked Tooth Symptoms and Same-Day Emergency Care Options",
            "cracked tooth emergency care",
            ["fractured molar treatment", "emergency dental crown"],
            "informational",
            "Explain same-day emergency triage slots available in Austin.",
            "590 monthly searches with urgent patient symptom queries.",
        ),
        (
            "All-on-4 Dental Implants: Full-Arch Restoration Explained",
            "all on 4 dental implants guide",
            ["full arch dental implants austin", "implant supported dentures"],
            "commercial",
            "Contrast full-arch implant restorations with traditional dentures for local seniors.",
            "High-value restorative service keyword (510/mo, $10.50 CPC).",
        ),
        (
            "Tooth Sensitivity After a Filling: Normal Healing vs. When to Call",
            "tooth sensitivity after filling",
            ["bite feels high after filling", "cold sensitivity dental work"],
            "informational",
            "Offer quick bite-adjustment visits at our Austin clinic.",
            "430 monthly searches addressing post-procedure patient reassurance.",
        ),
        (
            "Sedation Dentistry Options in Austin for Anxious Patients",
            "sedation dentistry options austin",
            ["nitrous oxide dentist austin", "gentle dental care"],
            "commercial",
            "Highlight calm, comfort-first protocols for nervous patients in Austin.",
            "Matches clinic profile priority topic with 390 monthly local searches.",
        ),
    ]
    selected = base[:count]
    return [
        TopicCandidate(
            topic=f"{prefix}{item[0]}",
            primary_keyword=f"{prefix.lower()}{item[1]}",
            secondary_keywords=list(item[2]),
            intent=item[3],
            local_angle=item[4],
            reason=item[5],
        )
        for item in selected
    ]


def test_generate_keyword_plan_produces_eight_distinct_items_offline(
    db_session: Session,
) -> None:
    clinic = _create_sample_clinic(db_session)
    ideas = _sample_keyword_ideas()
    serp_fixture = {
        "dental implants austin": [
            SerpResult(
                rank_absolute=1,
                domain="austindental.example.com",
                title="Dental Implants Austin TX",
                url="https://austindental.example.com/implants",
                description="Implant dentistry in Austin.",
            )
        ]
    }
    dataforseo = FakeDataForSEOClient(
        keyword_ideas=ideas,
        serp_results=serp_fixture,
    )

    llm_output = TopicPlanLLMOutput(topics=_build_candidates(8))
    provider = llm.FakeLLMProvider(payload=llm_output.model_dump_json())

    result = generate_keyword_plan(
        db_session,
        clinic.id,
        month="2027-01",
        dataforseo_client=dataforseo,
        serp_top_n=5,
        llm_provider=provider,
    )

    assert result.clinic_id == clinic.id
    assert result.month == "2027-01"
    assert result.status == "draft"
    assert len(result.items) == 8
    assert result.skipped_duplicates == []

    topics = {item.topic for item in result.items}
    primary_keywords = {item.primary_keyword for item in result.items}
    assert len(topics) == 8
    assert len(primary_keywords) == 8
    for item in result.items:
        assert item.intent
        assert item.local_angle
        assert item.reason
        assert item.local_angle in item.reasoning
        assert item.reason in item.reasoning
        assert len(item.secondary_keywords) >= 1

    assert len(dataforseo.keyword_idea_calls) == 1
    sent_seeds = dataforseo.keyword_idea_calls[0]["keywords"]
    assert "dental implants" in sent_seeds
    assert "dental implants Austin, TX" in sent_seeds
    assert dataforseo.keyword_idea_calls[0]["location_name"] == "Austin, TX"

    assert len(dataforseo.serp_calls) == 5
    serp_queried_keywords = [call["keyword"] for call in dataforseo.serp_calls]
    assert serp_queried_keywords == [
        "dental implants austin",
        "root canal cost austin",
        "invisalign vs braces for adults",
        "signs you need a root canal",
        "dental implant recovery timeline",
    ]

    persisted_plan = ContentPlanRepository(db_session).get_by_id(clinic.id, result.content_plan_id)
    assert persisted_plan is not None
    assert persisted_plan.month == "2027-01"
    assert persisted_plan.status == "draft"

    persisted_items = PlanItemRepository(db_session).list_for_plan(
        clinic.id, result.content_plan_id
    )
    assert len(persisted_items) == 8
    assert all(row.clinic_id == clinic.id for row in persisted_items)
    assert all(row.status == "planned" for row in persisted_items)


def test_generate_keyword_plan_skips_topics_duplicating_existing_posts(
    db_session: Session,
) -> None:
    clinic = _create_sample_clinic(db_session)
    candidates = _build_candidates(10)

    prior_plan = ContentPlanRepository(db_session).create(
        clinic.id, month="2026-12", status="published"
    )
    prior_item = PlanItemRepository(db_session).create(
        clinic.id,
        content_plan_id=prior_plan.id,
        topic="Old Dental Implant Overview",
        primary_keyword=candidates[0].primary_keyword,
        secondary_keywords=["implants"],
        intent="commercial",
        reasoning="Local angle: Austin | Reason: Prior post",
        status="published",
    )
    db_session.add(
        Post(
            clinic_id=clinic.id,
            plan_item_id=prior_item.id,
            title="Old Dental Implant Overview",
            slug="old-dental-implant-overview",
        )
    )
    db_session.add(
        Post(
            clinic_id=clinic.id,
            plan_item_id=None,
            title=candidates[1].topic,
            slug="root-canal-cost-in-austin",
        )
    )
    db_session.flush()

    dataforseo = FakeDataForSEOClient(keyword_ideas=_sample_keyword_ideas())
    provider = llm.FakeLLMProvider(payload=TopicPlanLLMOutput(topics=candidates).model_dump_json())

    result = generate_keyword_plan(
        db_session,
        clinic.id,
        month="2027-01",
        dataforseo_client=dataforseo,
        serp_top_n=2,
        llm_provider=provider,
    )

    assert len(result.items) == 8
    assert result.skipped_duplicates == [candidates[0].topic, candidates[1].topic]
    returned_topics = [item.topic for item in result.items]
    assert candidates[0].topic not in returned_topics
    assert candidates[1].topic not in returned_topics
    assert returned_topics == [c.topic for c in candidates[2:10]]


def test_generate_keyword_plan_raises_when_fewer_than_target_count_remain(
    db_session: Session,
) -> None:
    clinic = _create_sample_clinic(db_session)
    candidates = _build_candidates(8)

    db_session.add(
        Post(
            clinic_id=clinic.id,
            plan_item_id=None,
            title=candidates[0].topic,
            slug="duplicate-post",
        )
    )
    db_session.flush()

    dataforseo = FakeDataForSEOClient(keyword_ideas=_sample_keyword_ideas())
    provider = llm.FakeLLMProvider(payload=TopicPlanLLMOutput(topics=candidates).model_dump_json())

    with pytest.raises(ValueError, match="Expected 8 distinct non-duplicate topics"):
        generate_keyword_plan(
            db_session,
            clinic.id,
            month="2027-01",
            dataforseo_client=dataforseo,
            serp_top_n=1,
            llm_provider=provider,
        )

    assert ContentPlanRepository(db_session).list_for_clinic(clinic.id) == []


def test_generate_keyword_plan_raises_if_month_already_exists(
    db_session: Session,
) -> None:
    clinic = _create_sample_clinic(db_session)
    ContentPlanRepository(db_session).create(clinic.id, month="2027-03", status="draft")
    db_session.flush()

    dataforseo = FakeDataForSEOClient(keyword_ideas=_sample_keyword_ideas())
    provider = llm.FakeLLMProvider(
        payload=TopicPlanLLMOutput(topics=_build_candidates(8)).model_dump_json()
    )

    with pytest.raises(ValueError, match="already exists"):
        generate_keyword_plan(
            db_session,
            clinic.id,
            month="2027-03",
            dataforseo_client=dataforseo,
            llm_provider=provider,
        )


def test_generate_keyword_plan_isolates_tenants(
    db_session: Session,
) -> None:
    clinic_a = _create_sample_clinic(db_session, name="Clinic Alpha")
    clinic_b = _create_sample_clinic(db_session, name="Clinic Beta")
    candidates = _build_candidates(8)

    db_session.add(
        Post(
            clinic_id=clinic_a.id,
            plan_item_id=None,
            title=candidates[0].topic,
            slug="clinic-a-existing-post",
        )
    )
    db_session.flush()

    dataforseo = FakeDataForSEOClient(keyword_ideas=_sample_keyword_ideas())
    provider = llm.FakeLLMProvider(payload=TopicPlanLLMOutput(topics=candidates).model_dump())

    result_b = generate_keyword_plan(
        db_session,
        clinic_b.id,
        month="2027-01",
        dataforseo_client=dataforseo,
        serp_top_n=1,
        llm_provider=provider,
    )

    assert len(result_b.items) == 8
    assert result_b.skipped_duplicates == []
    assert result_b.items[0].topic == candidates[0].topic

    assert ContentPlanRepository(db_session).list_for_clinic(clinic_a.id) == []
    assert PlanItemRepository(db_session).list_for_plan(clinic_a.id, result_b.content_plan_id) == []
