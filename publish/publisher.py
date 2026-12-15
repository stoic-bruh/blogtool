"""Publisher protocol and HMAC-signed bridge client for clinic blogs."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from app.clinic_profile import decrypt_bridge_secret

DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_PAYLOAD_BYTES = 1_048_576


class BridgeRequestError(Exception):
    """Base error for bridge communication failures."""


class BridgeAuthError(BridgeRequestError):
    """Raised when the bridge rejects authentication or request headers."""


class BridgeHttpError(BridgeRequestError):
    """Raised when the bridge returns an unexpected HTTP status or payload."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {message}")


@dataclass(frozen=True)
class FaqEntry:
    """Question and answer pair for FAQPage structured data."""

    question: str
    answer: str


@dataclass(frozen=True)
class PublishPayload:
    """Payload sent to publish or update a blog article on a clinic site."""

    slug: str
    title: str
    meta_description: str
    body_html: str
    canonical_url: str | None = None
    faqs: list[FaqEntry] = field(default_factory=list)
    published_at: str | None = None
    author_name: str | None = None
    branding: dict[str, str] | None = None


@dataclass(frozen=True)
class PublishResult:
    """Result returned after publishing or updating an article."""

    slug: str
    url: str
    action: str
    ok: bool = True


@dataclass(frozen=True)
class UnpublishResult:
    """Result returned after unpublishing an article."""

    slug: str
    removed: bool
    ok: bool = True


@dataclass(frozen=True)
class VerifyResult:
    """Result returned when verifying a published article."""

    slug: str
    url: str
    exists: bool
    status_code: int | None = None


class ClinicBridgeRecord(Protocol):
    """Protocol for a clinic record carrying bridge URL and encrypted secret."""

    @property
    def bridge_url(self) -> str | None: ...

    @property
    def bridge_secret_encrypted(self) -> str | None: ...


class ClinicReader(Protocol):
    """Minimal protocol for reading a clinic record by ID."""

    def get_by_id(self, clinic_id: UUID) -> ClinicBridgeRecord | None:
        """Return clinic record for clinic_id if it exists."""
        ...


class Publisher(Protocol):
    """Interface for publishing, updating, unpublishing, and verifying posts."""

    def publish(self, payload: PublishPayload) -> PublishResult:
        """Publish a new article."""
        ...

    def update(self, payload: PublishPayload) -> PublishResult:
        """Update an existing published article."""
        ...

    def unpublish(self, slug: str) -> UnpublishResult:
        """Remove a published article and update index/sitemap."""
        ...

    def verify(self, slug: str) -> VerifyResult:
        """Verify that a published article is live."""
        ...


def build_canonical_signing_message(
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    raw_body: bytes,
) -> bytes:
    """Build canonical HMAC message: METHOD\\nPATH\\nTIMESTAMP\\nNONCE\\n + raw_body."""
    normalized_path = path if path else "/"
    prefix = f"{method.upper()}\n{normalized_path}\n{timestamp}\n{nonce}\n".encode()
    return prefix + raw_body


def sign_payload(
    secret: str,
    raw_body: bytes,
    *,
    method: str = "POST",
    path: str = "/",
    timestamp: str = "",
    nonce: str = "",
) -> str:
    """Compute hex-encoded HMAC-SHA256 over canonical request metadata + raw body."""
    message = build_canonical_signing_message(method, path, timestamp, nonce, raw_body)
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


class BridgePublisher:
    """HTTP client that signs JSON requests with HMAC-SHA256 for bridge.php."""

    def __init__(
        self,
        bridge_url: str,
        bridge_secret: str,
        clinic_id: UUID | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        cleaned_url = bridge_url.strip()
        if not cleaned_url:
            raise ValueError("bridge_url must not be empty")
        parsed = urllib.parse.urlparse(cleaned_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError("bridge_url must use http or https scheme and include a host")
        if not bridge_secret:
            raise ValueError("bridge_secret must not be empty")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive finite number")
        self.bridge_url = cleaned_url
        self._bridge_path = parsed.path or "/"
        self._bridge_secret = bridge_secret
        self.clinic_id = clinic_id
        self.timeout_seconds = float(timeout_seconds)

    def publish(self, payload: PublishPayload) -> PublishResult:
        """Publish a new article via the clinic bridge."""
        data = self._send_action("publish", self._serialize_payload(payload))
        return PublishResult(
            slug=str(data.get("slug", payload.slug)),
            url=str(data.get("url", "")),
            action=str(data.get("action", "publish")),
            ok=bool(data.get("ok", True)),
        )

    def update(self, payload: PublishPayload) -> PublishResult:
        """Update an existing article via the clinic bridge."""
        data = self._send_action("update", self._serialize_payload(payload))
        return PublishResult(
            slug=str(data.get("slug", payload.slug)),
            url=str(data.get("url", "")),
            action=str(data.get("action", "update")),
            ok=bool(data.get("ok", True)),
        )

    def unpublish(self, slug: str) -> UnpublishResult:
        """Unpublish an article and remove it from index and sitemap."""
        data = self._send_action("unpublish", {"slug": slug})
        return UnpublishResult(
            slug=str(data.get("slug", slug)),
            removed=bool(data.get("removed", True)),
            ok=bool(data.get("ok", True)),
        )

    def verify(self, slug: str) -> VerifyResult:
        """Verify an article page exists via the bridge."""
        data = self._send_action("verify", {"slug": slug})
        raw_status = data.get("status_code")
        status_code = int(raw_status) if isinstance(raw_status, int) else None
        return VerifyResult(
            slug=str(data.get("slug", slug)),
            url=str(data.get("url", "")),
            exists=bool(data.get("exists", False)),
            status_code=status_code,
        )

    def _serialize_payload(self, payload: PublishPayload) -> dict[str, object]:
        serialized: dict[str, object] = {
            "slug": payload.slug,
            "title": payload.title,
            "meta_description": payload.meta_description,
            "body_html": payload.body_html,
            "faqs": [{"question": faq.question, "answer": faq.answer} for faq in payload.faqs],
        }
        if payload.canonical_url is not None:
            serialized["canonical_url"] = payload.canonical_url
        if payload.published_at is not None:
            serialized["published_at"] = payload.published_at
        if payload.author_name is not None:
            serialized["author_name"] = payload.author_name
        if payload.branding is not None:
            serialized["branding"] = payload.branding
        return serialized

    def _send_action(self, action: str, body_fields: dict[str, object]) -> dict[str, object]:
        envelope: dict[str, object] = {"action": action, **body_fields}
        if self.clinic_id is not None:
            envelope["clinic_id"] = str(self.clinic_id)

        raw_body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
        if len(raw_body) > MAX_PAYLOAD_BYTES:
            raise BridgeRequestError(
                f"Request payload exceeds maximum size of {MAX_PAYLOAD_BYTES} bytes"
            )

        method = "POST"
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        signature = sign_payload(
            self._bridge_secret,
            raw_body,
            method=method,
            path=self._bridge_path,
            timestamp=timestamp,
            nonce=nonce,
        )

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Signature": signature,
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
        }
        req = urllib.request.Request(
            self.bridge_url,
            data=raw_body,
            headers=headers,
            method=method,
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                status_code = resp.getcode()
                response_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code in (401, 403):
                raise BridgeAuthError(f"Bridge rejected request ({exc.code}): {detail}") from exc
            raise BridgeHttpError(exc.code, detail) from exc
        except urllib.error.URLError as exc:
            raise BridgeRequestError(f"Bridge connection failed: {exc.reason}") from exc

        if status_code < 200 or status_code >= 300:
            raise BridgeHttpError(status_code, response_bytes.decode("utf-8", errors="replace"))

        try:
            parsed = json.loads(response_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BridgeHttpError(status_code, "Bridge returned invalid JSON response") from exc

        if not isinstance(parsed, dict):
            raise BridgeHttpError(status_code, "Bridge response JSON must be an object")
        return parsed


def build_bridge_publisher_for_clinic(
    clinic_repo: ClinicReader,
    clinic_id: UUID,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> BridgePublisher:
    """Load clinic record by clinic_id and decrypt its bridge secret."""
    clinic = clinic_repo.get_by_id(clinic_id)
    if clinic is None:
        raise ValueError(f"Clinic not found for clinic_id={clinic_id}")
    if not clinic.bridge_url:
        raise ValueError(f"Clinic {clinic_id} has no bridge_url configured")
    if not clinic.bridge_secret_encrypted:
        raise ValueError(f"Clinic {clinic_id} has no bridge_secret_encrypted configured")

    secret = decrypt_bridge_secret(clinic.bridge_secret_encrypted)
    return BridgePublisher(
        bridge_url=clinic.bridge_url,
        bridge_secret=secret,
        clinic_id=clinic_id,
        timeout_seconds=timeout_seconds,
    )
