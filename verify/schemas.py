from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ClaimStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"


class FactCheckDecision(StrEnum):
    PASSED = "passed"
    REGENERATED_PASSED = "regenerated_passed"
    HELD_FOR_REVIEW = "held_for_review"


class ExtractedClaim(BaseModel):
    id: str = Field(min_length=1)
    section: str = Field(default="General", min_length=1)
    statement: str = Field(min_length=1)
    has_statistic: bool = False
    cited_sources: list[str] = Field(default_factory=list)


class ClaimExtractionResult(BaseModel):
    claims: list[ExtractedClaim] = Field(default_factory=list)


class VerifiedClaim(BaseModel):
    id: str = Field(min_length=1)
    section: str = Field(default="General", min_length=1)
    statement: str = Field(min_length=1)
    status: ClaimStatus
    evidence: str = Field(min_length=1)
    has_statistic: bool = False
    cited_sources: list[str] = Field(default_factory=list)


class ClaimVerdictItem(BaseModel):
    claim_id: str = Field(min_length=1)
    status: ClaimStatus
    evidence: str = Field(min_length=1)


class ClaimVerificationResult(BaseModel):
    verdicts: list[ClaimVerdictItem] = Field(default_factory=list)


class SectionRegenResult(BaseModel):
    body: str = Field(min_length=1)


class QualityScorecard(BaseModel):
    support_rate: float = Field(ge=0.0, le=1.0)
    total_claims: int = Field(ge=0)
    supported_claims: int = Field(ge=0)
    partially_supported_claims: int = Field(ge=0)
    unsupported_claims: int = Field(ge=0)
    contradicted_claims: int = Field(ge=0)
    flags: list[str] = Field(default_factory=list)
    reject_reasons: list[str] = Field(default_factory=list)
    readability_score: float
    word_count: int = Field(ge=0)
    similarity_to_existing_posts: float = Field(ge=0.0, le=1.0)
    clinic_details_present: bool
    regenerated_sections: list[str] = Field(default_factory=list)
