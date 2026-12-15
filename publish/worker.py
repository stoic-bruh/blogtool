from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Clinic,
    Job,
    Post,
    PostStatus,
)
from app.db.repositories import (
    ALLOWED_POST_TRANSITIONS,
    ClinicRepository,
    JobRepository,
    NotificationRepository,
    PublishLogRepository,
)
from publish.publisher import (
    BridgeAuthError,
    BridgeHttpError,
    BridgeRequestError,
    FaqEntry,
    Publisher,
    PublishPayload,
    build_bridge_publisher_for_clinic,
)
from workers.registry import JobHandler, JobRegistry

PUBLISH_POST_JOB_TYPE = "publish_post"
SEND_PUBLISH_CONFIRMATION_JOB_TYPE = "send_publish_confirmation"
SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE = "send_publish_failure_alert"

PUBLISH_CONFIRMATION_NOTIFICATION = "publish_confirmation"
PUBLISH_FAILURE_ALERT_NOTIFICATION = "publish_failure_alert"

# 5 minutes, 30 minutes, 2 hours
PUBLISH_RETRY_DELAYS_SECONDS: tuple[int, ...] = (300, 1800, 7200)
MAX_PUBLISH_RETRIES = len(PUBLISH_RETRY_DELAYS_SECONDS)

MAX_VERIFY_REDIRECTS = 5
MAX_VERIFY_BYTES = 1_048_576
MAX_ERROR_MESSAGE_LENGTH = 500
MAX_SLUG_LENGTH = 80

_ALLOWED_VERIFY_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f]+")
_SAFE_CLASS_PATTERN = re.compile(r"^[a-zA-Z0-9 _-]+$")
_BLOCK_HTML_TAG_PATTERN = re.compile(r"^\s*<(?:figure|ul|ol|blockquote|p|table)\b", re.IGNORECASE)
_ANY_SAFE_HTML_TAG_PATTERN = re.compile(
    r"</?(?:figure|figcaption|img|strong|em|a|ul|ol|li|p|br|blockquote)\b",
    re.IGNORECASE,
)
_SAFE_SECTION_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "h3",
        "h4",
        "ul",
        "ol",
        "li",
        "strong",
        "em",
        "a",
        "br",
        "blockquote",
        "figure",
        "figcaption",
        "img",
    }
)
_VOID_SECTION_TAGS: frozenset[str] = frozenset({"br", "img"})

_ELIGIBLE_PUBLISH_STATUSES: frozenset[PostStatus] = frozenset(
    {PostStatus.SCHEDULED, PostStatus.PREVIEW_SENT}
)

PublisherFactory = Callable[[Session, uuid.UUID], Publisher]
NowFn = Callable[[], datetime]


class LivePageVerificationError(RuntimeError):
    """Raised when the published live page fails HTTP, title, or canonical checks."""


@dataclass(frozen=True, slots=True)
class LivePageVerificationResult:
    final_url: str
    status_code: int
    title: str
    canonical_url: str


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class _HeadMetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_head = False
        self._in_title = False
        self._title_captured = False
        self._title_parts: list[str] = []
        self.canonical_href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag == "head":
            self._in_head = True
            return
        if not self._in_head:
            return
        if lower_tag == "title" and not self._title_captured:
            self._in_title = True
            return
        if lower_tag == "link" and self.canonical_href is None:
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            rel_tokens = attr_map.get("rel", "").lower().split()
            if "canonical" in rel_tokens and attr_map.get("href"):
                self.canonical_href = attr_map["href"].strip()

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag == "title" and self._in_title:
            self._in_title = False
            self._title_captured = True
        elif lower_tag == "head":
            self._in_head = False
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_head and self._in_title:
            self._title_parts.append(data)

    @property
    def title(self) -> str:
        return _normalize_whitespace("".join(self._title_parts))


class _SafeSectionHTMLSanitizer(HTMLParser):
    """Sanitize editor-supplied HTML fragments while allowing safe figures/images."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "iframe", "object", "embed"}:
            self._skip_depth += 1
            return
        if self._skip_depth > 0 or lower not in _SAFE_SECTION_TAGS:
            return

        safe_attrs: list[str] = []
        if lower == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    cleaned = v.strip()
                    parsed = urllib.parse.urlsplit(cleaned)
                    if parsed.scheme.lower() in {"http", "https", "mailto"} or (
                        cleaned.startswith("/") and not cleaned.startswith("//")
                    ):
                        safe_attrs.append(f'href="{html.escape(cleaned, quote=True)}"')
                        if parsed.scheme.lower() in {"http", "https"}:
                            safe_attrs.append('rel="noopener noreferrer"')
        elif lower == "img":
            has_valid_src = False
            for k, v in attrs:
                name = k.lower()
                val = (v or "").strip()
                if name == "src" and val:
                    parsed = urllib.parse.urlsplit(val)
                    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
                        safe_attrs.append(f'src="{html.escape(val, quote=True)}"')
                        has_valid_src = True
                elif name == "alt":
                    safe_attrs.append(f'alt="{html.escape(val, quote=True)}"')
                elif name == "class" and _SAFE_CLASS_PATTERN.fullmatch(val):
                    safe_attrs.append(f'class="{html.escape(val, quote=True)}"')
            if not has_valid_src:
                return
        elif lower in {"figure", "figcaption"}:
            for k, v in attrs:
                val = (v or "").strip()
                if k.lower() == "class" and _SAFE_CLASS_PATTERN.fullmatch(val):
                    safe_attrs.append(f'class="{html.escape(val, quote=True)}"')

        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self._parts.append(f"<{lower}{attr_str}>")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "iframe", "object", "embed"}:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or lower not in _SAFE_SECTION_TAGS or lower in _VOID_SECTION_TAGS:
            return
        self._parts.append(f"</{lower}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(html.escape(data))

    @property
    def output(self) -> str:
        return "".join(self._parts)


def _sanitize_section_html(raw_html: str) -> str:
    sanitizer = _SafeSectionHTMLSanitizer()
    sanitizer.feed(raw_html)
    sanitizer.close()
    return sanitizer.output


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _sanitize_error_message(
    message: str,
    *,
    max_length: int = MAX_ERROR_MESSAGE_LENGTH,
) -> str:
    cleaned = _CONTROL_CHARS_PATTERN.sub(" ", message).strip()
    if len(cleaned) > max_length:
        return cleaned[:max_length]
    return cleaned


def _normalize_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((scheme, netloc, path, parsed.query, ""))


def _is_disallowed_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_verify_url(url: str, *, allow_private_hosts: bool) -> None:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_VERIFY_SCHEMES:
        raise LivePageVerificationError(
            f"Unsupported URL scheme {scheme!r} for live page verification: {url}"
        )
    hostname = parsed.hostname
    if not hostname:
        raise LivePageVerificationError(f"Live page URL missing hostname: {url}")

    if allow_private_hosts:
        return

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise LivePageVerificationError(
            f"Failed to resolve host {hostname!r} for {url}: {exc}"
        ) from exc

    if not addr_infos:
        raise LivePageVerificationError(f"No DNS records found for host {hostname!r}")

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        ip_str = str(sockaddr[0])
        if _is_disallowed_ip(ip_str):
            raise LivePageVerificationError(
                f"Refusing to fetch disallowed non-public IP {ip_str} for {url}"
            )


def verify_live_page(
    *,
    url: str,
    expected_title: str,
    expected_canonical_url: str | None = None,
    timeout_seconds: float = 15.0,
    allow_private_hosts: bool = False,
) -> LivePageVerificationResult:
    """Fetch live URL (following validated redirects), expect 200, and check title/canonical."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    current_url = url.strip()
    status_code = 0
    final_url = current_url
    raw_body = ""

    for hop in range(MAX_VERIFY_REDIRECTS + 1):
        _validate_verify_url(current_url, allow_private_hosts=allow_private_hosts)
        request = urllib.request.Request(
            current_url,
            method="GET",
            headers={"User-Agent": "ClinicBlogPublisherVerifier/1.0"},
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                status_code = int(response.status)
                final_url = str(response.geturl())
                charset = response.headers.get_content_charset() or "utf-8"
                raw_bytes = response.read(MAX_VERIFY_BYTES + 1)
                if len(raw_bytes) > MAX_VERIFY_BYTES:
                    raise LivePageVerificationError(
                        f"Live page response exceeded {MAX_VERIFY_BYTES} bytes for {final_url}"
                    )
                raw_body = raw_bytes.decode(charset, errors="replace")
                break
        except urllib.error.HTTPError as exc:
            if exc.code in _REDIRECT_STATUS_CODES:
                location = exc.headers.get("Location") if exc.headers else None
                if not location:
                    raise LivePageVerificationError(
                        f"Redirect HTTP {exc.code} missing Location header for {current_url}"
                    ) from exc
                if hop >= MAX_VERIFY_REDIRECTS:
                    raise LivePageVerificationError(
                        f"Exceeded maximum redirects ({MAX_VERIFY_REDIRECTS}) while verifying {url}"
                    ) from exc
                current_url = urllib.parse.urljoin(current_url, location.strip())
                continue
            raise LivePageVerificationError(
                f"Live page returned HTTP {exc.code} for {current_url}"
            ) from exc
        except urllib.error.URLError as exc:
            raise LivePageVerificationError(
                f"Failed to fetch live page {current_url}: {exc.reason}"
            ) from exc

    if status_code != 200:
        raise LivePageVerificationError(f"Expected HTTP 200 for {final_url}, got {status_code}")

    parser = _HeadMetadataParser()
    parser.feed(raw_body)
    parser.close()

    actual_title = parser.title
    expected_title_norm = _normalize_whitespace(expected_title)
    if not actual_title or expected_title_norm.lower() not in actual_title.lower():
        raise LivePageVerificationError(
            f"Live page title mismatch for {final_url}: "
            f"expected {expected_title_norm!r}, got {actual_title!r}"
        )

    if not parser.canonical_href:
        raise LivePageVerificationError(f"Live page missing canonical link tag at {final_url}")

    resolved_canonical = urllib.parse.urljoin(final_url, parser.canonical_href)
    target_canonical = expected_canonical_url or final_url
    if _normalize_url(resolved_canonical) != _normalize_url(target_canonical):
        raise LivePageVerificationError(
            f"Live page canonical URL mismatch for {final_url}: "
            f"expected {target_canonical!r}, got {resolved_canonical!r}"
        )

    return LivePageVerificationResult(
        final_url=final_url,
        status_code=status_code,
        title=actual_title,
        canonical_url=resolved_canonical,
    )


def _render_sections_to_html(sections: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for section in sections:
        heading = str(section.get("heading") or section.get("h2") or "").strip()
        body = str(
            section.get("body") or section.get("body_markdown") or section.get("content") or ""
        ).strip()
        if heading:
            parts.append(f"<h2>{html.escape(heading)}</h2>")
        if body:
            for paragraph in [p.strip() for p in body.split("\n\n") if p.strip()]:
                if _ANY_SAFE_HTML_TAG_PATTERN.search(paragraph):
                    sanitized = _sanitize_section_html(paragraph)
                    if not sanitized:
                        continue
                    if _BLOCK_HTML_TAG_PATTERN.match(sanitized):
                        parts.append(sanitized)
                    else:
                        parts.append(f"<p>{sanitized}</p>")
                else:
                    parts.append(f"<p>{html.escape(paragraph)}</p>")
    return "\n".join(parts)


def _validate_slug(slug: str) -> str:
    if not slug or len(slug) > MAX_SLUG_LENGTH or not _SLUG_PATTERN.fullmatch(slug):
        raise ValueError(
            f"Invalid post slug {slug!r}: must match {_SLUG_PATTERN.pattern!r} "
            f"and be at most {MAX_SLUG_LENGTH} characters"
        )
    return slug


def _build_publish_payload(
    *,
    clinic: Clinic,
    post: Post,
    published_at: datetime,
) -> PublishPayload:
    validated_slug = _validate_slug(post.slug)
    faqs = [
        FaqEntry(
            question=str(item.get("question") or "").strip(),
            answer=str(item.get("answer") or "").strip(),
        )
        for item in (post.faqs or [])
        if item.get("question") and item.get("answer")
    ]
    base_website = (clinic.website or "").rstrip("/")
    canonical_url = f"{base_website}/blog/{validated_slug}" if base_website else None

    branding: dict[str, str] | None = None
    if isinstance(clinic.profile, dict):
        raw_branding = clinic.profile.get("branding")
        if isinstance(raw_branding, dict):
            branding = {str(k): str(v) for k, v in raw_branding.items() if isinstance(v, str)}

    return PublishPayload(
        slug=validated_slug,
        title=post.title,
        meta_description=post.meta_description or "",
        body_html=_render_sections_to_html(post.sections or []),
        canonical_url=canonical_url,
        faqs=faqs,
        published_at=published_at.isoformat(),
        author_name=clinic.name,
        branding=branding,
    )


def _transition_post_status(post: Post, target: PostStatus) -> None:
    current = PostStatus(post.status)
    allowed = ALLOWED_POST_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise ValueError(f"Invalid post status transition: {current.value} -> {target.value}")
    post.status = target.value


def _default_publisher_factory(session: Session, clinic_id: uuid.UUID) -> Publisher:
    return build_bridge_publisher_for_clinic(ClinicRepository(session), clinic_id)


def enqueue_publish_post(
    job_repo: JobRepository,
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    run_at: datetime,
    retry_count: int = 0,
    version: int = 1,
) -> Job:
    if retry_count < 0:
        raise ValueError(f"retry_count must be >= 0, got {retry_count}")
    if version < 1:
        raise ValueError(f"version must be >= 1, got {version}")
    idempotency_key = (
        f"publish_post:{clinic_id}:{post_id}:v{version}:retry:{retry_count}"
        if retry_count > 0
        else f"publish_post:{clinic_id}:{post_id}:v{version}"
    )
    return job_repo.enqueue(
        clinic_id=clinic_id,
        job_type=PUBLISH_POST_JOB_TYPE,
        payload={"post_id": str(post_id), "retry_count": retry_count},
        run_at=run_at,
        idempotency_key=idempotency_key,
    )


def _handle_publish_failure(
    *,
    session: Session,
    clinic_id: uuid.UUID,
    post: Post,
    retry_count: int,
    error_message: str,
    now: datetime,
) -> None:
    publish_log_repo = PublishLogRepository(session)
    job_repo = JobRepository(session)
    safe_error = _sanitize_error_message(error_message)

    if retry_count < MAX_PUBLISH_RETRIES:
        delay_seconds = PUBLISH_RETRY_DELAYS_SECONDS[retry_count]
        next_retry = retry_count + 1
        next_run_at = now + timedelta(seconds=delay_seconds)
        publish_log_repo.create(
            clinic_id,
            post_id=post.id,
            action="publish",
            result="retry_scheduled",
            detail={
                "message": (
                    f"Attempt {retry_count + 1} failed ({safe_error}); "
                    f"retry {next_retry}/{MAX_PUBLISH_RETRIES} scheduled in {delay_seconds}s"
                ),
                "retry": next_retry,
                "delay_seconds": delay_seconds,
            },
        )
        enqueue_publish_post(
            job_repo,
            clinic_id=clinic_id,
            post_id=post.id,
            run_at=next_run_at,
            retry_count=next_retry,
            version=post.version,
        )
        return

    _transition_post_status(post, PostStatus.FAILED)
    publish_log_repo.create(
        clinic_id,
        post_id=post.id,
        action="publish",
        result="failed",
        detail={"message": f"Exhausted {MAX_PUBLISH_RETRIES} retries: {safe_error}"},
    )
    NotificationRepository(session).create(
        clinic_id,
        post_id=post.id,
        notification_type=PUBLISH_FAILURE_ALERT_NOTIFICATION,
        status="queued",
    )
    job_repo.enqueue(
        clinic_id=clinic_id,
        job_type=SEND_PUBLISH_FAILURE_ALERT_JOB_TYPE,
        payload={"post_id": str(post.id), "error": safe_error},
        run_at=now,
        idempotency_key=f"publish_failure_alert:{clinic_id}:{post.id}:v{post.version}",
    )


def make_publish_post_handler(
    *,
    publisher_factory: PublisherFactory = _default_publisher_factory,
    now_fn: NowFn = lambda: datetime.now(UTC),
    verify_timeout_seconds: float = 15.0,
    allow_private_hosts: bool = False,
) -> JobHandler:
    """Create a JobHandler for publishing a scheduled post and verifying the live page."""

    def handle_publish_post(session: Session, job: Job) -> None:
        clinic_id = job.clinic_id
        if clinic_id is None:
            raise ValueError("publish_post job missing clinic_id")
        raw_post_id = job.payload.get("post_id")
        if not isinstance(raw_post_id, str):
            raise ValueError("publish_post job payload missing string 'post_id'")
        post_id = uuid.UUID(raw_post_id)
        retry_count = int(job.payload.get("retry_count", 0))
        if retry_count < 0:
            raise ValueError(f"publish_post job retry_count must be >= 0, got {retry_count}")
        now = now_fn()

        clinic = session.execute(select(Clinic).where(Clinic.id == clinic_id)).scalar_one_or_none()
        if clinic is None:
            raise ValueError(f"Clinic {clinic_id} not found for publish_post job")

        post = session.execute(
            select(Post).where(Post.id == post_id, Post.clinic_id == clinic_id).with_for_update()
        ).scalar_one_or_none()
        if post is None:
            raise ValueError(f"Post {post_id} not found for clinic {clinic_id} in publish_post job")

        publish_log_repo = PublishLogRepository(session)

        if clinic.paused:
            publish_log_repo.create(
                clinic_id,
                post_id=post.id,
                action="publish",
                result="skipped",
                detail={"message": "Clinic is paused"},
            )
            return

        current_status = PostStatus(post.status)
        if current_status not in _ELIGIBLE_PUBLISH_STATUSES:
            publish_log_repo.create(
                clinic_id,
                post_id=post.id,
                action="publish",
                result="skipped",
                detail={
                    "message": (f"Post status is {current_status.value}; not eligible for publish")
                },
            )
            return

        payload = _build_publish_payload(clinic=clinic, post=post, published_at=now)
        try:
            publisher = publisher_factory(session, clinic_id)
            publish_result = publisher.publish(payload)
            if not publish_result.ok or not publish_result.url:
                raise RuntimeError(f"Publisher returned non-ok result for slug {post.slug!r}")
            verified = verify_live_page(
                url=publish_result.url,
                expected_title=post.title,
                expected_canonical_url=payload.canonical_url or None,
                timeout_seconds=verify_timeout_seconds,
                allow_private_hosts=allow_private_hosts,
            )
        except (
            BridgeHttpError,
            BridgeRequestError,
            BridgeAuthError,
            LivePageVerificationError,
            RuntimeError,
        ) as exc:
            _handle_publish_failure(
                session=session,
                clinic_id=clinic_id,
                post=post,
                retry_count=retry_count,
                error_message=str(exc),
                now=now,
            )
            return

        if PostStatus(post.status) == PostStatus.SCHEDULED:
            _transition_post_status(post, PostStatus.PREVIEW_SENT)
        _transition_post_status(post, PostStatus.PUBLISHING)
        post.public_url = verified.final_url
        _transition_post_status(post, PostStatus.PUBLISHED)

        publish_log_repo.create(
            clinic_id,
            post_id=post.id,
            action="publish",
            result="success",
            detail={"public_url": verified.final_url},
        )
        NotificationRepository(session).create(
            clinic_id,
            post_id=post.id,
            notification_type=PUBLISH_CONFIRMATION_NOTIFICATION,
            status="queued",
        )
        JobRepository(session).enqueue(
            clinic_id=clinic_id,
            job_type=SEND_PUBLISH_CONFIRMATION_JOB_TYPE,
            payload={"post_id": str(post.id), "public_url": verified.final_url},
            run_at=now,
            idempotency_key=f"publish_confirmation:{clinic_id}:{post.id}:v{post.version}",
        )

    return handle_publish_post


def register_publish_worker(
    registry: JobRegistry,
    *,
    publisher_factory: PublisherFactory = _default_publisher_factory,
    now_fn: NowFn = lambda: datetime.now(UTC),
    verify_timeout_seconds: float = 15.0,
    allow_private_hosts: bool = False,
) -> None:
    registry.register(
        PUBLISH_POST_JOB_TYPE,
        make_publish_post_handler(
            publisher_factory=publisher_factory,
            now_fn=now_fn,
            verify_timeout_seconds=verify_timeout_seconds,
            allow_private_hosts=allow_private_hosts,
        ),
    )
