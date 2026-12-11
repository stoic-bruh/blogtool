from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from urllib.parse import urlparse

from sqlalchemy import and_, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.clinic_profile import (
    ClinicProfile,
    ClinicProfileCreate,
    ClinicProfileUpdate,
    decrypt_bridge_secret,
    encrypt_bridge_secret,
)
from app.db.models import (
    Clinic,
    ContentPlan,
    Job,
    JobStatus,
    LLMUsage,
    Notification,
    PlanItem,
    Post,
    PostStatus,
    PostVersion,
    PublishLog,
    SourceChunk,
    SourceDocument,
)

ALLOWED_POST_TRANSITIONS: dict[PostStatus, frozenset[PostStatus]] = {
    PostStatus.PLANNED: frozenset({PostStatus.DRAFTING, PostStatus.FAILED}),
    PostStatus.DRAFTING: frozenset({PostStatus.DRAFTED, PostStatus.FAILED}),
    PostStatus.DRAFTED: frozenset({PostStatus.CHECKING, PostStatus.FAILED}),
    PostStatus.CHECKING: frozenset(
        {PostStatus.HELD_FOR_REVIEW, PostStatus.APPROVED, PostStatus.FAILED}
    ),
    PostStatus.HELD_FOR_REVIEW: frozenset({PostStatus.APPROVED, PostStatus.FAILED}),
    PostStatus.APPROVED: frozenset(
        {PostStatus.SCHEDULED, PostStatus.PREVIEW_SENT, PostStatus.FAILED}
    ),
    PostStatus.SCHEDULED: frozenset(
        {PostStatus.PREVIEW_SENT, PostStatus.ON_HOLD, PostStatus.FAILED}
    ),
    PostStatus.PREVIEW_SENT: frozenset(
        {PostStatus.ON_HOLD, PostStatus.PUBLISHING, PostStatus.FAILED}
    ),
    PostStatus.ON_HOLD: frozenset(
        {PostStatus.APPROVED, PostStatus.SCHEDULED, PostStatus.PUBLISHING}
    ),
    PostStatus.PUBLISHING: frozenset({PostStatus.PUBLISHED, PostStatus.FAILED}),
    PostStatus.PUBLISHED: frozenset(),
    PostStatus.FAILED: frozenset({PostStatus.DRAFTING, PostStatus.CHECKING, PostStatus.APPROVED}),
}

PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES: frozenset[PostStatus] = frozenset(
    {
        PostStatus.APPROVED,
        PostStatus.SCHEDULED,
        PostStatus.PREVIEW_SENT,
        PostStatus.PUBLISHING,
        PostStatus.PUBLISHED,
    }
)

_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MONTH_PATTERN = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")


def _validate_slug(slug: str) -> str:
    if slug and not _SLUG_PATTERN.match(slug):
        raise ValueError(f"Invalid slug format: {slug!r}")
    return slug


def _validate_month(month: str) -> str:
    if not _MONTH_PATTERN.match(month):
        raise ValueError(f"Invalid month format (expected YYYY-MM): {month!r}")
    return month


def _validate_http_url(url: str, *, require_https: bool = False) -> str:
    parsed = urlparse(url)
    allowed_schemes = ("https",) if require_https else ("http", "https")
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        raise ValueError(f"Invalid URL scheme or host: {url!r}")
    return url


def _validate_non_empty(value: str, *, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")
    return value


class InvalidPostStatusTransitionError(ValueError):
    """Raised when a post state transition violates Section 5 rules."""


class ClinicNotFoundError(LookupError):
    """Raised when a clinic record is not found for the given clinic_id."""


class ClinicRepository:
    """Tenant-scoped repository for clinics."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        *,
        name: str,
        website: str,
        niche: str,
        timezone: str,
        whatsapp_number: str,
        bridge_url: str,
        bridge_secret_encrypted: str,
        whatsapp_consent: bool = False,
        whatsapp_consent_at: datetime | None = None,
        paused: bool = False,
        profile: dict[str, Any] | None = None,
    ) -> Clinic:
        validated_website = _validate_http_url(website, require_https=False)
        validated_bridge_url = _validate_http_url(bridge_url, require_https=True)
        clinic = Clinic(
            name=name,
            website=validated_website,
            niche=niche,
            timezone=timezone,
            paused=paused,
            whatsapp_number=whatsapp_number,
            whatsapp_consent=whatsapp_consent,
            whatsapp_consent_at=whatsapp_consent_at,
            bridge_url=validated_bridge_url,
            bridge_secret_encrypted=bridge_secret_encrypted,
            profile=dict(profile) if profile is not None else {},
        )
        self._session.add(clinic)
        self._session.flush()
        return clinic

    def get_by_id(self, clinic_id: uuid.UUID) -> Clinic | None:
        stmt = select(Clinic).where(Clinic.id == clinic_id)
        return self._session.scalars(stmt).first()

    def set_paused(self, clinic_id: uuid.UUID, *, paused: bool) -> Clinic | None:
        clinic = self.get_by_id(clinic_id)
        if clinic is None:
            return None
        clinic.paused = paused
        self._session.flush()
        return clinic

    def create_with_profile(
        self,
        profile_data: ClinicProfileCreate,
        *,
        encryption_key: str | None = None,
    ) -> ClinicProfile:
        validated_website = _validate_http_url(profile_data.website, require_https=False)
        validated_bridge_url = (
            _validate_http_url(profile_data.bridge_url, require_https=True)
            if profile_data.bridge_url
            else ""
        )
        encrypted_secret = profile_data.encrypt_secret(key=encryption_key) or ""
        clinic = Clinic(
            name=profile_data.name,
            website=validated_website,
            niche=profile_data.effective_niche,
            timezone=profile_data.timezone,
            paused=profile_data.paused,
            whatsapp_number=profile_data.whatsapp_number or "",
            whatsapp_consent=profile_data.whatsapp_consent,
            whatsapp_consent_at=profile_data.whatsapp_consent_at,
            bridge_url=validated_bridge_url,
            bridge_secret_encrypted=encrypted_secret,
            profile=profile_data.to_profile_payload(),
        )
        self._session.add(clinic)
        self._session.flush()
        return ClinicProfile.from_clinic_orm(clinic)

    def get_profile(self, clinic_id: uuid.UUID) -> ClinicProfile | None:
        clinic = self.get_by_id(clinic_id)
        if clinic is None:
            return None
        return ClinicProfile.from_clinic_orm(clinic)

    def update_profile(
        self,
        clinic_id: uuid.UUID,
        updates: ClinicProfileUpdate,
        *,
        encryption_key: str | None = None,
    ) -> ClinicProfile:
        clinic = self.get_by_id(clinic_id)
        if clinic is None:
            raise ClinicNotFoundError(f"Clinic {clinic_id} not found.")

        current = ClinicProfile.from_clinic_orm(clinic)
        update_dict = updates.model_dump(exclude_unset=True)

        raw_secret = update_dict.pop("bridge_secret", None)
        if raw_secret is not None:
            secret_str = raw_secret.get_secret_value()
            clinic.bridge_secret_encrypted = (
                encrypt_bridge_secret(secret_str, key=encryption_key) if secret_str else ""
            )

        merged_fields: dict[str, Any] = {
            "name": current.name,
            "website": current.website,
            "specialty": current.specialty,
            "niche": current.niche,
            "timezone": current.timezone,
            "paused": current.paused,
            "services": list(current.services),
            "locations": list(current.locations),
            "doctors": list(current.doctors),
            "tone": current.tone,
            "topics_to_include": list(current.topics_to_include),
            "topics_and_claims_to_avoid": list(current.topics_and_claims_to_avoid),
            "common_patient_questions": list(current.common_patient_questions),
            "posting_frequency": current.posting_frequency,
            "posting_days": list(current.posting_days),
            "posting_time": current.posting_time,
            "whatsapp_number": current.whatsapp_number,
            "whatsapp_consent": current.whatsapp_consent,
            "whatsapp_consent_at": current.whatsapp_consent_at,
            "notifications_enabled": current.notifications_enabled,
            "bridge_url": current.bridge_url,
        }
        merged_fields.update(update_dict)

        validated = ClinicProfileCreate(**merged_fields)
        validated_website = _validate_http_url(validated.website, require_https=False)
        validated_bridge_url = (
            _validate_http_url(validated.bridge_url, require_https=True)
            if validated.bridge_url
            else ""
        )

        clinic.name = validated.name
        clinic.website = validated_website
        clinic.niche = validated.effective_niche
        clinic.timezone = validated.timezone
        clinic.paused = validated.paused
        clinic.whatsapp_number = validated.whatsapp_number or ""
        clinic.whatsapp_consent = validated.whatsapp_consent
        clinic.whatsapp_consent_at = validated.whatsapp_consent_at
        clinic.bridge_url = validated_bridge_url
        clinic.profile = validated.to_profile_payload()

        self._session.flush()
        return ClinicProfile.from_clinic_orm(clinic)

    def get_decrypted_bridge_secret(
        self,
        clinic_id: uuid.UUID,
        *,
        encryption_key: str | None = None,
    ) -> str | None:
        clinic = self.get_by_id(clinic_id)
        if clinic is None:
            raise ClinicNotFoundError(f"Clinic {clinic_id} not found.")
        if not clinic.bridge_secret_encrypted:
            return None
        return decrypt_bridge_secret(clinic.bridge_secret_encrypted, key=encryption_key)


class SystemSourceRepository:
    """System/admin repository for shared niche-level source documents."""

    EXPECTED_EMBEDDING_DIM = 1536

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_shared_document(
        self,
        *,
        niche: str,
        url: str,
        title: str,
        publisher: str,
        license_note: str,
        added_by: str,
        approved: bool = False,
    ) -> SourceDocument:
        validated_url = _validate_http_url(url, require_https=False)
        existing = self._session.scalars(
            select(SourceDocument).where(
                SourceDocument.clinic_id.is_(None),
                SourceDocument.niche == niche,
                SourceDocument.url == validated_url,
            )
        ).first()
        if existing is not None:
            raise ValueError(
                f"Shared source document already exists for "
                f"niche={niche!r} and url={validated_url!r}"
            )
        doc = SourceDocument(
            clinic_id=None,
            niche=niche,
            url=validated_url,
            title=title,
            publisher=publisher,
            license_note=license_note,
            approved=approved,
            added_by=added_by,
        )
        self._session.add(doc)
        self._session.flush()
        return doc

    def add_shared_chunk(
        self,
        document_id: uuid.UUID,
        *,
        chunk_index: int,
        text: str,
        embedding: list[float],
    ) -> SourceChunk:
        if len(embedding) != self.EXPECTED_EMBEDDING_DIM:
            raise ValueError(
                f"Expected embedding of dimension {self.EXPECTED_EMBEDDING_DIM}, "
                f"got {len(embedding)}"
            )
        document = self._session.get(SourceDocument, document_id)
        if document is None:
            raise ValueError(f"SourceDocument {document_id} not found")
        if document.clinic_id is not None:
            raise ValueError(
                f"SourceDocument {document_id} is tenant-scoped, not a shared document"
            )
        chunk = SourceChunk(
            document_id=document_id,
            chunk_index=chunk_index,
            text=text,
            embedding=embedding,
        )
        self._session.add(chunk)
        self._session.flush()
        return chunk

    def approve_document(self, document_id: uuid.UUID) -> SourceDocument:
        document = self._session.get(SourceDocument, document_id)
        if document is None:
            raise ValueError(f"SourceDocument {document_id} not found")
        document.approved = True
        self._session.flush()
        return document

    def retrieve_approved_chunks(
        self,
        niche: str,
        query_embedding: list[float],
        k: int,
        *,
        clinic_id: uuid.UUID | None = None,
    ) -> list[tuple[SourceChunk, SourceDocument, float]]:
        if k <= 0:
            return []
        if len(query_embedding) != self.EXPECTED_EMBEDDING_DIM:
            raise ValueError(
                f"Expected query embedding of dimension {self.EXPECTED_EMBEDDING_DIM}, "
                f"got {len(query_embedding)}"
            )
        scope_filter = (
            SourceDocument.clinic_id.is_(None)
            if clinic_id is None
            else or_(
                SourceDocument.clinic_id.is_(None),
                SourceDocument.clinic_id == clinic_id,
            )
        )
        distance_expr = SourceChunk.embedding.cosine_distance(query_embedding).label("distance")
        stmt = (
            select(SourceChunk, SourceDocument, distance_expr)
            .join(SourceDocument, SourceChunk.document_id == SourceDocument.id)
            .where(
                SourceDocument.approved.is_(True),
                SourceDocument.niche == niche,
                scope_filter,
            )
            .order_by(distance_expr.asc(), SourceChunk.chunk_index.asc())
            .limit(k)
        )
        rows = self._session.execute(stmt).all()
        return [
            (
                cast(SourceChunk, chunk),
                cast(SourceDocument, document),
                float(cast(Any, distance)),
            )
            for chunk, document, distance in rows
        ]


class SourceRepository:
    """Tenant-scoped access to clinic source documents, shared niche docs, and chunks."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _require_clinic(self, clinic_id: uuid.UUID) -> Clinic:
        clinic = self._session.scalars(select(Clinic).where(Clinic.id == clinic_id)).first()
        if clinic is None:
            raise LookupError(f"Clinic not found: {clinic_id}")
        return clinic

    def create_document(
        self,
        clinic_id: uuid.UUID,
        *,
        url: str,
        title: str,
        publisher: str,
        license_note: str,
        added_by: str,
        approved: bool = False,
    ) -> SourceDocument:
        clinic = self._require_clinic(clinic_id)
        validated_url = _validate_http_url(url, require_https=False)
        doc = SourceDocument(
            clinic_id=clinic_id,
            niche=clinic.niche,
            url=validated_url,
            title=title,
            publisher=publisher,
            license_note=license_note,
            approved=approved,
            added_by=added_by,
        )
        self._session.add(doc)
        self._session.flush()
        return doc

    def list_approved_documents(self, clinic_id: uuid.UUID) -> list[SourceDocument]:
        clinic = self._require_clinic(clinic_id)
        scope_filter = or_(
            and_(SourceDocument.clinic_id.is_(None), SourceDocument.niche == clinic.niche),
            SourceDocument.clinic_id == clinic_id,
        )
        stmt = (
            select(SourceDocument)
            .where(and_(scope_filter, SourceDocument.approved.is_(True)))
            .order_by(SourceDocument.created_at.asc())
        )
        return list(self._session.scalars(stmt).all())

    def add_chunk(
        self,
        clinic_id: uuid.UUID,
        *,
        document_id: uuid.UUID,
        chunk_index: int,
        text: str,
        embedding: list[float] | None = None,
    ) -> SourceChunk:
        self._require_clinic(clinic_id)
        doc_stmt = select(SourceDocument).where(
            and_(
                SourceDocument.id == document_id,
                SourceDocument.clinic_id == clinic_id,
            )
        )
        doc = self._session.scalars(doc_stmt).first()
        if doc is None:
            raise LookupError(
                f"Clinic source document {document_id} not found for clinic {clinic_id}"
            )

        chunk = SourceChunk(
            document_id=document_id,
            chunk_index=chunk_index,
            text=text,
            embedding=embedding,
        )
        self._session.add(chunk)
        self._session.flush()
        return chunk

    def list_chunks_for_document(
        self, clinic_id: uuid.UUID, document_id: uuid.UUID
    ) -> list[SourceChunk]:
        clinic = self._require_clinic(clinic_id)
        stmt = (
            select(SourceChunk)
            .join(SourceDocument, SourceChunk.document_id == SourceDocument.id)
            .where(
                and_(
                    SourceChunk.document_id == document_id,
                    or_(
                        and_(
                            SourceDocument.clinic_id.is_(None),
                            SourceDocument.niche == clinic.niche,
                        ),
                        SourceDocument.clinic_id == clinic_id,
                    ),
                )
            )
            .order_by(SourceChunk.chunk_index.asc())
        )
        return list(self._session.scalars(stmt).all())


class ContentPlanRepository:
    """Tenant-scoped repository for monthly content plans."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        clinic_id: uuid.UUID,
        *,
        month: str,
        status: str = "draft",
    ) -> ContentPlan:
        validated_month = _validate_month(month)
        plan = ContentPlan(clinic_id=clinic_id, month=validated_month, status=status)
        self._session.add(plan)
        self._session.flush()
        return plan

    def get_by_id(self, clinic_id: uuid.UUID, plan_id: uuid.UUID) -> ContentPlan | None:
        stmt = select(ContentPlan).where(
            and_(ContentPlan.id == plan_id, ContentPlan.clinic_id == clinic_id)
        )
        return self._session.scalars(stmt).first()

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[ContentPlan]:
        stmt = (
            select(ContentPlan)
            .where(ContentPlan.clinic_id == clinic_id)
            .order_by(ContentPlan.month.desc())
        )
        return list(self._session.scalars(stmt).all())


class PlanItemRepository:
    """Tenant-scoped repository for content plan items."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        clinic_id: uuid.UUID,
        *,
        content_plan_id: uuid.UUID,
        topic: str,
        primary_keyword: str,
        secondary_keywords: list[str] | None = None,
        intent: str = "informational",
        reasoning: str = "",
        planned_slot: datetime | None = None,
        status: str = "planned",
    ) -> PlanItem:
        plan = self._session.scalars(
            select(ContentPlan).where(
                and_(ContentPlan.id == content_plan_id, ContentPlan.clinic_id == clinic_id)
            )
        ).first()
        if plan is None:
            raise LookupError(f"Content plan {content_plan_id} not found for clinic {clinic_id}")

        item = PlanItem(
            content_plan_id=content_plan_id,
            clinic_id=clinic_id,
            topic=topic,
            primary_keyword=primary_keyword,
            secondary_keywords=list(secondary_keywords) if secondary_keywords is not None else [],
            intent=intent,
            reasoning=reasoning,
            planned_slot=planned_slot,
            status=status,
        )
        self._session.add(item)
        self._session.flush()
        return item

    def get_by_id(self, clinic_id: uuid.UUID, item_id: uuid.UUID) -> PlanItem | None:
        stmt = select(PlanItem).where(and_(PlanItem.id == item_id, PlanItem.clinic_id == clinic_id))
        return self._session.scalars(stmt).first()

    def list_for_plan(self, clinic_id: uuid.UUID, content_plan_id: uuid.UUID) -> list[PlanItem]:
        stmt = (
            select(PlanItem)
            .where(
                and_(
                    PlanItem.clinic_id == clinic_id,
                    PlanItem.content_plan_id == content_plan_id,
                )
            )
            .order_by(PlanItem.created_at.asc())
        )
        return list(self._session.scalars(stmt).all())


class PostRepository:
    """Tenant-scoped repository for posts and Section 5 status transitions."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        clinic_id: uuid.UUID,
        *,
        plan_item_id: uuid.UUID | None = None,
        title: str = "",
        slug: str = "",
        meta_description: str = "",
        h1: str = "",
        summary: str = "",
        sections: list[dict[str, Any]] | None = None,
        faqs: list[dict[str, Any]] | None = None,
        internal_links: list[dict[str, Any]] | None = None,
        cta: dict[str, Any] | None = None,
        claims: list[dict[str, Any]] | None = None,
        scorecard: dict[str, Any] | None = None,
        public_url: str | None = None,
        status: PostStatus = PostStatus.PLANNED,
    ) -> Post:
        validated_slug = _validate_slug(slug)
        if plan_item_id is not None:
            plan_item = self._session.scalars(
                select(PlanItem).where(
                    and_(PlanItem.id == plan_item_id, PlanItem.clinic_id == clinic_id)
                )
            ).first()
            if plan_item is None:
                raise LookupError(f"Plan item {plan_item_id} not found for clinic {clinic_id}")

        post = Post(
            clinic_id=clinic_id,
            plan_item_id=plan_item_id,
            status=status.value,
            version=1,
            title=title,
            slug=validated_slug,
            meta_description=meta_description,
            h1=h1,
            summary=summary,
            sections=list(sections) if sections is not None else [],
            faqs=list(faqs) if faqs is not None else [],
            internal_links=list(internal_links) if internal_links is not None else [],
            cta=dict(cta) if cta is not None else {},
            claims=list(claims) if claims is not None else [],
            scorecard=dict(scorecard) if scorecard is not None else {},
            public_url=public_url,
        )
        self._session.add(post)
        self._session.flush()
        return post

    def get_by_id(self, clinic_id: uuid.UUID, post_id: uuid.UUID) -> Post | None:
        stmt = select(Post).where(and_(Post.id == post_id, Post.clinic_id == clinic_id))
        return self._session.scalars(stmt).first()

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[Post]:
        stmt = select(Post).where(Post.clinic_id == clinic_id).order_by(Post.created_at.desc())
        return list(self._session.scalars(stmt).all())

    def transition_status(
        self,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
        new_status: PostStatus,
    ) -> Post:
        stmt = (
            select(Post)
            .where(and_(Post.id == post_id, Post.clinic_id == clinic_id))
            .with_for_update()
        )
        post = self._session.scalars(stmt).first()
        if post is None:
            raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")

        current = PostStatus(post.status)
        if current == new_status:
            return post

        allowed = ALLOWED_POST_TRANSITIONS.get(current, frozenset())
        if new_status not in allowed:
            raise InvalidPostStatusTransitionError(
                f"Cannot transition post {post_id} from '{current.value}' to '{new_status.value}'."
            )

        post.status = new_status.value
        self._session.flush()
        return post

    def assert_can_preview_or_publish(
        self,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
        *,
        action: str,
    ) -> Post:
        post = self.get_by_id(clinic_id, post_id)
        if post is None:
            raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")

        current = PostStatus(post.status)
        if current == PostStatus.ON_HOLD:
            raise InvalidPostStatusTransitionError(
                f"Post {post_id} is on_hold and cannot {action} until an admin releases it."
            )
        if current not in PREVIEW_OR_PUBLISH_ELIGIBLE_STATUSES:
            raise InvalidPostStatusTransitionError(
                f"Post {post_id} in status '{current.value}' is not eligible to {action}."
            )
        return post

    def has_embeddings(self, clinic_id: uuid.UUID) -> bool:
        stmt = (
            select(Post.id).where(Post.clinic_id == clinic_id, Post.embedding.is_not(None)).limit(1)
        )
        return self._session.scalars(stmt).first() is not None

    def set_embedding(
        self,
        clinic_id: uuid.UUID,
        post_id: uuid.UUID,
        embedding: list[float],
    ) -> Post:
        post = self.get_by_id(clinic_id, post_id)
        if post is None:
            raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")
        post.embedding = embedding
        self._session.flush()
        return post

    def find_similar_posts(
        self,
        clinic_id: uuid.UUID,
        query_embedding: list[float],
        *,
        min_similarity: float,
        limit: int = 5,
    ) -> list[tuple[Post, float]]:
        similarity_expr = (1.0 - Post.embedding.cosine_distance(query_embedding)).label(
            "similarity"
        )
        stmt = (
            select(Post, similarity_expr)
            .where(
                Post.clinic_id == clinic_id,
                Post.embedding.is_not(None),
                similarity_expr >= min_similarity,
            )
            .order_by(Post.embedding.cosine_distance(query_embedding).asc())
            .limit(limit)
        )
        rows = self._session.execute(stmt).all()
        return [(cast(Post, post), float(cast(Any, sim))) for post, sim in rows]


class PostVersionRepository:
    """Tenant-scoped repository for post version snapshots."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_snapshot(
        self,
        clinic_id: uuid.UUID,
        *,
        post_id: uuid.UUID,
        version: int,
        snapshot: dict[str, Any],
        reason: str,
    ) -> PostVersion:
        post = self._session.scalars(
            select(Post).where(and_(Post.id == post_id, Post.clinic_id == clinic_id))
        ).first()
        if post is None:
            raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")

        entry = PostVersion(
            clinic_id=clinic_id,
            post_id=post_id,
            version=version,
            snapshot=dict(snapshot),
            reason=reason,
        )
        self._session.add(entry)
        self._session.flush()
        return entry

    def list_for_post(self, clinic_id: uuid.UUID, post_id: uuid.UUID) -> list[PostVersion]:
        stmt = (
            select(PostVersion)
            .where(and_(PostVersion.clinic_id == clinic_id, PostVersion.post_id == post_id))
            .order_by(PostVersion.version.asc())
        )
        return list(self._session.scalars(stmt).all())


class JobRepository:
    """Tenant-scoped repository for clinic jobs in the Postgres queue."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def enqueue(
        self,
        clinic_id: uuid.UUID,
        *,
        job_type: str,
        payload: dict[str, Any],
        run_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        validated_type = _validate_non_empty(job_type, field_name="job_type")
        scheduled_at = run_at if run_at is not None else datetime.now(UTC)

        if idempotency_key is None:
            job = Job(
                clinic_id=clinic_id,
                type=validated_type,
                payload=dict(payload),
                run_at=scheduled_at,
                status=JobStatus.QUEUED.value,
                attempts=0,
                idempotency_key=None,
            )
            self._session.add(job)
            self._session.flush()
            return job

        validated_key = _validate_non_empty(idempotency_key, field_name="idempotency_key")
        self._session.flush()
        insert_stmt = (
            pg_insert(Job)
            .values(
                id=uuid.uuid4(),
                clinic_id=clinic_id,
                type=validated_type,
                payload=dict(payload),
                run_at=scheduled_at,
                status=JobStatus.QUEUED.value,
                attempts=0,
                idempotency_key=validated_key,
            )
            .on_conflict_do_nothing(
                index_elements=[Job.clinic_id, Job.idempotency_key],
                index_where=text("clinic_id IS NOT NULL AND idempotency_key IS NOT NULL"),
            )
        )
        self._session.execute(insert_stmt)

        select_stmt = select(Job).where(
            and_(
                Job.clinic_id == clinic_id,
                Job.idempotency_key == validated_key,
            )
        )
        existing_job = self._session.scalars(select_stmt).first()
        if existing_job is None:
            raise RuntimeError(
                f"Failed to enqueue or fetch job for clinic {clinic_id} "
                f"with idempotency_key {validated_key!r}."
            )
        return existing_job

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[Job]:
        stmt = select(Job).where(Job.clinic_id == clinic_id).order_by(Job.created_at.desc())
        return list(self._session.scalars(stmt).all())

    def get_by_id_for_clinic(self, clinic_id: uuid.UUID, job_id: uuid.UUID) -> Job | None:
        stmt = select(Job).where(and_(Job.id == job_id, Job.clinic_id == clinic_id))
        return self._session.scalars(stmt).first()


class SystemJobRepository:
    """System-level repository for jobs without a clinic_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def enqueue(
        self,
        *,
        job_type: str,
        payload: dict[str, Any],
        run_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Job:
        validated_type = _validate_non_empty(job_type, field_name="job_type")
        scheduled_at = run_at if run_at is not None else datetime.now(UTC)

        if idempotency_key is None:
            job = Job(
                clinic_id=None,
                type=validated_type,
                payload=dict(payload),
                run_at=scheduled_at,
                status=JobStatus.QUEUED.value,
                attempts=0,
                idempotency_key=None,
            )
            self._session.add(job)
            self._session.flush()
            return job

        validated_key = _validate_non_empty(idempotency_key, field_name="idempotency_key")
        self._session.flush()
        insert_stmt = (
            pg_insert(Job)
            .values(
                id=uuid.uuid4(),
                clinic_id=None,
                type=validated_type,
                payload=dict(payload),
                run_at=scheduled_at,
                status=JobStatus.QUEUED.value,
                attempts=0,
                idempotency_key=validated_key,
            )
            .on_conflict_do_nothing(
                index_elements=[Job.idempotency_key],
                index_where=text("clinic_id IS NULL AND idempotency_key IS NOT NULL"),
            )
        )
        self._session.execute(insert_stmt)

        select_stmt = select(Job).where(
            and_(
                Job.clinic_id.is_(None),
                Job.idempotency_key == validated_key,
            )
        )
        existing_job = self._session.scalars(select_stmt).first()
        if existing_job is None:
            raise RuntimeError(
                f"Failed to enqueue or fetch system job with idempotency_key {validated_key!r}."
            )
        return existing_job

    def get_by_id(self, job_id: uuid.UUID) -> Job | None:
        stmt = select(Job).where(and_(Job.id == job_id, Job.clinic_id.is_(None)))
        return self._session.scalars(stmt).first()


class NotificationRepository:
    """Tenant-scoped repository for outbound notifications."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        clinic_id: uuid.UUID,
        *,
        post_id: uuid.UUID | None,
        notification_type: str,
        status: str = "queued",
        provider_message_id: str | None = None,
    ) -> Notification:
        if post_id is not None:
            post = self._session.scalars(
                select(Post).where(and_(Post.id == post_id, Post.clinic_id == clinic_id))
            ).first()
            if post is None:
                raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")

        notif = Notification(
            clinic_id=clinic_id,
            post_id=post_id,
            type=notification_type,
            status=status,
            provider_message_id=provider_message_id,
        )
        self._session.add(notif)
        self._session.flush()
        return notif

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[Notification]:
        stmt = (
            select(Notification)
            .where(Notification.clinic_id == clinic_id)
            .order_by(Notification.created_at.desc())
        )
        return list(self._session.scalars(stmt).all())


class PublishLogRepository:
    """Tenant-scoped repository for publish and verification logs."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        clinic_id: uuid.UUID,
        *,
        post_id: uuid.UUID,
        action: str,
        result: str,
        detail: dict[str, Any] | None = None,
    ) -> PublishLog:
        post = self._session.scalars(
            select(Post).where(and_(Post.id == post_id, Post.clinic_id == clinic_id))
        ).first()
        if post is None:
            raise LookupError(f"Post {post_id} not found for clinic {clinic_id}")

        log = PublishLog(
            clinic_id=clinic_id,
            post_id=post_id,
            action=action,
            result=result,
            detail=dict(detail) if detail is not None else {},
        )
        self._session.add(log)
        self._session.flush()
        return log

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[PublishLog]:
        stmt = (
            select(PublishLog)
            .where(PublishLog.clinic_id == clinic_id)
            .order_by(PublishLog.created_at.desc())
        )
        return list(self._session.scalars(stmt).all())


class LLMUsageRepository:
    """Tenant-scoped repository for LLM usage and cost records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(
        self,
        clinic_id: uuid.UUID,
        *,
        task: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost: Decimal | str | int,
    ) -> LLMUsage:
        usage = LLMUsage(
            clinic_id=clinic_id,
            task=task,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=Decimal(str(cost)),
        )
        self._session.add(usage)
        self._session.flush()
        return usage

    def list_for_clinic(self, clinic_id: uuid.UUID) -> list[LLMUsage]:
        stmt = (
            select(LLMUsage)
            .where(LLMUsage.clinic_id == clinic_id)
            .order_by(LLMUsage.created_at.desc())
        )
        return list(self._session.scalars(stmt).all())
