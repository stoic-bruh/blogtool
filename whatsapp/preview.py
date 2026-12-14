from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass

PREVIEW_TTL_SECONDS = 48 * 3600
PREVIEW_TOKEN_PURPOSE = "post_preview"


class PreviewTokenError(ValueError):
    """Raised when a preview token is malformed or has an invalid signature."""


class PreviewTokenExpiredError(PreviewTokenError):
    """Raised when a preview token has expired."""


@dataclass(frozen=True)
class PreviewTokenClaims:
    clinic_id: uuid.UUID
    post_id: uuid.UUID
    exp: int


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise PreviewTokenError("Invalid base64url encoding") from exc


def _sign(payload_b64: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return _b64url_encode(digest)


def create_preview_token(
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    secret: str,
    ttl_seconds: int = PREVIEW_TTL_SECONDS,
    now_ts: int | None = None,
) -> str:
    if not secret:
        raise PreviewTokenError("PREVIEW_SIGNING_SECRET is required")
    if ttl_seconds <= 0:
        raise PreviewTokenError("ttl_seconds must be positive")
    issued_at = int(time.time()) if now_ts is None else now_ts
    payload = {
        "clinic_id": str(clinic_id),
        "post_id": str(post_id),
        "exp": issued_at + ttl_seconds,
        "purpose": PREVIEW_TOKEN_PURPOSE,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig_b64 = _sign(payload_b64, secret)
    return f"{payload_b64}.{sig_b64}"


def verify_preview_token(
    token: str,
    *,
    secret: str,
    now_ts: int | None = None,
) -> PreviewTokenClaims:
    if not secret:
        raise PreviewTokenError("PREVIEW_SIGNING_SECRET is required")
    parts = token.split(".")
    if len(parts) != 2:
        raise PreviewTokenError("Malformed preview token")
    payload_b64, provided_sig = parts
    expected_sig = _sign(payload_b64, secret)
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise PreviewTokenError("Invalid preview token signature")

    raw_payload = _b64url_decode(payload_b64)
    try:
        data = json.loads(raw_payload.decode("utf-8"))
        if not isinstance(data, dict) or data.get("purpose") != PREVIEW_TOKEN_PURPOSE:
            raise PreviewTokenError("Invalid preview token purpose")
        clinic_id = uuid.UUID(str(data["clinic_id"]))
        post_id = uuid.UUID(str(data["post_id"]))
        exp = int(data["exp"])
    except PreviewTokenError:
        raise
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise PreviewTokenError("Invalid preview token payload") from exc

    current_ts = int(time.time()) if now_ts is None else now_ts
    if current_ts > exp:
        raise PreviewTokenExpiredError("Preview token has expired")

    return PreviewTokenClaims(clinic_id=clinic_id, post_id=post_id, exp=exp)


def build_preview_url(
    *,
    clinic_id: uuid.UUID,
    post_id: uuid.UUID,
    base_url: str | None = None,
    secret: str | None = None,
) -> str:
    raw_base: str = base_url if base_url is not None else (os.getenv("APP_BASE_URL") or "")
    resolved_base = raw_base.strip().rstrip("/")
    if not resolved_base or not resolved_base.startswith("https://"):
        raise PreviewTokenError("APP_BASE_URL must be a non-empty https:// URL")

    resolved_secret: str = (
        secret if secret is not None else (os.getenv("PREVIEW_SIGNING_SECRET") or "")
    )
    token = create_preview_token(
        clinic_id=clinic_id,
        post_id=post_id,
        secret=resolved_secret,
    )
    return f"{resolved_base}/preview/{token}"
