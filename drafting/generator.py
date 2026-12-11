from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

import llm
import sources
from app.db.models import PostStatus
from app.db.repositories import (
    ClinicRepository,
    PlanItemRepository,
    PostRepository,
    PostVersionRepository,
)
from drafting.prompts import (
    build_brief_messages,
    build_draft_messages,
    build_outline_messages,
)
from drafting.schemas import ArticleBrief, ArticleDraft, ArticleOutline, DraftResult
from llm.providers import LLMProvider
from planning.duplicates import assert_not_duplicate_before_drafting
from sources.embeddings import EmbeddingProvider
from sources.retriever import RetrievedChunk


class InsufficientSourcesError(ValueError):
    """Raised when no approved source chunks are retrieved for a topic."""


class InvalidClaimSourceError(ValueError):
    """Raised when a generated claim references a chunk_id outside retrieved sources."""


class MissingPlanItemError(ValueError):
    """Raised when the requested PlanItem does not exist for the clinic."""


class MissingClinicProfileError(ValueError):
    """Raised when the clinic or its profile does not exist."""


def _validate_claim_sources(draft: ArticleDraft, chunks: list[RetrievedChunk]) -> None:
    allowed_ids = {chunk.chunk_id for chunk in chunks}
    for section in draft.sections:
        for claim in section.claims:
            if claim.source_chunk_id not in allowed_ids:
                raise InvalidClaimSourceError(
                    f"Claim references unapproved source_chunk_id={claim.source_chunk_id}"
                )
    for faq in draft.faqs:
        if faq.source_chunk_id is not None and faq.source_chunk_id not in allowed_ids:
            raise InvalidClaimSourceError(
                f"FAQ references unapproved source_chunk_id={faq.source_chunk_id}"
            )


def _flatten_claims(draft: ArticleDraft) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for section in draft.sections:
        for claim in section.claims:
            item = claim.model_dump(mode="json")
            item["section_h2"] = section.h2
            flattened.append(item)
    return flattened


def _call_structured_step[TModel: BaseModel](
    messages: list[dict[str, str]],
    schema: type[TModel],
    *,
    session: Session,
    clinic_id: UUID,
    llm_provider: LLMProvider | None,
    config_path: Path | None,
) -> TModel:
    result = llm.call(
        "article_drafting",
        messages,
        schema,
        session=session,
        clinic_id=clinic_id,
        provider_override=llm_provider,
        config_path=config_path,
    )
    if isinstance(result, schema):
        return result
    return schema.model_validate(result)


def generate_article_draft(
    session: Session,
    clinic_id: UUID,
    plan_item_id: UUID,
    *,
    embedder: EmbeddingProvider | None = None,
    llm_provider: LLMProvider | None = None,
    config_path: Path | None = None,
    source_k: int = 6,
) -> DraftResult:
    profile = ClinicRepository(session).get_profile(clinic_id)
    if profile is None:
        raise MissingClinicProfileError(f"ClinicProfile not found for clinic {clinic_id}")

    plan_item = PlanItemRepository(session).get_by_id(clinic_id, plan_item_id)
    if plan_item is None:
        raise MissingPlanItemError(f"PlanItem {plan_item_id} not found for clinic {clinic_id}")

    assert_not_duplicate_before_drafting(
        session,
        clinic_id,
        title=plan_item.topic,
        primary_keyword=plan_item.primary_keyword,
        summary=plan_item.reasoning,
        embedder=embedder,
        config_path=config_path,
    )

    query = f"{plan_item.topic} {plan_item.primary_keyword}".strip()
    retrieved_chunks = sources.retrieve(
        profile.effective_niche,
        query,
        k=source_k,
        session=session,
        clinic_id=clinic_id,
        embedder=embedder,
        config_path=config_path,
    )
    if not retrieved_chunks:
        raise InsufficientSourcesError(
            f"No approved source chunks retrieved for topic '{plan_item.topic}'"
        )

    post_repo = PostRepository(session)
    post = post_repo.create(
        clinic_id,
        plan_item_id=plan_item.id,
        status=PostStatus.DRAFTING,
        title=plan_item.topic[:60],
    )

    brief = _call_structured_step(
        build_brief_messages(profile, plan_item, retrieved_chunks),
        ArticleBrief,
        session=session,
        clinic_id=clinic_id,
        llm_provider=llm_provider,
        config_path=config_path,
    )

    outline = _call_structured_step(
        build_outline_messages(profile, plan_item, retrieved_chunks, brief),
        ArticleOutline,
        session=session,
        clinic_id=clinic_id,
        llm_provider=llm_provider,
        config_path=config_path,
    )

    draft = _call_structured_step(
        build_draft_messages(profile, plan_item, retrieved_chunks, brief, outline),
        ArticleDraft,
        session=session,
        clinic_id=clinic_id,
        llm_provider=llm_provider,
        config_path=config_path,
    )

    _validate_claim_sources(draft, retrieved_chunks)

    draft_payload = draft.model_dump(mode="json")
    post.title = draft.title
    post.slug = draft.slug
    post.meta_description = draft.meta_description
    post.h1 = draft.h1
    post.summary = draft.summary
    post.sections = draft_payload["sections"]
    post.faqs = draft_payload["faqs"]
    post.internal_links = draft_payload["internal_links"]
    post.cta = draft_payload["cta"]
    post.claims = _flatten_claims(draft)
    session.flush()

    post = post_repo.transition_status(clinic_id, post.id, PostStatus.DRAFTED)
    PostVersionRepository(session).create_snapshot(
        clinic_id,
        post_id=post.id,
        version=post.version,
        snapshot=draft_payload,
        reason="initial_draft",
    )

    return DraftResult(post_id=post.id, status=PostStatus(post.status), draft=draft)
