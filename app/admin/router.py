from __future__ import annotations

import urllib.parse
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.admin.auth import (
    SESSION_COOKIE_NAME,
    AdminAuthNotConfiguredError,
    create_session_token,
    generate_csrf_token,
    get_authenticated_admin,
    verify_credentials,
    verify_csrf_token,
)
from app.admin.queries import (
    get_clinic_ai_cost_usd,
    list_all_clinics,
    list_content_plans_for_clinic,
    list_plan_items_for_clinic,
    reschedule_job_now,
)
from app.branding import BrandingError, clone_website_branding
from app.clinic_profile import ClinicProfileCreate, ClinicProfileUpdate
from app.db.models import Post, PostStatus
from app.db.repositories import (
    ClinicRepository,
    JobRepository,
    LLMUsageRepository,
    NotificationRepository,
    PlanItemRepository,
    PostRepository,
    PostVersionRepository,
    PublishLogRepository,
)
from app.db.session import create_session_factory, get_session
from publish.worker import PUBLISH_POST_JOB_TYPE, enqueue_publish_post
from scheduling.worker import (
    DRAFT_POST_JOB_TYPE,
    PLAN_MONTH_JOB_TYPE,
    VERIFY_POST_JOB_TYPE,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(prefix="/admin", tags=["admin"])

ALLOWED_MANUAL_JOB_TYPES = frozenset(
    {
        PLAN_MONTH_JOB_TYPE,
        DRAFT_POST_JOB_TYPE,
        VERIFY_POST_JOB_TYPE,
        PUBLISH_POST_JOB_TYPE,
    }
)


def get_db_session(request: Request) -> Generator[Session, None, None]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        factory = create_session_factory()
        request.app.state.session_factory = factory
    yield from get_session(factory)


SessionDep = Annotated[Session, Depends(get_db_session)]


def _require_admin(request: Request) -> str | None:
    return get_authenticated_admin(request)


def _redirect_login() -> RedirectResponse:
    return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)


def _build_profile_payload(
    form_data: dict[str, str],
    *,
    is_update: bool,
) -> dict[str, Any]:
    questions = [form_data.get(f"question_{idx}", "").strip() for idx in range(1, 6)]
    posting_days = [
        day.strip().lower() for day in form_data.get("posting_days", "").split(",") if day.strip()
    ]
    avoid_list = [
        item.strip() for item in form_data.get("avoid_list", "").split(",") if item.strip()
    ]
    posts_per_month_raw = form_data.get("posts_per_month", "").strip()
    posts_per_month = int(posts_per_month_raw) if posts_per_month_raw.isdigit() else 4
    niche = form_data.get("niche", "").strip()
    website = form_data.get("website_url", "").strip() or form_data.get("website", "").strip()
    consent = form_data.get("whatsapp_consent") in ("on", "true", "1")

    raw: dict[str, Any] = {
        "name": form_data.get("name", "").strip(),
        "website": website,
        "specialty": niche,
        "niche": niche or None,
        "whatsapp_number": form_data.get("whatsapp_number", "").strip() or None,
        "whatsapp_consent": consent,
        "whatsapp_consent_at": datetime.now(UTC) if consent else None,
        "timezone": form_data.get("timezone", "Asia/Kolkata").strip() or "Asia/Kolkata",
        "posting_frequency": f"{posts_per_month}_per_month",
        "posting_days": posting_days or ["mon", "thu"],
        "posting_time": form_data.get("posting_time", "09:00").strip() or "09:00",
        "tone": form_data.get("tone", "").strip() or "clear, empathetic, evidence-informed",
        "topics_and_claims_to_avoid": avoid_list,
        "common_patient_questions": questions,
        "bridge_url": form_data.get("bridge_url", "").strip() or None,
    }

    bridge_secret = form_data.get("bridge_secret", "").strip()
    if bridge_secret or not is_update:
        raw["bridge_secret"] = bridge_secret or None

    model_cls = ClinicProfileUpdate if is_update else ClinicProfileCreate
    allowed_fields = set(model_cls.model_fields.keys())
    return {key: value for key, value in raw.items() if key in allowed_fields}


def _next_version_number(session: Session, clinic_id: UUID, post_id: UUID) -> int:
    versions = PostVersionRepository(session).list_for_post(clinic_id, post_id)
    if not versions:
        return 1
    return max(v.version for v in versions) + 1


def _snapshot_post(post: Post) -> dict[str, Any]:
    return {
        "title": post.title,
        "slug": post.slug,
        "status": post.status,
        "sections": post.sections,
        "scorecard": post.scorecard,
    }


@router.get("", include_in_schema=False)
def admin_root() -> RedirectResponse:
    return RedirectResponse(url="/admin/clinics", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": None},
    )


@router.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> Response:
    try:
        valid = verify_credentials(username, password)
    except AdminAuthNotConfiguredError as exc:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": str(exc)},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if not valid:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Invalid username or password."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    token = create_session_token(username)
    response = RedirectResponse(url="/admin/clinics", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout")
def logout(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is not None:
        verify_csrf_token(request, csrf_token)
    response = _redirect_login()
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/clinics", response_class=HTMLResponse)
def clinics_list(
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    clinics = list_all_clinics(session)
    return templates.TemplateResponse(
        request=request,
        name="clinics_list.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "clinics": clinics,
        },
    )


@router.get("/clinics/new", response_class=HTMLResponse)
def clinic_new_form(request: Request) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    return templates.TemplateResponse(
        request=request,
        name="clinic_form.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "mode": "create",
            "clinic_id": None,
            "form": {},
            "branding": None,
            "branding_cloned": False,
            "branding_error": None,
            "error": None,
        },
    )


@router.post("/clinics/new", response_class=HTMLResponse)
async def clinic_create(
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    raw_form = await request.form()
    form_data = {str(k): str(v) for k, v in raw_form.items()}
    verify_csrf_token(request, form_data.get("csrf_token", ""))

    try:
        payload = _build_profile_payload(form_data, is_update=False)
        profile_in = ClinicProfileCreate.model_validate(payload)
        ClinicRepository(session).create_with_profile(profile_in)
        session.commit()
    except (ValidationError, ValueError) as exc:
        session.rollback()
        return templates.TemplateResponse(
            request=request,
            name="clinic_form.html",
            context={
                "admin": admin,
                "csrf_token": generate_csrf_token(request),
                "mode": "create",
                "clinic_id": None,
                "form": form_data,
                "branding": None,
                "branding_cloned": False,
                "branding_error": None,
                "error": str(exc),
            },
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    return RedirectResponse(url="/admin/clinics", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/clinics/{clinic_id}/edit", response_class=HTMLResponse)
def clinic_edit_form(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    repo = ClinicRepository(session)
    clinic = repo.get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    profile = repo.get_profile(clinic_id)
    profile_dict = profile.model_dump() if profile is not None else {}
    questions = profile_dict.get("common_patient_questions") or []
    schedule = profile_dict.get("posting_schedule") or {}
    days = schedule.get("days") or profile_dict.get("posting_days") or []

    form_defaults: dict[str, Any] = {
        "name": profile_dict.get("name") or getattr(clinic, "name", ""),
        "niche": profile_dict.get("niche") or getattr(clinic, "niche", ""),
        "city": profile_dict.get("city", ""),
        "state": profile_dict.get("state", ""),
        "country": profile_dict.get("country", ""),
        "address": profile_dict.get("address", ""),
        "phone": profile_dict.get("phone", ""),
        "website_url": profile_dict.get("website_url")
        or profile_dict.get("website")
        or getattr(clinic, "website", "")
        or "",
        "whatsapp_number": profile_dict.get("whatsapp_number", ""),
        "whatsapp_consent": bool(profile_dict.get("whatsapp_consent", False)),
        "timezone": profile_dict.get("timezone") or schedule.get("timezone") or "Asia/Kolkata",
        "posting_days": ",".join(days) if isinstance(days, list) else str(days),
        "posting_time": schedule.get("time") or profile_dict.get("posting_time") or "09:00",
        "posts_per_month": schedule.get("posts_per_month")
        or profile_dict.get("posts_per_month")
        or 4,
        "tone": profile_dict.get("tone", ""),
        "avoid_list": ",".join(profile_dict.get("avoid_list") or []),
        "bridge_url": profile_dict.get("bridge_url") or "",
    }
    for idx in range(1, 6):
        form_defaults[f"question_{idx}"] = questions[idx - 1] if len(questions) >= idx else ""

    raw_profile = clinic.profile if isinstance(clinic.profile, dict) else {}
    branding = (
        raw_profile.get("branding") if isinstance(raw_profile.get("branding"), dict) else None
    )

    return templates.TemplateResponse(
        request=request,
        name="clinic_form.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "mode": "edit",
            "clinic_id": clinic_id,
            "form": form_defaults,
            "branding": branding,
            "branding_cloned": request.query_params.get("branding_cloned") == "1",
            "branding_error": request.query_params.get("branding_error"),
            "error": None,
        },
    )


@router.post("/clinics/{clinic_id}/edit", response_class=HTMLResponse)
async def clinic_update(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    raw_form = await request.form()
    form_data = {str(k): str(v) for k, v in raw_form.items()}
    verify_csrf_token(request, form_data.get("csrf_token", ""))

    repo = ClinicRepository(session)
    clinic = repo.get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    existing_profile = clinic.profile if isinstance(clinic.profile, dict) else {}
    existing_branding = existing_profile.get("branding")

    try:
        payload = _build_profile_payload(form_data, is_update=True)
        profile_update = ClinicProfileUpdate.model_validate(payload)
        repo.update_profile(clinic_id, profile_update)
        if existing_branding is not None:
            merged_profile = dict(clinic.profile or {})
            merged_profile["branding"] = existing_branding
            clinic.profile = merged_profile
        session.commit()
    except (ValidationError, ValueError) as exc:
        session.rollback()
        raw_profile = clinic.profile if isinstance(clinic.profile, dict) else {}
        branding = (
            raw_profile.get("branding") if isinstance(raw_profile.get("branding"), dict) else None
        )
        return templates.TemplateResponse(
            request=request,
            name="clinic_form.html",
            context={
                "admin": admin,
                "csrf_token": generate_csrf_token(request),
                "mode": "edit",
                "clinic_id": clinic_id,
                "form": form_data,
                "branding": branding,
                "branding_cloned": False,
                "branding_error": None,
                "error": str(exc),
            },
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    return RedirectResponse(url="/admin/clinics", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/clinics/{clinic_id}/clone-branding")
def clinic_clone_branding(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    clinic = ClinicRepository(session).get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    website = (clinic.website or "").strip()
    if not website:
        err = urllib.parse.quote("Clinic website URL is not configured.")
        return RedirectResponse(
            url=f"/admin/clinics/{clinic_id}/edit?branding_error={err}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    cloner = getattr(request.app.state, "branding_cloner", None) or clone_website_branding
    try:
        branding = cloner(website)
    except BrandingError as exc:
        err = urllib.parse.quote(str(exc))
        return RedirectResponse(
            url=f"/admin/clinics/{clinic_id}/edit?branding_error={err}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    updated_profile = dict(clinic.profile or {})
    updated_profile["branding"] = branding
    clinic.profile = updated_profile
    session.commit()

    return RedirectResponse(
        url=f"/admin/clinics/{clinic_id}/edit?branding_cloned=1",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/clinics/{clinic_id}/pause")
def clinic_pause_toggle(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
    paused: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    repo = ClinicRepository(session)
    if repo.get_by_id(clinic_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    repo.set_paused(clinic_id, paused=(paused.lower() == "true"))
    session.commit()
    return RedirectResponse(url="/admin/clinics", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/clinics/{clinic_id}/plans", response_class=HTMLResponse)
def clinic_plans(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    clinic = ClinicRepository(session).get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    plans = list_content_plans_for_clinic(session, clinic_id)
    items = list_plan_items_for_clinic(session, clinic_id)
    items_by_plan: dict[UUID, list[Any]] = {}
    for item in items:
        items_by_plan.setdefault(item.content_plan_id, []).append(item)

    return templates.TemplateResponse(
        request=request,
        name="plan_view.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "clinic": clinic,
            "plans": plans,
            "items_by_plan": items_by_plan,
        },
    )


@router.get("/clinics/{clinic_id}/posts", response_class=HTMLResponse)
def clinic_posts(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    clinic = ClinicRepository(session).get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    posts = PostRepository(session).list_for_clinic(clinic_id)
    return templates.TemplateResponse(
        request=request,
        name="posts_list.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "clinic": clinic,
            "posts": posts,
        },
    )


@router.get("/clinics/{clinic_id}/posts/{post_id}", response_class=HTMLResponse)
def post_detail(
    clinic_id: UUID,
    post_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    clinic = ClinicRepository(session).get_by_id(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    post = PostRepository(session).get_by_id(clinic_id, post_id)
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    versions = PostVersionRepository(session).list_for_post(clinic_id, post_id)
    return templates.TemplateResponse(
        request=request,
        name="post_detail.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "clinic": clinic,
            "post": post,
            "versions": versions,
            "is_editable": post.status != PostStatus.PUBLISHED.value,
            "can_hold": post.status
            in (
                PostStatus.APPROVED.value,
                PostStatus.SCHEDULED.value,
                PostStatus.PREVIEW_SENT.value,
            ),
            "can_release": post.status
            in (PostStatus.ON_HOLD.value, PostStatus.HELD_FOR_REVIEW.value),
        },
    )


@router.post("/clinics/{clinic_id}/posts/{post_id}/edit")
async def post_edit(
    clinic_id: UUID,
    post_id: UUID,
    request: Request,
    session: SessionDep,
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()

    raw_form = await request.form()
    form_data = {str(k): str(v) for k, v in raw_form.items()}
    verify_csrf_token(request, form_data.get("csrf_token", ""))

    post_repo = PostRepository(session)
    post = post_repo.get_by_id(clinic_id, post_id)
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")
    if post.status == PostStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot edit a post after it has been published.",
        )

    new_title = form_data.get("title", "").strip()
    if new_title:
        post.title = new_title

    existing_sections = list(post.sections or [])
    updated_sections: list[dict[str, Any]] = []
    for idx, section in enumerate(existing_sections):
        sec_copy = dict(section)
        h2_key = "h2" if "h2" in sec_copy or "heading" not in sec_copy else "heading"
        body_key = (
            "body_markdown" if "body_markdown" in sec_copy or "body" not in sec_copy else "body"
        )
        if f"section_h2_{idx}" in form_data:
            sec_copy[h2_key] = form_data[f"section_h2_{idx}"].strip()
        if f"section_body_{idx}" in form_data:
            sec_copy[body_key] = form_data[f"section_body_{idx}"].strip()
        updated_sections.append(sec_copy)

    post.sections = updated_sections
    session.flush()

    version_num = _next_version_number(session, clinic_id, post_id)
    PostVersionRepository(session).create_snapshot(
        clinic_id,
        post_id=post_id,
        version=version_num,
        snapshot=_snapshot_post(post),
        reason="admin_edit",
    )
    session.commit()
    return RedirectResponse(
        url=f"/admin/clinics/{clinic_id}/posts/{post_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/clinics/{clinic_id}/posts/{post_id}/hold")
def post_hold(
    clinic_id: UUID,
    post_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    post_repo = PostRepository(session)
    post = post_repo.get_by_id(clinic_id, post_id)
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status == PostStatus.APPROVED.value:
        post_repo.transition_status(clinic_id, post_id, PostStatus.SCHEDULED)
        post_repo.transition_status(clinic_id, post_id, PostStatus.ON_HOLD)
    elif post.status in (PostStatus.SCHEDULED.value, PostStatus.PREVIEW_SENT.value):
        post_repo.transition_status(clinic_id, post_id, PostStatus.ON_HOLD)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot hold post in status {post.status}",
        )

    session.commit()
    return RedirectResponse(
        url=f"/admin/clinics/{clinic_id}/posts/{post_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/clinics/{clinic_id}/posts/{post_id}/release")
def post_release(
    clinic_id: UUID,
    post_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    post_repo = PostRepository(session)
    post = post_repo.get_by_id(clinic_id, post_id)
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status == PostStatus.ON_HOLD.value:
        post_repo.transition_status(clinic_id, post_id, PostStatus.SCHEDULED)
    elif post.status == PostStatus.HELD_FOR_REVIEW.value:
        post_repo.transition_status(clinic_id, post_id, PostStatus.APPROVED)
        post_repo.transition_status(clinic_id, post_id, PostStatus.SCHEDULED)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot release post in status {post.status}",
        )

    run_at = datetime.now(UTC)
    if post.plan_item_id is not None:
        plan_item = PlanItemRepository(session).get_by_id(clinic_id, post.plan_item_id)
        if plan_item is not None and plan_item.planned_slot is not None:
            run_at = plan_item.planned_slot
    enqueue_publish_post(
        JobRepository(session),
        clinic_id=clinic_id,
        post_id=post_id,
        run_at=run_at,
        version=post.version,
    )
    session.commit()
    return RedirectResponse(
        url=f"/admin/clinics/{clinic_id}/posts/{post_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/clinics/{clinic_id}/posts/{post_id}/regenerate")
def post_regenerate(
    clinic_id: UUID,
    post_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    post = PostRepository(session).get_by_id(clinic_id, post_id)
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    version_num = _next_version_number(session, clinic_id, post_id)
    PostVersionRepository(session).create_snapshot(
        clinic_id,
        post_id=post_id,
        version=version_num,
        snapshot=_snapshot_post(post),
        reason="admin_regenerate",
    )

    payload: dict[str, Any] = {"post_id": str(post_id)}
    if post.plan_item_id is not None:
        payload["plan_item_id"] = str(post.plan_item_id)

    JobRepository(session).enqueue(
        clinic_id=clinic_id,
        job_type=DRAFT_POST_JOB_TYPE,
        payload=payload,
        idempotency_key=f"draft_post:{clinic_id}:{post_id}:regen:{uuid4().hex}",
        run_at=datetime.now(UTC),
    )
    session.commit()
    return RedirectResponse(
        url=f"/admin/clinics/{clinic_id}/posts/{post_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/logs", response_class=HTMLResponse)
def logs_view(
    request: Request,
    session: SessionDep,
    clinic_id: UUID | None = None,
) -> Response:
    admin = _require_admin(request)
    if admin is None:
        return _redirect_login()

    clinics = list_all_clinics(session)
    cost_rows: list[dict[str, Any]] = []
    for clinic in clinics:
        cost_usd: Decimal = get_clinic_ai_cost_usd(session, clinic.id)
        cost_rows.append({"clinic": clinic, "cost_usd": cost_usd})

    selected_clinic = None
    if clinic_id is not None:
        selected_clinic = ClinicRepository(session).get_by_id(clinic_id)
    elif clinics:
        selected_clinic = clinics[0]

    publish_logs: list[Any] = []
    notifications: list[Any] = []
    jobs: list[Any] = []
    llm_usages: list[Any] = []

    if selected_clinic is not None:
        publish_logs = PublishLogRepository(session).list_for_clinic(selected_clinic.id)
        notifications = NotificationRepository(session).list_for_clinic(selected_clinic.id)
        jobs = JobRepository(session).list_for_clinic(selected_clinic.id)
        llm_usages = LLMUsageRepository(session).list_for_clinic(selected_clinic.id)

    return templates.TemplateResponse(
        request=request,
        name="logs.html",
        context={
            "admin": admin,
            "csrf_token": generate_csrf_token(request),
            "clinics": clinics,
            "selected_clinic": selected_clinic,
            "cost_rows": cost_rows,
            "publish_logs": publish_logs,
            "notifications": notifications,
            "jobs": jobs,
            "llm_usages": llm_usages,
            "allowed_job_types": sorted(ALLOWED_MANUAL_JOB_TYPES),
        },
    )


@router.post("/clinics/{clinic_id}/jobs/run-now")
def run_job_now(
    clinic_id: UUID,
    request: Request,
    session: SessionDep,
    csrf_token: str = Form(...),
    job_id: str | None = Form(default=None),
    job_type: str | None = Form(default=None),
    month: str | None = Form(default=None),
    post_id: str | None = Form(default=None),
) -> RedirectResponse:
    if _require_admin(request) is None:
        return _redirect_login()
    verify_csrf_token(request, csrf_token)

    if ClinicRepository(session).get_by_id(clinic_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clinic not found")

    now = datetime.now(UTC)
    if job_id:
        rescheduled = reschedule_job_now(session, clinic_id, UUID(job_id), now=now)
        if rescheduled is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    elif job_type:
        if job_type not in ALLOWED_MANUAL_JOB_TYPES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported job_type: {job_type}",
            )
        payload: dict[str, Any] = {}
        if month:
            payload["month"] = month.strip()
        if post_id:
            payload["post_id"] = post_id.strip()
        JobRepository(session).enqueue(
            clinic_id=clinic_id,
            job_type=job_type,
            payload=payload,
            idempotency_key=f"admin_run_now:{job_type}:{clinic_id}:{uuid4().hex}",
            run_at=now,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either job_id or job_type must be provided.",
        )

    session.commit()
    return RedirectResponse(
        url=f"/admin/logs?clinic_id={clinic_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
