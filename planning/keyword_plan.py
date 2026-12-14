from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import llm
from app.clinic_profile import ClinicProfile
from app.db.repositories import (
    ClinicRepository,
    ContentPlanRepository,
    PlanItemRepository,
    PostRepository,
)
from planning.dataforseo import (
    DataForSEOClient,
    KeywordIdea,
    SerpResult,
    build_dataforseo_client,
)
from planning.duplicates import find_duplicate_posts
from sources.embeddings import EmbeddingProvider

MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class TopicCandidate(BaseModel):
    topic: str = Field(min_length=1)
    primary_keyword: str = Field(min_length=1)
    secondary_keywords: list[str] = Field(default_factory=list)
    intent: str = Field(min_length=1)
    local_angle: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class TopicPlanLLMOutput(BaseModel):
    topics: list[TopicCandidate]


class PlannedTopic(BaseModel):
    plan_item_id: UUID
    topic: str
    primary_keyword: str
    secondary_keywords: list[str]
    intent: str
    local_angle: str
    reason: str
    reasoning: str
    status: str


class KeywordPlanResult(BaseModel):
    content_plan_id: UUID
    clinic_id: UUID
    month: str
    status: str
    items: list[PlannedTopic]
    skipped_duplicates: list[str] = Field(default_factory=list)


def format_plan_item_reasoning(*, local_angle: str, reason: str) -> str:
    return f"Local angle: {local_angle.strip()} | Reason: {reason.strip()}"


def _validate_month(month: str) -> None:
    if not MONTH_PATTERN.fullmatch(month):
        raise ValueError(f"Invalid month '{month}'; expected YYYY-MM format.")


def _normalize_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _build_seed_keywords(
    services: Sequence[str],
    locations: Sequence[str],
    *,
    max_seeds: int = 20,
) -> list[str]:
    seeds: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        cleaned = candidate.strip()
        key = cleaned.lower()
        if cleaned and key not in seen and len(seeds) < max_seeds:
            seen.add(key)
            seeds.append(cleaned)

    for service in services:
        _add(service)

    for location in locations:
        for service in services:
            _add(f"{service} {location}")

    return seeds


def _deduplicate_and_sort_ideas(ideas: Sequence[KeywordIdea]) -> list[KeywordIdea]:
    best_by_keyword: dict[str, KeywordIdea] = {}
    for idea in ideas:
        key = idea.keyword.strip().lower()
        if not key:
            continue
        existing = best_by_keyword.get(key)
        if existing is None or idea.search_volume > existing.search_volume:
            best_by_keyword[key] = idea

    return sorted(
        best_by_keyword.values(),
        key=lambda item: (-item.search_volume, item.keyword.lower()),
    )


def _collect_existing_duplicate_keys(
    session: Session,
    clinic_id: UUID,
) -> tuple[set[str], set[str], list[dict[str, str]]]:
    posts = PostRepository(session).list_for_clinic(clinic_id)
    plans = ContentPlanRepository(session).list_for_clinic(clinic_id)
    item_repo = PlanItemRepository(session)

    plan_items_by_id: dict[UUID, Any] = {}
    for plan in plans:
        for item in item_repo.list_for_plan(clinic_id, plan.id):
            plan_items_by_id[item.id] = item

    normalized_keys: set[str] = set()
    slug_keys: set[str] = set()
    prompt_summaries: list[dict[str, str]] = []

    for post in posts:
        summary: dict[str, str] = {}
        if isinstance(post.title, str) and post.title.strip():
            title_clean = post.title.strip()
            summary["title"] = title_clean
            normalized_keys.add(_normalize_text(title_clean))
            slug_keys.add(_slugify(title_clean))

        if isinstance(post.slug, str) and post.slug.strip():
            slug_clean = post.slug.strip()
            summary["slug"] = slug_clean
            slug_keys.add(_slugify(slug_clean))
            normalized_keys.add(_normalize_text(slug_clean))

        if post.plan_item_id is not None and post.plan_item_id in plan_items_by_id:
            linked_item = plan_items_by_id[post.plan_item_id]
            if isinstance(linked_item.primary_keyword, str) and linked_item.primary_keyword.strip():
                kw_clean = linked_item.primary_keyword.strip()
                summary["primary_keyword"] = kw_clean
                normalized_keys.add(_normalize_text(kw_clean))
                slug_keys.add(_slugify(kw_clean))
            if isinstance(linked_item.topic, str) and linked_item.topic.strip():
                topic_clean = linked_item.topic.strip()
                normalized_keys.add(_normalize_text(topic_clean))
                slug_keys.add(_slugify(topic_clean))

        if summary:
            prompt_summaries.append(summary)

    normalized_keys.discard("")
    slug_keys.discard("")
    return normalized_keys, slug_keys, prompt_summaries


def _build_planning_messages(
    profile: ClinicProfile,
    *,
    month: str,
    target_count: int,
    keyword_ideas: Sequence[KeywordIdea],
    serp_by_keyword: Mapping[str, Sequence[SerpResult]],
    existing_posts: Sequence[Mapping[str, str]],
) -> list[dict[str, str]]:
    system_prompt = (
        "You are a senior healthcare content strategist planning monthly blog topics "
        "for a local medical clinic. Cluster the provided keyword ideas by search "
        "intent and organic SERP landscape, and select exactly "
        f"{target_count} distinct, high-value blog topics for {month}. "
        "Every topic must include a clear primary_keyword, relevant secondary_keywords, "
        "search intent (informational, commercial, transactional, or local), a "
        "specific local_angle tied to the clinic's locations, and a concise reason "
        "grounded in the search volume and SERP findings. "
        "Do NOT repeat or closely duplicate any existing published posts listed in "
        "existing_posts_to_avoid, and strictly respect topics_and_claims_to_avoid."
    )

    payload = {
        "month": month,
        "target_count": target_count,
        "clinic": {
            "specialty": profile.specialty,
            "services": profile.services,
            "locations": profile.locations,
            "topics_to_include": profile.topics_to_include,
            "topics_and_claims_to_avoid": profile.topics_and_claims_to_avoid,
            "common_patient_questions": profile.common_patient_questions,
        },
        "existing_posts_to_avoid": list(existing_posts),
        "keyword_ideas": [idea.model_dump() for idea in keyword_ideas],
        "top_serp_results": {
            kw: [res.model_dump() for res in results] for kw, results in serp_by_keyword.items()
        },
    }

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(payload, indent=2)},
    ]


def _filter_candidates(
    candidates: Sequence[TopicCandidate],
    *,
    existing_normalized: set[str],
    existing_slugs: set[str],
    target_count: int,
) -> tuple[list[TopicCandidate], list[str]]:
    selected: list[TopicCandidate] = []
    skipped_duplicates: list[str] = []
    seen_topics: set[str] = set()
    seen_keywords: set[str] = set()

    for candidate in candidates:
        topic_clean = candidate.topic.strip()
        kw_clean = candidate.primary_keyword.strip()
        if not topic_clean or not kw_clean:
            continue

        topic_norm = _normalize_text(topic_clean)
        topic_slug = _slugify(topic_clean)
        kw_norm = _normalize_text(kw_clean)
        kw_slug = _slugify(kw_clean)

        is_existing_duplicate = (
            topic_norm in existing_normalized
            or kw_norm in existing_normalized
            or topic_slug in existing_slugs
            or kw_slug in existing_slugs
        )
        if is_existing_duplicate:
            skipped_duplicates.append(topic_clean)
            continue

        if topic_norm in seen_topics or kw_norm in seen_keywords:
            skipped_duplicates.append(topic_clean)
            continue

        seen_topics.add(topic_norm)
        seen_keywords.add(kw_norm)

        cleaned_secondary: list[str] = []
        seen_secondary: set[str] = {kw_norm}
        for sec in candidate.secondary_keywords:
            sec_clean = sec.strip()
            sec_norm = _normalize_text(sec_clean)
            if sec_clean and sec_norm and sec_norm not in seen_secondary:
                seen_secondary.add(sec_norm)
                cleaned_secondary.append(sec_clean)

        selected.append(
            TopicCandidate(
                topic=topic_clean,
                primary_keyword=kw_clean,
                secondary_keywords=cleaned_secondary,
                intent=candidate.intent.strip(),
                local_angle=candidate.local_angle.strip(),
                reason=candidate.reason.strip(),
            )
        )
        if len(selected) == target_count:
            break

    return selected, skipped_duplicates


def generate_keyword_plan(
    session: Session,
    clinic_id: UUID,
    *,
    month: str,
    dataforseo_client: DataForSEOClient | None = None,
    target_count: int = 8,
    serp_top_n: int = 10,
    keyword_idea_limit: int = 50,
    llm_provider: Any | None = None,
    embedder: EmbeddingProvider | None = None,
    config_path: Path | None = None,
) -> KeywordPlanResult:
    """Generate and persist a tenant-scoped monthly keyword plan for a clinic."""
    _validate_month(month)
    if target_count < 1:
        raise ValueError("target_count must be at least 1.")
    if serp_top_n < 0:
        raise ValueError("serp_top_n cannot be negative.")

    plan_repo = ContentPlanRepository(session)
    existing_plans = plan_repo.list_for_clinic(clinic_id)
    if any(plan.month == month for plan in existing_plans):
        raise ValueError(f"Content plan already exists for clinic {clinic_id} and month {month}.")

    profile = ClinicRepository(session).get_profile(clinic_id)
    if profile is None:
        raise ValueError(f"Clinic profile not found for clinic {clinic_id}.")

    services = [s.strip() for s in profile.services if s.strip()]
    locations = [loc.strip() for loc in profile.locations if loc.strip()]
    if not services:
        raise ValueError("Clinic profile must define at least one service.")
    if not locations:
        raise ValueError("Clinic profile must define at least one location.")

    primary_location = locations[0]
    resolved_client = dataforseo_client or build_dataforseo_client(
        niche=profile.specialty,
        city=primary_location,
        services=services,
        common_patient_questions=profile.common_patient_questions,
    )

    seed_keywords = _build_seed_keywords(services, locations)
    raw_ideas = resolved_client.fetch_keyword_ideas(
        seed_keywords,
        location_name=primary_location,
        limit=keyword_idea_limit,
    )
    sorted_ideas = _deduplicate_and_sort_ideas(raw_ideas)

    serp_by_keyword: dict[str, list[SerpResult]] = {}
    for idea in sorted_ideas[:serp_top_n]:
        serp_by_keyword[idea.keyword] = resolved_client.fetch_serp_results(
            idea.keyword,
            location_name=primary_location,
            depth=10,
        )

    existing_normalized, existing_slugs, existing_post_summaries = _collect_existing_duplicate_keys(
        session, clinic_id
    )

    messages = _build_planning_messages(
        profile,
        month=month,
        target_count=target_count,
        keyword_ideas=sorted_ideas,
        serp_by_keyword=serp_by_keyword,
        existing_posts=existing_post_summaries,
    )

    llm_output = llm.call(
        "topic_planning",
        messages,
        TopicPlanLLMOutput,
        session=session,
        clinic_id=clinic_id,
        provider_override=llm_provider,
        config_path=config_path,
    )

    selected_topics, skipped_duplicates = _filter_candidates(
        llm_output.topics,
        existing_normalized=existing_normalized,
        existing_slugs=existing_slugs,
        target_count=target_count
        if not PostRepository(session).has_embeddings(clinic_id)
        else len(llm_output.topics),
    )

    if embedder is not None or PostRepository(session).has_embeddings(clinic_id):
        semantically_unique: list[TopicCandidate] = []
        for candidate in selected_topics:
            matches = find_duplicate_posts(
                session,
                clinic_id,
                title=candidate.topic,
                primary_keyword=candidate.primary_keyword,
                summary=candidate.reason,
                embedder=embedder,
                config_path=config_path,
            )
            if matches:
                skipped_duplicates.append(candidate.topic)
                continue
            semantically_unique.append(candidate)
            if len(semantically_unique) == target_count:
                break
        selected_topics = semantically_unique
    else:
        selected_topics = selected_topics[:target_count]

    if len(selected_topics) < target_count:
        raise ValueError(
            f"Expected {target_count} distinct non-duplicate topics, "
            f"but only {len(selected_topics)} remained after filtering duplicates."
        )

    content_plan = plan_repo.create(clinic_id, month=month, status="draft")
    item_repo = PlanItemRepository(session)
    planned_items: list[PlannedTopic] = []

    for candidate in selected_topics:
        reasoning = format_plan_item_reasoning(
            local_angle=candidate.local_angle,
            reason=candidate.reason,
        )
        created_item = item_repo.create(
            clinic_id,
            content_plan_id=content_plan.id,
            topic=candidate.topic,
            primary_keyword=candidate.primary_keyword,
            secondary_keywords=candidate.secondary_keywords,
            intent=candidate.intent,
            reasoning=reasoning,
            status="planned",
        )
        planned_items.append(
            PlannedTopic(
                plan_item_id=created_item.id,
                topic=created_item.topic,
                primary_keyword=created_item.primary_keyword,
                secondary_keywords=list(created_item.secondary_keywords),
                intent=created_item.intent,
                local_angle=candidate.local_angle,
                reason=candidate.reason,
                reasoning=created_item.reasoning,
                status=created_item.status,
            )
        )

    session.flush()

    return KeywordPlanResult(
        content_plan_id=content_plan.id,
        clinic_id=clinic_id,
        month=content_plan.month,
        status=content_plan.status,
        items=planned_items,
        skipped_duplicates=skipped_duplicates,
    )
