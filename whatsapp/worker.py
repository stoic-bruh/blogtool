from __future__ import annotations

import os
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Clinic, Job, Notification, Post, PostStatus
from app.db.repositories import NotificationRepository, PostRepository
from whatsapp.client import WhatsAppClient, build_whatsapp_client_from_env
from whatsapp.preview import build_preview_url
from workers.registry import JobHandler, JobRegistry

SEND_POST_PREVIEW_JOB_TYPE = "send_post_preview"
SEND_PUBLISH_CONFIRMATION_JOB_TYPE = "send_publish_confirmation"
SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE = "send_publish_failure_alert"
SEND_ADMIN_ALERT_JOB_TYPE = "send_admin_alert"


def _resolve_client(client: WhatsAppClient | None) -> WhatsAppClient:
    return client if client is not None else build_whatsapp_client_from_env()


def _require_clinic_id(job: Job) -> uuid.UUID:
    if job.clinic_id is None:
        raise ValueError(f"Job {job.id} ({job.type}) is missing clinic_id")
    return job.clinic_id


def _has_clinic_whatsapp_consent(clinic: Clinic | None) -> bool:
    return clinic is not None and clinic.whatsapp_consent is True and bool(clinic.whatsapp_number)


def _load_clinic_and_post(
    session: Session, clinic_id: uuid.UUID, post_id: uuid.UUID
) -> tuple[Clinic | None, Post | None]:
    clinic = session.execute(select(Clinic).where(Clinic.id == clinic_id)).scalar_one_or_none()
    post = session.execute(
        select(Post).where(Post.clinic_id == clinic_id, Post.id == post_id)
    ).scalar_one_or_none()
    return clinic, post


def _notification_already_sent(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    notification_type: str,
) -> bool:
    existing = session.execute(
        select(Notification.id).where(
            Notification.clinic_id == clinic_id,
            Notification.post_id == post_id,
            Notification.type == notification_type,
            Notification.status == "sent",
        )
    ).first()
    return existing is not None


def make_send_post_preview_handler(*, client: WhatsAppClient | None = None) -> JobHandler:
    def _handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        payload = job.payload or {}
        post_id = uuid.UUID(str(payload["post_id"]))
        clinic, post = _load_clinic_and_post(session, clinic_id, post_id)
        if post is None or not _has_clinic_whatsapp_consent(clinic):
            return
        if clinic is None or not clinic.whatsapp_number:
            return
        if post.status not in {PostStatus.APPROVED.value, PostStatus.SCHEDULED.value}:
            return
        if _notification_already_sent(
            session,
            clinic_id=clinic_id,
            post_id=post.id,
            notification_type=SEND_POST_PREVIEW_JOB_TYPE,
        ):
            return

        summary = str(payload.get("summary") or post.meta_description or post.summary or post.title)
        preview_url = build_preview_url(clinic_id=clinic_id, post_id=post.id)
        hold_payload = f"HOLD:{clinic_id}:{post.id}"

        wa_client = _resolve_client(client)
        result = wa_client.send_preview(
            to=clinic.whatsapp_number,
            title=post.title,
            summary=summary,
            preview_url=preview_url,
            hold_payload=hold_payload,
        )

        PostRepository(session).transition_status(clinic_id, post.id, PostStatus.PREVIEW_SENT)

        NotificationRepository(session).create(
            clinic_id,
            post_id=post.id,
            notification_type=SEND_POST_PREVIEW_JOB_TYPE,
            status="sent",
            provider_message_id=result.message_id,
        )

    return _handle


def make_send_publish_confirmation_handler(*, client: WhatsAppClient | None = None) -> JobHandler:
    def _handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        payload = job.payload or {}
        post_id = uuid.UUID(str(payload["post_id"]))
        public_url = str(payload["public_url"])
        clinic, post = _load_clinic_and_post(session, clinic_id, post_id)
        if post is None or not _has_clinic_whatsapp_consent(clinic):
            return
        if clinic is None or not clinic.whatsapp_number:
            return
        if _notification_already_sent(
            session,
            clinic_id=clinic_id,
            post_id=post.id,
            notification_type=SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
        ):
            return

        wa_client = _resolve_client(client)
        result = wa_client.send_confirmation(
            to=clinic.whatsapp_number,
            title=post.title,
            public_url=public_url,
        )
        NotificationRepository(session).create(
            clinic_id,
            post_id=post.id,
            notification_type=SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
            status="sent",
            provider_message_id=result.message_id,
        )

    return _handle


def make_send_publish_failure_alert_handler(*, client: WhatsAppClient | None = None) -> JobHandler:
    def _handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        payload = job.payload or {}
        post_id = uuid.UUID(str(payload["post_id"]))
        error = str(payload.get("error", "Unknown publish error"))
        clinic, post = _load_clinic_and_post(session, clinic_id, post_id)
        if post is None:
            return

        wa_client = _resolve_client(client)
        notif_repo = NotificationRepository(session)

        if _has_clinic_whatsapp_consent(clinic) and (
            clinic is not None
            and clinic.whatsapp_number
            and not _notification_already_sent(
                session,
                clinic_id=clinic_id,
                post_id=post.id,
                notification_type=SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
            )
        ):
            clinic_res = wa_client.send_failure_alert(
                to=clinic.whatsapp_number,
                title=post.title,
                error=error,
            )
            notif_repo.create(
                clinic_id,
                post_id=post.id,
                notification_type=SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
                status="sent",
                provider_message_id=clinic_res.message_id,
            )

        admin_phone = os.getenv("ADMIN_WHATSAPP_PHONE", "")
        admin_notif_type = f"{SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE}:admin"
        if admin_phone and not _notification_already_sent(
            session,
            clinic_id=clinic_id,
            post_id=post.id,
            notification_type=admin_notif_type,
        ):
            admin_res = wa_client.send_failure_alert(
                to=admin_phone,
                title=post.title,
                error=error,
            )
            notif_repo.create(
                clinic_id,
                post_id=post.id,
                notification_type=admin_notif_type,
                status="sent",
                provider_message_id=admin_res.message_id,
            )

    return _handle


def make_send_admin_alert_handler(*, client: WhatsAppClient | None = None) -> JobHandler:
    def _handle(session: Session, job: Job) -> None:
        clinic_id = _require_clinic_id(job)
        payload = job.payload or {}
        post_id = uuid.UUID(str(payload["post_id"]))
        reason = str(payload.get("reason", "review_required"))
        raw_flags = payload.get("flags", [])
        flags = [str(f) for f in raw_flags] if isinstance(raw_flags, list) else []

        _, post = _load_clinic_and_post(session, clinic_id, post_id)
        if post is None:
            return

        admin_phone = os.getenv("ADMIN_WHATSAPP_PHONE", "")
        if not admin_phone:
            return
        if _notification_already_sent(
            session,
            clinic_id=clinic_id,
            post_id=post.id,
            notification_type=SEND_ADMIN_ALERT_JOB_TYPE,
        ):
            return

        wa_client = _resolve_client(client)
        res = wa_client.send_admin_alert(
            to=admin_phone,
            title=post.title,
            reason=reason,
            flags=flags,
        )
        NotificationRepository(session).create(
            clinic_id,
            post_id=post.id,
            notification_type=SEND_ADMIN_ALERT_JOB_TYPE,
            status="sent",
            provider_message_id=res.message_id,
        )

    return _handle


def register_whatsapp_workers(
    registry: JobRegistry,
    *,
    client: WhatsAppClient | None = None,
) -> None:
    registry.register(
        SEND_POST_PREVIEW_JOB_TYPE,
        make_send_post_preview_handler(client=client),
    )
    registry.register(
        SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
        make_send_publish_confirmation_handler(client=client),
    )
    registry.register(
        SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
        make_send_publish_failure_alert_handler(client=client),
    )
    registry.register(
        SEND_ADMIN_ALERT_JOB_TYPE,
        make_send_admin_alert_handler(client=client),
    )
