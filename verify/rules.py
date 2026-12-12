from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from verify.schemas import ClaimStatus, VerifiedClaim


class RetrievedChunkLike(Protocol):
    @property
    def chunk_id(self) -> uuid.UUID: ...
    @property
    def document_id(self) -> uuid.UUID: ...
    @property
    def chunk_index(self) -> int: ...
    @property
    def text(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def url(self) -> str: ...
    @property
    def publisher(self) -> str: ...
    @property
    def license_note(self) -> str: ...
    @property
    def distance(self) -> float: ...


class ClinicProfileLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def services(self) -> Sequence[str] | None: ...
    @property
    def locations(self) -> Sequence[str] | None: ...
    @property
    def doctors(self) -> Sequence[str] | None: ...
    @property
    def tone(self) -> str | None: ...
    @property
    def common_patient_questions(self) -> Sequence[str] | None: ...
    @property
    def topics_and_claims_to_avoid(self) -> Sequence[str] | None: ...


@dataclass
class RuleFinding:
    code: str
    severity: str  # "reject" or "flag"
    message: str
    section: str = "General"


@dataclass
class RuleCheckOutcome:
    reject_reasons: list[str] = field(default_factory=list)
    flags: list[RuleFinding] = field(default_factory=list)


_DOSAGE_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|µg|ug|g|ml|cc|iu|meq|units?|tablets?|capsules?|drops?|tsp|tbsp)\b"
    r"(?:\s*(?:per|every|daily|twice|thrice|q\d+h|x\s*\d+))?",
    re.IGNORECASE,
)
_URL_PATTERN = re.compile(r"https?://[^\s)\]>,\"']+", re.IGNORECASE)
_STAT_METRIC_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|percent|x|times|fold)\b",
    re.IGNORECASE,
)
_NUMBER_TOKEN_PATTERN = re.compile(r"\b\d+(?:\.\d+)?%?\b")
_WORD_PATTERN = re.compile(r"[A-Za-z0-9']+")
_SENTENCE_SPLIT_PATTERN = re.compile(r"[.!?]+(?:\s+|$)")
_VOWEL_GROUP_PATTERN = re.compile(r"[aeiouy]+", re.IGNORECASE)


def normalize_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip(".,);:!?\"']>").rstrip("/")
    return cleaned.lower()


def extract_urls(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _URL_PATTERN.findall(text):
        norm = normalize_url(match)
        if norm and norm not in seen:
            seen.add(norm)
            found.append(norm)
    return found


def count_syllables(word: str) -> int:
    cleaned = re.sub(r"[^A-Za-z]", "", word).lower()
    if not cleaned:
        return 0
    if len(cleaned) <= 3:
        return 1
    cleaned = re.sub(r"(?:[^laeiouy]es|ed|[^laeiouy]e)$", "", cleaned)
    cleaned = re.sub(r"^y", "", cleaned)
    groups = _VOWEL_GROUP_PATTERN.findall(cleaned)
    return max(1, len(groups))


def calculate_flesch_reading_ease(text: str) -> float:
    words = _WORD_PATTERN.findall(text)
    if not words:
        return 0.0
    sentences = [s for s in _SENTENCE_SPLIT_PATTERN.split(text.strip()) if s.strip()]
    sentence_count = max(1, len(sentences))
    syllable_count = sum(count_syllables(w) for w in words)
    words_per_sentence = len(words) / sentence_count
    syllables_per_word = syllable_count / len(words)
    score = 206.835 - (1.015 * words_per_sentence) - (84.6 * syllables_per_word)
    return round(max(0.0, min(121.22, score)), 2)


def count_words(text: str) -> int:
    return len(_WORD_PATTERN.findall(text))


def check_clinic_details_present(text: str, clinic: ClinicProfileLike) -> bool:
    lowered = text.lower()
    if clinic.name and clinic.name.strip().lower() in lowered:
        return True
    candidates: list[str] = []
    for seq in (clinic.services, clinic.locations, clinic.doctors, clinic.common_patient_questions):
        if seq:
            candidates.extend(item.strip().lower() for item in seq if item and item.strip())
    return any(term in lowered for term in candidates)


def _collect_allowed_sources(chunks: Sequence[RetrievedChunkLike]) -> set[str]:
    allowed: set[str] = set()
    for chunk in chunks:
        if chunk.url:
            allowed.add(normalize_url(chunk.url))
        if chunk.title:
            allowed.add(chunk.title.strip().lower())
        if chunk.publisher:
            allowed.add(chunk.publisher.strip().lower())
    return allowed


def _collect_source_numbers(chunks: Sequence[RetrievedChunkLike]) -> set[str]:
    numbers: set[str] = set()
    for chunk in chunks:
        for match in _NUMBER_TOKEN_PATTERN.findall(chunk.text):
            numbers.add(match.lower())
    return numbers


def _collect_source_stat_metrics(chunks: Sequence[RetrievedChunkLike]) -> set[str]:
    metrics: set[str] = set()
    for chunk in chunks:
        for match in _STAT_METRIC_PATTERN.findall(chunk.text):
            metrics.add(re.sub(r"\s+", "", match.lower()))
    return metrics


def run_rule_checks(
    *,
    draft_text: str,
    disclaimer: str,
    claims: Sequence[VerifiedClaim],
    clinic_profile: ClinicProfileLike,
    source_chunks: Sequence[RetrievedChunkLike],
    policy: dict[str, Any],
) -> RuleCheckOutcome:
    outcome = RuleCheckOutcome()
    lowered_text = draft_text.lower()

    if len(claims) == 0:
        outcome.flags.append(
            RuleFinding(
                code="no_claims_extracted",
                severity="flag",
                message="No factual claims were extracted from the draft.",
            )
        )

    required_disclaimer = str(policy.get("required_disclaimer", "")).strip()
    if required_disclaimer:
        has_disclaimer = (
            required_disclaimer.lower() in lowered_text
            or required_disclaimer.lower() in disclaimer.lower()
        )
        if not has_disclaimer:
            msg = "Missing required medical disclaimer."
            outcome.reject_reasons.append(msg)
            outcome.flags.append(
                RuleFinding(code="missing_disclaimer", severity="reject", message=msg)
            )

    banned_phrases: list[str] = [
        str(p).strip().lower() for p in policy.get("banned_phrases", []) if str(p).strip()
    ]
    for phrase in banned_phrases:
        if phrase in lowered_text:
            msg = f"Contains banned phrase: '{phrase}'."
            outcome.reject_reasons.append(msg)
            outcome.flags.append(RuleFinding(code="banned_phrase", severity="reject", message=msg))

    avoid_items: list[str] = []
    if clinic_profile.topics_and_claims_to_avoid:
        avoid_items = [
            item.strip().lower()
            for item in clinic_profile.topics_and_claims_to_avoid
            if item and item.strip()
        ]
    for avoid_term in avoid_items:
        if avoid_term in lowered_text:
            msg = f"Matches clinic avoid list item: '{avoid_term}'."
            outcome.reject_reasons.append(msg)
            outcome.flags.append(
                RuleFinding(code="clinic_avoid_item", severity="reject", message=msg)
            )

    if _DOSAGE_PATTERN.search(draft_text):
        msg = "Draft contains medication dosage instructions, which are disallowed."
        outcome.reject_reasons.append(msg)
        outcome.flags.append(RuleFinding(code="dosage_detected", severity="reject", message=msg))

    allowed_sources = _collect_allowed_sources(source_chunks)
    allowed_urls = {normalize_url(c.url) for c in source_chunks if c.url}
    source_numbers = _collect_source_numbers(source_chunks)
    source_stat_metrics = _collect_source_stat_metrics(source_chunks)

    for url in extract_urls(draft_text):
        if url not in allowed_urls:
            msg = f"URL in draft text not in approved source chunks: '{url}'."
            outcome.reject_reasons.append(msg)
            outcome.flags.append(
                RuleFinding(code="unapproved_draft_url", severity="reject", message=msg)
            )

    flagged_stat_claims: set[str] = set()
    for claim in claims:
        for cited in claim.cited_sources:
            normalized_cited = (
                normalize_url(cited)
                if cited.strip().lower().startswith(("http://", "https://"))
                else cited.strip().lower()
            )
            if normalized_cited and normalized_cited not in allowed_sources:
                msg = f"Cited source or link not in approved source set: '{cited}'."
                outcome.reject_reasons.append(msg)
                outcome.flags.append(
                    RuleFinding(
                        code="unapproved_source_citation",
                        severity="reject",
                        message=msg,
                        section=claim.section,
                    )
                )

        if claim.has_statistic:
            claim_numbers = set(_NUMBER_TOKEN_PATTERN.findall(claim.statement))
            unmatched_nums = {n.lower() for n in claim_numbers if n.lower() not in source_numbers}
            if unmatched_nums or claim.status != ClaimStatus.SUPPORTED:
                msg = f"Statistic in claim '{claim.id}' not verified in source chunks."
                outcome.flags.append(
                    RuleFinding(
                        code="ungrounded_statistic",
                        severity="flag",
                        message=msg,
                        section=claim.section,
                    )
                )
                flagged_stat_claims.add(claim.id)

    for stat_match in _STAT_METRIC_PATTERN.findall(draft_text):
        compact = re.sub(r"\s+", "", stat_match.lower())
        if compact not in source_stat_metrics:
            msg = f"Statistic '{stat_match}' in draft text not found in approved source chunks."
            if not any(
                f.code == "ungrounded_statistic" and stat_match.lower() in f.message.lower()
                for f in outcome.flags
            ):
                outcome.flags.append(
                    RuleFinding(
                        code="ungrounded_statistic",
                        severity="flag",
                        message=msg,
                    )
                )

    min_words = int(policy.get("min_words", 0))
    max_words = int(policy.get("max_words", 100_000))
    word_count = count_words(draft_text)
    if min_words > 0 and word_count < min_words:
        outcome.flags.append(
            RuleFinding(
                code="below_min_words",
                severity="flag",
                message=f"Word count {word_count} is below minimum {min_words}.",
            )
        )
    if max_words > 0 and word_count > max_words:
        outcome.flags.append(
            RuleFinding(
                code="above_max_words",
                severity="flag",
                message=f"Word count {word_count} exceeds maximum {max_words}.",
            )
        )

    return outcome
