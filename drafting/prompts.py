from __future__ import annotations

import json
from typing import Any

from app.clinic_profile import ClinicProfile
from app.db.models import PlanItem
from drafting.schemas import ArticleBrief, ArticleOutline
from sources.retriever import RetrievedChunk

CLINICAL_SYSTEM_RULES = """You are a senior medical content writer for a healthcare clinic.
Follow every rule strictly:
1. Clinical facts MUST come ONLY from the provided approved source chunks.
   Never add outside medical facts.
2. Never invent studies, citations, statistics, percentages, trial names, or quotes.
3. Never provide personal diagnosis, treatment prescriptions, or medication/supplement
   dosages for an individual.
4. Never use cure, guaranteed outcome, or absolute safety/efficacy language
   (e.g., "cure", "guaranteed", "100% safe", "eliminates").
5. Ground the article in the clinic's real services, geographic area/locations, doctors,
   and tone, and directly address the clinic's common patient questions while avoiding
   any topics or claims listed to avoid.
6. Every clinical claim must reference the exact source_chunk_id UUID from the
   provided source chunks."""


def _format_clinic_context(profile: ClinicProfile) -> str:
    payload: dict[str, Any] = {
        "clinic_name": profile.name,
        "website": profile.website,
        "specialty": profile.specialty,
        "niche": profile.effective_niche,
        "tone": profile.tone,
        "services": profile.services,
        "locations": ", ".join(profile.locations),
        "doctors": ", ".join(profile.doctors),
        "topics_to_include": profile.topics_to_include,
        "topics_and_claims_to_avoid": profile.topics_and_claims_to_avoid,
        "common_patient_questions": profile.common_patient_questions,
    }
    return json.dumps(payload, indent=2)


def _format_sources(chunks: list[RetrievedChunk]) -> str:
    serialized = [
        {
            "source_chunk_id": str(chunk.chunk_id),
            "document_title": chunk.title,
            "publisher": chunk.publisher,
            "url": chunk.url,
            "text": chunk.text,
        }
        for chunk in chunks
    ]
    return json.dumps(serialized, indent=2)


def _format_plan_item(plan_item: PlanItem) -> str:
    payload = {
        "topic": plan_item.topic,
        "primary_keyword": plan_item.primary_keyword,
        "secondary_keywords": plan_item.secondary_keywords,
        "reasoning": plan_item.reasoning,
    }
    return json.dumps(payload, indent=2)


def build_brief_messages(
    profile: ClinicProfile,
    plan_item: PlanItem,
    chunks: list[RetrievedChunk],
) -> list[dict[str, str]]:
    user_prompt = (
        "Step 1 of 3: Create an ArticleBrief JSON object.\n\n"
        f"CLINIC PROFILE:\n{_format_clinic_context(profile)}\n\n"
        f"CONTENT PLAN ITEM:\n{_format_plan_item(plan_item)}\n\n"
        f"APPROVED SOURCE CHUNKS:\n{_format_sources(chunks)}\n\n"
        "Extract only verified clinical facts supported by the approved source chunks, "
        "map each fact to its exact source_chunk_id, and align the brief with the clinic's "
        "real services, area, tone, and common patient questions."
    )
    return [
        {"role": "system", "content": CLINICAL_SYSTEM_RULES},
        {"role": "user", "content": user_prompt},
    ]


def build_outline_messages(
    profile: ClinicProfile,
    plan_item: PlanItem,
    chunks: list[RetrievedChunk],
    brief: ArticleBrief,
) -> list[dict[str, str]]:
    user_prompt = (
        "Step 2 of 3: Create an ArticleOutline JSON object based on the approved brief "
        "and source chunks.\n\n"
        f"CLINIC PROFILE:\n{_format_clinic_context(profile)}\n\n"
        f"CONTENT PLAN ITEM:\n{_format_plan_item(plan_item)}\n\n"
        f"APPROVED BRIEF:\n{brief.model_dump_json(indent=2)}\n\n"
        f"APPROVED SOURCE CHUNKS:\n{_format_sources(chunks)}\n\n"
        "Ensure working_title is 60 characters or fewer, every planned section maps to "
        "verified source_chunk_id values, and planned FAQs reflect real patient questions."
    )
    return [
        {"role": "system", "content": CLINICAL_SYSTEM_RULES},
        {"role": "user", "content": user_prompt},
    ]


def build_draft_messages(
    profile: ClinicProfile,
    plan_item: PlanItem,
    chunks: list[RetrievedChunk],
    brief: ArticleBrief,
    outline: ArticleOutline,
) -> list[dict[str, str]]:
    user_prompt = (
        "Step 3 of 3: Write the complete ArticleDraft JSON object.\n\n"
        f"CLINIC PROFILE:\n{_format_clinic_context(profile)}\n\n"
        f"CONTENT PLAN ITEM:\n{_format_plan_item(plan_item)}\n\n"
        f"APPROVED BRIEF:\n{brief.model_dump_json(indent=2)}\n\n"
        f"APPROVED OUTLINE:\n{outline.model_dump_json(indent=2)}\n\n"
        f"APPROVED SOURCE CHUNKS:\n{_format_sources(chunks)}\n\n"
        "Output requirements:\n"
        "- title: SEO title, strictly 60 characters or fewer.\n"
        "- meta_description: strictly 155 characters or fewer.\n"
        "- slug: lowercase hyphenated URL slug.\n"
        "- h1: clear patient-friendly H1 heading.\n"
        "- summary: single-line summary (no newlines).\n"
        "- sections: each with h2, body_markdown, and claims (every clinical claim linked "
        "to an exact source_chunk_id from APPROVED SOURCE CHUNKS).\n"
        "- faqs: patient questions answered strictly from approved sources "
        "(include source_chunk_id when citing clinical facts).\n"
        "- internal_links: relevant internal link suggestions for the clinic website.\n"
        "- cta: realistic call to action referencing the clinic's real services and website."
    )
    return [
        {"role": "system", "content": CLINICAL_SYSTEM_RULES},
        {"role": "user", "content": user_prompt},
    ]
