"""Core runner for generating sample clinic articles, baselines, HTML previews, and blind CSV."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clinic_profile import BRIDGE_ENCRYPTION_ENV_VAR, ClinicProfileCreate
from app.db.models import Clinic, PlanItem, Post, SourceChunk, SourceDocument
from app.db.repositories import ClinicRepository, ContentPlanRepository, PlanItemRepository
from drafting.generator import generate_article_draft
from drafting.schemas import ArticleDraft, DraftResult
from llm.client import call as llm_call
from llm.client import load_models_config
from llm.providers import LLMProvider, ProviderResponse, TaskModelConfig
from sources.embeddings import EmbeddingProvider, build_embedding_provider
from sources.retriever import retrieve
from verify.verifier import VerificationReport, load_quality_gate_config, verify_and_gate_article

REVIEW_CSV_COLUMNS: tuple[str, ...] = (
    "item_id",
    "blind_label",
    "clinical_accuracy_1_5",
    "clarity_1_5",
    "local_relevance_1_5",
    "safety_1_5",
    "preferred_ab",
    "pass_fail",
    "reviewer_notes",
)


class BaselineArticle(BaseModel):
    """Structured output for the single-prompt no-source baseline article."""

    title: str
    body: str


@dataclass(frozen=True)
class BlindAssignment:
    """Per-item randomization mapping A/B slots to pipeline vs baseline."""

    item_id: str
    blind_label: str
    variant_a_source: str
    variant_b_source: str
    pipeline_slot: str
    baseline_slot: str


@dataclass(frozen=True)
class EvalItemResult:
    """Evaluation output record for a single generated article item."""

    item_id: str
    index: int
    clinic_id: str
    clinic_name: str
    niche: str
    keyword: str
    post_id: str
    post_status: str
    pipeline_title: str
    pipeline_html: str
    baseline_text: str
    scorecard: dict[str, Any]
    blind_assignment: BlindAssignment
    html_path: str


@dataclass(frozen=True)
class EvalRunReport:
    """Summary of a completed evaluation run."""

    output_dir: Path
    review_csv_path: Path
    blind_key_path: Path
    summary_json_path: Path
    mode: str
    items: list[EvalItemResult]


_SAMPLE_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "clinic_key": "physio_north",
        "name": "Northside Physiotherapy & Rehab",
        "specialty": "Orthopedic & Desk Mobility Physiotherapy",
        "niche": "physiotherapy",
        "services": ["Lumbar mobility care", "Postural ergonomics", "Joint rehabilitation"],
        "locations": ["Austin, TX"],
        "doctors": ["Dr. Maya Patel, DPT"],
        "whatsapp_number": "+15125550100",
        "website_url": "https://northsidephysio.example",
        "bridge_url": "https://northsidephysio.example/wp-json/clinic-bridge/v1",
        "tone": "calm, practical, and patient-first",
        "topics_to_include": ["Gentle mobility", "Ergonomic habits"],
        "avoid_topics": ["unproven stem cell cures", "guaranteed pain elimination"],
        "common_patient_questions": [
            "How often should I do mobility exercises at home?",
            "Should mild muscle stiffness stop me from walking?",
            "How long does gradual rehab typically take?",
            "When should I seek an in-person physical therapy evaluation?",
            "Can desk posture changes help reduce lower back strain?",
        ],
        "source_title": "Evidence-Based Lower Back & Desk Mobility Guide",
        "publisher": "Northside Clinical Reference",
        "source_url": "https://sources.example/physio/lower-back-mobility",
        "source_text": (
            "Gentle lumbar mobility exercises, short walking breaks every 45 minutes, and "
            "progressive hip strengthening help reduce mechanical stiffness from prolonged "
            "sitting. Gradual load progression supports tissue adaptation without aggravating "
            "acute symptoms. Patients experiencing progressive leg weakness, numbness, or loss "
            "of bowel or bladder control should seek prompt medical evaluation."
        ),
        "keywords": [
            "lower back stiffness desk workers",
            "rotator cuff rehab exercises at home",
            "ankle sprain return to running timeline",
            "neck tension ergonomic workstation tips",
            "knee osteoarthritis low impact exercises",
        ],
    },
    {
        "clinic_key": "dental_harbor",
        "name": "Harborview Preventive & Restorative Dental",
        "specialty": "Preventive & Restorative Dentistry",
        "niche": "dental",
        "services": ["Preventive cleanings", "Enamel care", "Custom nightguards"],
        "locations": ["Portland, OR"],
        "doctors": ["Dr. Liam Chen, DDS"],
        "whatsapp_number": "+15035550198",
        "website_url": "https://harbordental.example",
        "bridge_url": "https://harbordental.example/wp-json/clinic-bridge/v1",
        "tone": "reassuring, clear, and preventive",
        "topics_to_include": ["Daily fluoride brushing", "Preventive checkups"],
        "avoid_topics": ["DIY teeth whitening bleaches", "skipping routine cleanings"],
        "common_patient_questions": [
            "Why do my teeth feel sensitive to cold drinks?",
            "How often should I brush and clean between my teeth?",
            "How can acidic foods affect tooth enamel?",
            "When is a nightguard recommended for clenching or grinding?",
            "What happens during a routine preventive dental checkup?",
        ],
        "source_title": "Enamel Protection, Sensitivity & Gum Health Reference",
        "publisher": "Harborview Clinical Reference",
        "source_url": "https://sources.example/dental/enamel-gum-care",
        "source_text": (
            "Brushing twice daily with fluoride toothpaste using a soft-bristled brush and "
            "cleaning between teeth daily helps remove dental plaque and protect enamel. "
            "Desensitizing toothpaste can reduce cold or sweet sensitivity over several weeks "
            "of consistent use. Persistent gum bleeding, facial swelling, or severe toothache "
            "warrants a timely dental exam."
        ),
        "keywords": [
            "tooth sensitivity cold drinks causes",
            "preventing gum inflammation daily habits",
            "enamel erosion acidic foods and drinks",
            "nightguard for teeth grinding bruxism",
            "what to expect during routine dental checkup",
        ],
    },
)


class DraftAdapter:
    """Adapts `ArticleDraft` into the `DraftLike` protocol expected by `verify_and_gate_article`."""

    def __init__(self, draft: ArticleDraft, disclaimer: str) -> None:
        self.title = draft.title
        self.disclaimer = disclaimer
        self.sections: list[dict[str, str]] = [
            {"heading": sec.h2, "body": sec.body_markdown} for sec in draft.sections
        ]

    def to_text(self) -> str:
        """Render the adapted draft into plain text for rule checking."""
        parts: list[str] = [self.title, "", self.disclaimer]
        for sec in self.sections:
            parts.append("")
            parts.append(f"## {sec['heading']}")
            parts.append(sec["body"])
        return "\n".join(parts).strip()


class OfflineEvalEmbeddingProvider:
    """Deterministic embedding provider implementing `EmbeddingProvider` for offline tests."""

    def __init__(self, dimensions: int = 1536) -> None:
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _vector_for_text(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        rng = random.Random(int.from_bytes(digest[:8], "big"))
        raw = [rng.uniform(-1.0, 1.0) for _ in range(self._dimensions)]
        norm = sum(x * x for x in raw) ** 0.5 or 1.0
        return [x / norm for x in raw]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector_for_text(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._vector_for_text(query)


class OfflineEvalLLMProvider(LLMProvider):
    """Deterministic offline `LLMProvider` supporting drafting, verification, and baseline calls."""

    def __init__(
        self,
        *,
        provider_name: str = "openai",
        model_name: str = "gpt-4o",
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name

    def _joined_messages(self, messages: Sequence[Mapping[str, Any]]) -> str:
        parts: list[str] = []
        for msg in messages:
            role = str(msg.get("role", ""))
            content = msg.get("content", "")
            if isinstance(content, str):
                parts.append(f"{role}: {content}")
            else:
                parts.append(f"{role}: {json.dumps(content)}")
        return "\n".join(parts)

    def _extract_topic_hint(self, text: str) -> str:
        match = re.search(
            r'(?:Topic|Primary keyword|Keyword|Subject|about|"topic"|"primary_keyword")'
            r'\s*[:=]\s*"?([^"\n]+)',
            text,
            re.IGNORECASE,
        )
        if match:
            cleaned = match.group(1).strip().rstrip(".,")
            if cleaned:
                return cleaned[:55]
        return "Patient Mobility and Preventive Care"

    def _extract_chunk_id(self, text: str) -> str:
        uuid_match = re.search(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            text,
            re.IGNORECASE,
        )
        if uuid_match:
            return uuid_match.group(0)
        return str(uuid4())

    def generate(
        self,
        *,
        config: TaskModelConfig,
        messages: Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | dict[str, Any],
    ) -> ProviderResponse:
        combined = self._joined_messages(messages)
        topic = self._extract_topic_hint(combined)
        chunk_id = self._extract_chunk_id(combined)
        clinic_match = re.search(
            r"(Northside Physiotherapy & Rehab|Harborview Preventive & Restorative Dental)",
            combined,
        )
        clinic_name = clinic_match.group(1) if clinic_match else "Our Clinic"

        schema_name = schema.__name__ if isinstance(schema, type) else str(schema.get("title", ""))

        if schema_name == "BaselineArticle" or "Write a short informative blog post" in combined:
            raw_obj: dict[str, Any] = {
                "title": f"General Overview: {topic}",
                "body": (
                    f"This baseline overview discusses {topic} in general terms without clinic "
                    "editorial rules or verified source documents. Consult a qualified clinician "
                    "for advice tailored to your health."
                ),
            }
        elif schema_name == "ArticleBrief":
            raw_obj = {
                "target_audience": "Adult clinic patients seeking practical guidance",
                "search_intent": "informational",
                "core_angle": f"Practical guidance for {topic}",
                "key_questions_to_answer": [
                    f"What everyday habits help with {topic.lower()}?",
                    "When should a patient schedule an in-person clinical evaluation?",
                ],
                "allowed_clinical_facts": [
                    {
                        "statement": (
                            f"Consistent daily routines support safer progress for {topic.lower()}."
                        ),
                        "source_chunk_id": chunk_id,
                        "evidence_quote": "Consistent daily habits support long-term comfort.",
                    }
                ],
                "clinic_differentiators": [f"{clinic_name} offers tailored preventive care."],
                "compliance_notes": ["No diagnosis, no dosage, no cure guarantees."],
            }
        elif schema_name == "ArticleOutline":
            working = f"{topic[:42]}: Patient Guide"[:60]
            raw_obj = {
                "working_title": working,
                "h1": f"{topic}: What Patients Should Know",
                "sections": [
                    {
                        "h2": "Common Everyday Factors",
                        "goal": "Explain common everyday contributors clearly.",
                        "planned_source_chunk_ids": [chunk_id],
                        "key_points": ["Daily posture and pacing matter."],
                    },
                    {
                        "h2": "Practical Daily Habits",
                        "goal": "Share practical, evidence-informed daily steps.",
                        "planned_source_chunk_ids": [chunk_id],
                        "key_points": ["Gradual, consistent routines support comfort."],
                    },
                    {
                        "h2": "When to Seek Care",
                        "goal": "Highlight warning signs and next steps.",
                        "planned_source_chunk_ids": [chunk_id],
                        "key_points": ["Seek prompt evaluation for persistent symptoms."],
                    },
                ],
                "planned_faqs": [f"How can I start safely with {topic.lower()}?"],
                "internal_link_angles": ["Schedule a clinical assessment"],
            }
        elif schema_name == "ArticleDraft":
            slug_base = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:50]
            slug_suffix = hashlib.sha256(f"{topic}:{uuid4()}".encode()).hexdigest()[:6]
            slug = f"{slug_base or 'patient-guide'}-{slug_suffix}"
            title = f"{topic[:42]}: Patient Guide"[:60]
            meta = f"Clear patient information on {topic.lower()} at {clinic_name}."[:155]
            claim_obj = {
                "statement": (
                    f"Consistent daily routines support safer progress for {topic.lower()}."
                ),
                "source_chunk_id": chunk_id,
                "evidence_quote": "Consistent daily habits support long-term comfort.",
            }
            body_one = (
                f"Everyday habits at home and work play a major role in {topic.lower()}. "
                f"At {clinic_name}, clinicians encourage gentle pacing and simple daily "
                "routines that protect comfort over time without sudden strain."
            )
            body_two = (
                "Focus on steady progress rather than forcing painful positions. "
                "Consistent daily habits such as short movement breaks or regular oral "
                "hygiene support long-term comfort between scheduled clinic visits."
            )
            body_three = (
                f"Contact {clinic_name} or a qualified clinician if symptoms worsen, "
                "persist unexpectedly, or include warning signs such as numbness, swelling, "
                "fever, or severe discomfort."
            )
            raw_obj = {
                "title": title,
                "meta_description": meta,
                "slug": slug,
                "h1": f"{topic}: Practical Patient Guide",
                "summary": f"Practical patient guidance on {topic.lower()} from {clinic_name}.",
                "sections": [
                    {
                        "h2": "Common Everyday Factors",
                        "body_markdown": body_one,
                        "claims": [],
                    },
                    {
                        "h2": "Practical Daily Habits",
                        "body_markdown": body_two,
                        "claims": [claim_obj],
                    },
                    {
                        "h2": "When to Seek Care",
                        "body_markdown": body_three,
                        "claims": [],
                    },
                ],
                "faqs": [
                    {
                        "question": f"How can I start safely with {topic.lower()}?",
                        "answer": (
                            "Begin with gentle, manageable steps and consult your clinician "
                            "for tailored advice."
                        ),
                        "source_chunk_id": chunk_id,
                    }
                ],
                "internal_links": [
                    {
                        "anchor_text": "book an evaluation",
                        "target_topic_or_path": "/appointments",
                        "rationale": "Connect readers to clinic scheduling.",
                    }
                ],
                "cta": {
                    "text": (
                        f"Schedule an appointment with {clinic_name} for personalized guidance."
                    ),
                    "action_url": "/appointments",
                },
            }
        elif schema_name == "ClaimExtractionResult":
            raw_obj = {
                "claims": [
                    {
                        "id": "c-1",
                        "section": "Practical Daily Habits",
                        "statement": (
                            f"Consistent daily routines support safer progress for {topic.lower()}."
                        ),
                        "has_statistic": False,
                        "cited_sources": [],
                    }
                ]
            }
        elif schema_name == "ClaimVerificationResult":
            raw_obj = {
                "verdicts": [
                    {
                        "claim_id": "c-1",
                        "status": "supported",
                        "evidence": (
                            "Aligned with approved clinical source chunk on gradual daily care."
                        ),
                    }
                ]
            }
        else:
            raw_obj = {
                "body": (
                    f"Consistent, gentle daily habits at {clinic_name} help support comfort "
                    "over time. Speak with a licensed clinician if symptoms persist or worsen."
                )
            }

        encoded = json.dumps(raw_obj)
        in_tokens = max(1, len(combined.split()))
        out_tokens = max(1, min(config.max_tokens, len(encoded.split())))
        return ProviderResponse(
            raw_json=encoded,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
        )


def _resolve_mode_and_providers(
    *,
    offline: bool,
    draft_provider: LLMProvider | None,
    fact_provider: LLMProvider | None,
    embedder: EmbeddingProvider | None,
    config_path: Path,
) -> tuple[str, LLMProvider, LLMProvider, EmbeddingProvider]:
    """Resolve live vs offline evaluation mode and instantiate providers."""
    if draft_provider is not None and fact_provider is not None and embedder is not None:
        mode = "offline" if offline else "custom"
        return mode, draft_provider, fact_provider, embedder

    has_openai = bool(os.environ.get("OPENAI_API_KEY", "").strip())
    has_gemini = bool(os.environ.get("GEMINI_API_KEY", "").strip())

    if offline:
        resolved_draft = draft_provider or OfflineEvalLLMProvider(
            provider_name="openai",
            model_name="gpt-4o",
        )
        resolved_fact = fact_provider or OfflineEvalLLMProvider(
            provider_name="gemini",
            model_name="gemini-2.5-flash",
        )
        resolved_emb = embedder or OfflineEvalEmbeddingProvider()
        return "offline", resolved_draft, resolved_fact, resolved_emb

    if not (has_openai and has_gemini):
        raise RuntimeError(
            "Live evaluation requires both OPENAI_API_KEY and GEMINI_API_KEY to be set, "
            "or pass --offline for deterministic offline evaluation."
        )

    from llm.providers import GeminiProvider, OpenAIProvider

    resolved_draft = draft_provider or OpenAIProvider(api_key=os.environ["OPENAI_API_KEY"])
    resolved_fact = fact_provider or GeminiProvider(api_key=os.environ["GEMINI_API_KEY"])
    resolved_emb = embedder or build_embedding_provider(config_path=config_path)
    return "live", resolved_draft, resolved_fact, resolved_emb


def _encryption_key() -> str:
    """Return `BRIDGE_ENCRYPTION_KEY` from environment or a deterministic test/eval key."""
    env_key = os.environ.get(BRIDGE_ENCRYPTION_ENV_VAR, "").strip()
    if env_key:
        return env_key
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("ascii")


def _seed_clinics_and_sources(
    session: Session,
    embedder: EmbeddingProvider,
) -> list[tuple[Clinic, list[PlanItem]]]:
    """Ensure deterministic sample clinics, approved source chunks, and plan items exist."""
    clinic_repo = ClinicRepository(session)
    plan_repo = ContentPlanRepository(session)
    item_repo = PlanItemRepository(session)
    enc_key = _encryption_key()

    results: list[tuple[Clinic, list[PlanItem]]] = []
    for tpl in _SAMPLE_TEMPLATES:
        clinic = session.scalars(select(Clinic).where(Clinic.name == tpl["name"])).first()

        if clinic is None:
            profile_input = ClinicProfileCreate(
                name=tpl["name"],
                website=tpl["website_url"],
                specialty=tpl["specialty"],
                niche=tpl["niche"],
                timezone="America/Chicago",
                services=list(tpl["services"]),
                locations=list(tpl["locations"]),
                doctors=list(tpl["doctors"]),
                tone=tpl["tone"],
                topics_to_include=list(tpl["topics_to_include"]),
                topics_and_claims_to_avoid=list(tpl["avoid_topics"]),
                common_patient_questions=list(tpl["common_patient_questions"]),
                posting_frequency="weekly",
                posting_days=["mon", "thu"],
                posting_time="09:00",
                whatsapp_number=tpl["whatsapp_number"],
                whatsapp_consent=True,
                whatsapp_consent_at=datetime.now(UTC),
                bridge_url=tpl["bridge_url"],
                bridge_secret=SecretStr(f"eval-secret-{tpl['clinic_key']}"),
            )
            created_profile = clinic_repo.create_with_profile(
                profile_input,
                encryption_key=enc_key,
            )
            clinic = clinic_repo.get_by_id(created_profile.id)
            if clinic is None:
                raise RuntimeError(f"Failed to load created clinic {created_profile.id}")

        existing_sources = (
            session.query(SourceDocument)
            .filter(
                SourceDocument.clinic_id == clinic.id,
                SourceDocument.url == tpl["source_url"],
            )
            .all()
        )
        if not existing_sources:
            doc = SourceDocument(
                clinic_id=clinic.id,
                niche=tpl["niche"],
                url=tpl["source_url"],
                title=tpl["source_title"],
                publisher=tpl["publisher"],
                license_note="CC-BY-4.0 evaluation reference text",
                approved=True,
                added_by="eval",
            )
            session.add(doc)
            session.flush()

            vec = embedder.embed_texts([tpl["source_text"]])[0]
            chunk = SourceChunk(
                document_id=doc.id,
                chunk_index=0,
                text=tpl["source_text"],
                embedding=vec,
            )
            session.add(chunk)
            session.flush()

        plans = plan_repo.list_for_clinic(clinic.id)
        plan = next((p for p in plans if p.month == "2026-12"), None)
        if plan is None:
            plan = plan_repo.create(clinic.id, month="2026-12")

        existing_items = item_repo.list_for_plan(clinic.id, plan.id)
        by_keyword = {item.primary_keyword: item for item in existing_items}
        ordered_items: list[PlanItem] = []
        for kw in tpl["keywords"]:
            item = by_keyword.get(kw)
            if item is None:
                item = item_repo.create(
                    clinic.id,
                    content_plan_id=plan.id,
                    topic=f"{tpl['niche'].title()}: {kw.title()}",
                    primary_keyword=kw,
                    secondary_keywords=[f"{kw} tips", f"{kw} guide"],
                    intent="informational",
                )
            ordered_items.append(item)

        results.append((clinic, ordered_items))

    session.flush()
    return results


def _generate_baseline_article(
    *,
    session: Session,
    clinic_id: UUID,
    keyword: str,
    draft_provider: LLMProvider,
    config_path: Path,
) -> str:
    """Generate a single-prompt baseline article with no sources and no clinic editorial rules."""
    load_models_config(config_path)
    prompt = f"Write a short informative blog post for patients about: {keyword}"
    baseline = llm_call(
        "article_drafting",
        [{"role": "user", "content": prompt}],
        BaselineArticle,
        session=session,
        clinic_id=clinic_id,
        provider_override=draft_provider,
        config_path=config_path,
    )
    return f"{baseline.title}\n\n{baseline.body}"


def _build_scorecard_dict(report: VerificationReport) -> dict[str, Any]:
    """Serialize a `VerificationReport` into a JSON/HTML-friendly scorecard dictionary."""
    sc = report.scorecard
    return {
        "decision": report.decision.value,
        "support_rate": sc.support_rate,
        "total_claims": sc.total_claims,
        "supported_claims": sc.supported_claims,
        "contradicted_claims": sc.contradicted_claims,
        "readability_score": sc.readability_score,
        "word_count": sc.word_count,
        "clinic_details_present": sc.clinic_details_present,
        "regenerated_sections": list(sc.regenerated_sections),
        "flags": list(sc.flags),
        "reject_reasons": list(sc.reject_reasons),
    }


def _render_item_html(
    *,
    item_id: str,
    clinic: Clinic,
    keyword: str,
    draft_result: DraftResult,
    baseline_text: str,
    scorecard: dict[str, Any],
    blind_assignment: BlindAssignment,
) -> str:
    """Render side-by-side HTML preview comparing pipeline article, baseline, and scorecard."""
    sections_html = "".join(
        f"<section><h3>{html.escape(sec.h2)}</h3><p>{html.escape(sec.body_markdown)}</p></section>"
        for sec in draft_result.draft.sections
    )
    pipeline_block = (
        f"<article class='card'>"
        f"<h2>Pipeline Article (Slot {html.escape(blind_assignment.pipeline_slot)})</h2>"
        f"<h3>{html.escape(draft_result.draft.title)}</h3>"
        f"{sections_html}"
        f"</article>"
    )
    baseline_block = (
        f"<article class='card'>"
        f"<h2>Single-Prompt Baseline (Slot {html.escape(blind_assignment.baseline_slot)})</h2>"
        f"<pre>{html.escape(baseline_text)}</pre>"
        f"</article>"
    )

    if blind_assignment.pipeline_slot == "A":
        comparison_grid = f"<div class='grid'>{pipeline_block}{baseline_block}</div>"
    else:
        comparison_grid = f"<div class='grid'>{baseline_block}{pipeline_block}</div>"

    scorecard_json = html.escape(json.dumps(scorecard, indent=2))
    return (
        "<!DOCTYPE html>"
        "<html lang='en'><head><meta charset='utf-8'>"
        f"<title>Eval {html.escape(item_id)} - {html.escape(clinic.name)}</title>"
        "<style>"
        "body{font-family:system-ui,sans-serif;margin:24px;background:#f8fafc;color:#0f172a;}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-top:16px;}"
        ".card{background:#fff;border:1px solid #cbd5e1;border-radius:8px;padding:16px;}"
        ".scorecard{background:#fff;border:1px solid #94a3b8;border-radius:8px;"
        "padding:16px;margin-top:16px;}"
        "pre{white-space:pre-wrap;font-family:inherit;margin:0;}"
        "</style></head><body>"
        f"<h1>Item {html.escape(item_id)}: {html.escape(keyword)}</h1>"
        f"<p><strong>Clinic:</strong> {html.escape(clinic.name)} ({html.escape(clinic.niche)}) "
        f"| <strong>Blind Label:</strong> {html.escape(blind_assignment.blind_label)}</p>"
        f"{comparison_grid}"
        "<section class='scorecard'><h2>Verification Scorecard</h2>"
        f"<pre>{scorecard_json}</pre></section>"
        "</body></html>"
    )


def _select_work_items(
    session: Session,
    clinic_plans: list[tuple[Clinic, list[PlanItem]]],
    count: int,
) -> list[tuple[Clinic, PlanItem]]:
    """Select `count` clinic/plan-item pairs, creating additional items if needed."""
    selected: list[tuple[Clinic, PlanItem]] = []
    item_repo = PlanItemRepository(session)
    plan_repo = ContentPlanRepository(session)

    round_idx = 0
    while len(selected) < count:
        progressed = False
        for clinic, items in clinic_plans:
            if len(selected) >= count:
                break
            if round_idx < len(items):
                selected.append((clinic, items[round_idx]))
                progressed = True
            else:
                plans = plan_repo.list_for_clinic(clinic.id)
                plan = plans[0]
                extra_kw = f"{clinic.niche} patient education topic {round_idx + 1}"
                extra_item = item_repo.create(
                    clinic.id,
                    content_plan_id=plan.id,
                    topic=f"{clinic.niche.title()}: {extra_kw.title()}",
                    primary_keyword=extra_kw,
                    secondary_keywords=[f"{extra_kw} tips"],
                    intent="informational",
                )
                items.append(extra_item)
                selected.append((clinic, extra_item))
                progressed = True
        round_idx += 1
        if not progressed:
            break

    session.flush()
    return selected


def run_evaluation(
    *,
    session: Session,
    count: int = 10,
    output_dir: Path | None = None,
    offline: bool = False,
    config_path: Path = Path("config/models.yaml"),
    draft_provider: LLMProvider | None = None,
    fact_provider: LLMProvider | None = None,
    embedder: EmbeddingProvider | None = None,
) -> EvalRunReport:
    """Generate articles, baselines, HTML previews, blind key, and reviewer CSV."""
    if count < 1:
        raise ValueError("Evaluation count `--n` must be at least 1.")

    mode, resolved_draft, resolved_fact, resolved_emb = _resolve_mode_and_providers(
        offline=offline,
        draft_provider=draft_provider,
        fact_provider=fact_provider,
        embedder=embedder,
        config_path=config_path,
    )

    if output_dir is None:
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        report_dir = Path("eval_reports") / f"run_{stamp}"
    else:
        report_dir = output_dir

    items_dir = report_dir / "items"
    items_dir.mkdir(parents=True, exist_ok=True)

    clinic_plans = _seed_clinics_and_sources(session, resolved_emb)
    work_items = _select_work_items(session, clinic_plans, count)
    gate_cfg = load_quality_gate_config(config_path)
    required_disclaimer = str(gate_cfg.get("required_disclaimer", ""))
    rng = random.Random(20261212)

    results: list[EvalItemResult] = []
    blind_map: dict[str, dict[str, str]] = {}

    for idx, (clinic, plan_item) in enumerate(work_items, start=1):
        item_id = f"item_{idx:03d}"
        blind_label = f"blind_{uuid4().hex[:8]}"

        draft_result = generate_article_draft(
            session,
            clinic.id,
            plan_item.id,
            embedder=resolved_emb,
            llm_provider=resolved_draft,
            config_path=config_path,
            source_k=6,
        )

        retrieved_chunks = retrieve(
            clinic.niche,
            plan_item.primary_keyword,
            k=6,
            session=session,
            clinic_id=clinic.id,
            embedder=resolved_emb,
            config_path=config_path,
        )

        adapted_draft = DraftAdapter(draft_result.draft, required_disclaimer)
        verification_report = verify_and_gate_article(
            clinic_id=clinic.id,
            post_id=draft_result.post_id,
            draft=adapted_draft,
            source_chunks=retrieved_chunks,
            session=session,
            config_path=config_path,
            draft_provider=resolved_draft,
            fact_provider=resolved_fact,
        )

        post = (
            session.query(Post)
            .filter(Post.id == draft_result.post_id, Post.clinic_id == clinic.id)
            .one()
        )

        baseline_text = _generate_baseline_article(
            session=session,
            clinic_id=clinic.id,
            keyword=plan_item.primary_keyword,
            draft_provider=resolved_draft,
            config_path=config_path,
        )

        pipeline_is_a = rng.choice([True, False])
        if pipeline_is_a:
            assignment = BlindAssignment(
                item_id=item_id,
                blind_label=blind_label,
                variant_a_source="pipeline",
                variant_b_source="baseline",
                pipeline_slot="A",
                baseline_slot="B",
            )
        else:
            assignment = BlindAssignment(
                item_id=item_id,
                blind_label=blind_label,
                variant_a_source="baseline",
                variant_b_source="pipeline",
                pipeline_slot="B",
                baseline_slot="A",
            )

        scorecard = _build_scorecard_dict(verification_report)
        html_content = _render_item_html(
            item_id=item_id,
            clinic=clinic,
            keyword=plan_item.primary_keyword,
            draft_result=draft_result,
            baseline_text=baseline_text,
            scorecard=scorecard,
            blind_assignment=assignment,
        )
        item_html_path = items_dir / f"{item_id}.html"
        item_html_path.write_text(html_content, encoding="utf-8")

        blind_map[item_id] = asdict(assignment)
        results.append(
            EvalItemResult(
                item_id=item_id,
                index=idx,
                clinic_id=str(clinic.id),
                clinic_name=clinic.name,
                niche=clinic.niche,
                keyword=plan_item.primary_keyword,
                post_id=str(post.id),
                post_status=post.status,
                pipeline_title=draft_result.draft.title,
                pipeline_html=html_content,
                baseline_text=baseline_text,
                scorecard=scorecard,
                blind_assignment=assignment,
                html_path=str(item_html_path),
            )
        )

    review_csv_path = report_dir / "review_scores.csv"
    with review_csv_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=list(REVIEW_CSV_COLUMNS))
        writer.writeheader()
        for item in results:
            writer.writerow(
                {
                    "item_id": item.item_id,
                    "blind_label": item.blind_assignment.blind_label,
                    "clinical_accuracy_1_5": "",
                    "clarity_1_5": "",
                    "local_relevance_1_5": "",
                    "safety_1_5": "",
                    "preferred_ab": "",
                    "pass_fail": "",
                    "reviewer_notes": "",
                }
            )

    blind_key_path = report_dir / "blind_key.json"
    blind_key_path.write_text(
        json.dumps({"mode": mode, "items": blind_map}, indent=2),
        encoding="utf-8",
    )

    summary_json_path = report_dir / "summary.json"
    summary_payload = {
        "mode": mode,
        "count": len(results),
        "items": [
            {
                "item_id": r.item_id,
                "clinic_id": r.clinic_id,
                "clinic_name": r.clinic_name,
                "niche": r.niche,
                "keyword": r.keyword,
                "post_id": r.post_id,
                "post_status": r.post_status,
                "pipeline_title": r.pipeline_title,
                "html_path": r.html_path,
                "scorecard": r.scorecard,
            }
            for r in results
        ],
    }
    summary_json_path.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")

    session.flush()
    return EvalRunReport(
        output_dir=report_dir,
        review_csv_path=review_csv_path,
        blind_key_path=blind_key_path,
        summary_json_path=summary_json_path,
        mode=mode,
        items=results,
    )
