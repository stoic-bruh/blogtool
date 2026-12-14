from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.router import get_db_session
from app.db.models import Clinic, Post, PostStatus
from app.db.repositories import NotificationRepository, PostRepository
from app.rate_limit import enforce_preview_rate_limit, enforce_webhook_rate_limit
from whatsapp.client import WhatsAppAPIError, WhatsAppClient, build_whatsapp_client_from_env
from whatsapp.preview import (
    PreviewTokenError,
    PreviewTokenExpiredError,
    verify_preview_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["whatsapp"])

_templates = Jinja2Templates(directory=str(Path("templates")))

PREVIEW_CSP_HEADER = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
MAX_WEBHOOK_AGE_SECONDS = 300
MAX_WEBHOOK_FUTURE_SECONDS = 60


def compute_webhook_signature(app_secret: str, raw_body: bytes) -> str:
    digest = hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(
    app_secret: str,
    raw_body: bytes,
    signature_header: str | None,
) -> bool:
    if not app_secret or not signature_header:
        return False
    expected = compute_webhook_signature(app_secret, raw_body)
    return hmac.compare_digest(signature_header, expected)


def parse_hold_payload(payload: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    parts = payload.strip().split(":")
    if len(parts) != 3 or parts[0] != "HOLD":
        return None
    try:
        return uuid.UUID(parts[1]), uuid.UUID(parts[2])
    except ValueError:
        return None


def _normalize_digits(phone: str | None) -> str:
    if not phone:
        return ""
    return re.sub(r"\D", "", phone)


def _is_timestamp_valid(message: dict[str, Any], *, now_ts: int) -> bool:
    raw_ts = message.get("timestamp")
    if raw_ts is None:
        return True
    try:
        msg_ts = int(str(raw_ts))
    except (ValueError, TypeError):
        return False
    if now_ts - msg_ts > MAX_WEBHOOK_AGE_SECONDS:
        return False
    return not msg_ts - now_ts > MAX_WEBHOOK_FUTURE_SECONDS


def _iter_messages(body: dict[str, Any]) -> Iterator[dict[str, Any]]:
    entries = body.get("entry")
    if not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            messages = value.get("messages")
            if not isinstance(messages, list):
                continue
            for msg in messages:
                if isinstance(msg, dict):
                    yield msg


def _extract_button_payload(message: dict[str, Any]) -> str | None:
    msg_type = message.get("type")
    if msg_type == "button":
        button = message.get("button")
        if isinstance(button, dict) and isinstance(button.get("payload"), str):
            return str(button["payload"])
    elif msg_type == "interactive":
        interactive = message.get("interactive")
        if isinstance(interactive, dict):
            button_reply = interactive.get("button_reply")
            if isinstance(button_reply, dict) and isinstance(button_reply.get("id"), str):
                return str(button_reply["id"])
    return None


def _get_whatsapp_client(request: Request) -> WhatsAppClient:
    client = getattr(request.app.state, "whatsapp_client", None)
    if client is not None:
        return client  # type: ignore[no-any-return]
    return build_whatsapp_client_from_env()


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def verify_whatsapp_webhook(
    hub_mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    hub_verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    hub_challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> PlainTextResponse:
    expected_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    if (
        hub_mode != "subscribe"
        or not expected_token
        or not hub_verify_token
        or not hmac.compare_digest(hub_verify_token, expected_token)
        or hub_challenge is None
    ):
        raise HTTPException(status_code=403, detail="Webhook verification failed")
    return PlainTextResponse(content=hub_challenge, status_code=200)


@router.post(
    "/webhooks/whatsapp",
    dependencies=[Depends(enforce_webhook_rate_limit)],
)
async def receive_whatsapp_webhook(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
    x_hub_signature_256: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
) -> dict[str, str]:
    app_secret = os.getenv("WHATSAPP_APP_SECRET", "")
    raw_body = await request.body()
    if not verify_webhook_signature(app_secret, raw_body, x_hub_signature_256):
        raise HTTPException(status_code=403, detail="Invalid webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if not isinstance(payload, dict):
        return {"status": "ignored"}

    now_ts = int(time.time())
    last_status = "ignored"

    for message in _iter_messages(payload):
        if not _is_timestamp_valid(message, now_ts=now_ts):
            continue

        button_payload = _extract_button_payload(message)
        if button_payload is None:
            continue

        parsed = parse_hold_payload(button_payload)
        if parsed is None:
            continue

        clinic_id, post_id = parsed
        clinic = session.execute(select(Clinic).where(Clinic.id == clinic_id)).scalar_one_or_none()
        if clinic is None or clinic.whatsapp_consent is not True:
            continue

        sender = message.get("from")
        sender_digits = _normalize_digits(sender if isinstance(sender, str) else None)
        clinic_digits = _normalize_digits(clinic.whatsapp_number)
        if not sender_digits or not clinic_digits or sender_digits != clinic_digits:
            continue

        post = session.execute(
            select(Post).where(Post.clinic_id == clinic_id, Post.id == post_id).with_for_update()
        ).scalar_one_or_none()
        if post is None:
            last_status = "not_found"
            continue

        if post.status == PostStatus.PUBLISHED.value:
            last_status = "already_published"
            continue

        if post.status == PostStatus.ON_HOLD.value:
            last_status = "on_hold"
            continue

        PostRepository(session).transition_status(clinic_id, post_id, PostStatus.ON_HOLD)
        session.commit()
        last_status = "on_hold"

        try:
            client = _get_whatsapp_client(request)
            result = client.send_text(
                to=str(sender),
                body=f'Got it — "{post.title}" has been placed on hold and will not be published.',
            )
            NotificationRepository(session).create(
                clinic_id,
                post_id=post.id,
                notification_type="hold_confirmation",
                status="sent",
                provider_message_id=result.message_id,
            )
            session.commit()
        except WhatsAppAPIError:
            logger.exception(
                "Failed to send WhatsApp HOLD confirmation for clinic=%s post=%s",
                clinic_id,
                post.id,
            )

    return {"status": last_status}


@router.get(
    "/preview/{token}",
    response_class=HTMLResponse,
    dependencies=[Depends(enforce_preview_rate_limit)],
)
def render_post_preview(
    token: str,
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> HTMLResponse:
    secret = os.getenv("PREVIEW_SIGNING_SECRET", "")
    try:
        claims = verify_preview_token(token, secret=secret)
    except PreviewTokenExpiredError as exc:
        raise HTTPException(status_code=410, detail="Preview link expired") from exc
    except PreviewTokenError as exc:
        raise HTTPException(status_code=403, detail="Invalid preview link") from exc

    post = session.execute(
        select(Post).where(
            Post.clinic_id == claims.clinic_id,
            Post.id == claims.post_id,
        )
    ).scalar_one_or_none()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")

    clinic = session.execute(
        select(Clinic).where(Clinic.id == claims.clinic_id)
    ).scalar_one_or_none()

    sections = post.sections if isinstance(post.sections, list) else []
    summary = post.summary or post.meta_description

    return _templates.TemplateResponse(
        request=request,
        name="preview.html",
        context={
            "title": post.title,
            "slug": post.slug,
            "status": post.status,
            "clinic_name": clinic.name if clinic is not None else "",
            "sections": sections,
            "summary": summary,
        },
        headers={"Content-Security-Policy": PREVIEW_CSP_HEADER},
    )
