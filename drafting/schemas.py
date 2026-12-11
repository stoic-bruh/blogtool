from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.db.models import PostStatus

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ClinicalClaim(BaseModel):
    statement: str = Field(..., min_length=1)
    source_chunk_id: UUID
    evidence_quote: str = Field(..., min_length=1)


class DraftSection(BaseModel):
    h2: str = Field(..., min_length=1)
    body_markdown: str = Field(..., min_length=1)
    claims: list[ClinicalClaim] = Field(default_factory=list)


class FAQItem(BaseModel):
    question: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)
    source_chunk_id: UUID | None = None


class InternalLinkSuggestion(BaseModel):
    anchor_text: str = Field(..., min_length=1)
    target_topic_or_path: str = Field(..., min_length=1)
    rationale: str = Field(..., min_length=1)


class CallToAction(BaseModel):
    text: str = Field(..., min_length=1)
    action_url: str = Field(..., min_length=1)


class ArticleBrief(BaseModel):
    target_audience: str = Field(..., min_length=1)
    search_intent: str = Field(..., min_length=1)
    core_angle: str = Field(..., min_length=1)
    key_questions_to_answer: list[str] = Field(..., min_length=1)
    allowed_clinical_facts: list[ClinicalClaim] = Field(..., min_length=1)
    clinic_differentiators: list[str] = Field(..., min_length=1)
    compliance_notes: list[str] = Field(default_factory=list)


class OutlineSection(BaseModel):
    h2: str = Field(..., min_length=1)
    goal: str = Field(..., min_length=1)
    planned_source_chunk_ids: list[UUID] = Field(default_factory=list)
    key_points: list[str] = Field(..., min_length=1)


class ArticleOutline(BaseModel):
    working_title: str = Field(..., min_length=1, max_length=60)
    h1: str = Field(..., min_length=1)
    sections: list[OutlineSection] = Field(..., min_length=1)
    planned_faqs: list[str] = Field(default_factory=list)
    internal_link_angles: list[str] = Field(default_factory=list)


class ArticleDraft(BaseModel):
    title: str = Field(..., min_length=1, max_length=60)
    meta_description: str = Field(..., min_length=1, max_length=155)
    slug: str = Field(..., min_length=1)
    h1: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    sections: list[DraftSection] = Field(..., min_length=1)
    faqs: list[FAQItem] = Field(default_factory=list)
    internal_links: list[InternalLinkSuggestion] = Field(default_factory=list)
    cta: CallToAction

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        cleaned = value.strip()
        if not _SLUG_RE.match(cleaned):
            raise ValueError(
                "slug must contain only lowercase ASCII letters, digits, and single hyphens"
            )
        return cleaned

    @field_validator("summary")
    @classmethod
    def _validate_one_line_summary(cls, value: str) -> str:
        if "\n" in value.strip():
            raise ValueError("summary must be a single line without newline characters")
        return value.strip()


class DraftResult(BaseModel):
    post_id: UUID
    status: PostStatus
    draft: ArticleDraft
