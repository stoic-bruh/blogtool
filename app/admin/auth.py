from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request, status

ADMIN_USERNAME_ENV = "ADMIN_USERNAME"
ADMIN_PASSWORD_ENV = "ADMIN_PASSWORD"
ADMIN_SESSION_SECRET_ENV = "ADMIN_SESSION_SECRET"
SESSION_COOKIE_NAME = "admin_session"
SESSION_TTL_SECONDS = 12 * 60 * 60


class AdminAuthNotConfiguredError(RuntimeError):
    """Raised when required admin authentication environment variables are missing."""


@dataclass(frozen=True)
class AdminConfig:
    username: str
    password: str
    session_secret: str


def load_admin_config() -> AdminConfig:
    username = os.environ.get(ADMIN_USERNAME_ENV, "").strip()
    password = os.environ.get(ADMIN_PASSWORD_ENV, "")
    session_secret = os.environ.get(ADMIN_SESSION_SECRET_ENV, "")
    if not username or not password or not session_secret:
        raise AdminAuthNotConfiguredError(
            "Admin authentication is not configured. Set ADMIN_USERNAME, "
            "ADMIN_PASSWORD, and ADMIN_SESSION_SECRET."
        )
    return AdminConfig(
        username=username,
        password=password,
        session_secret=session_secret,
    )


def verify_credentials(username: str, password: str) -> bool:
    config = load_admin_config()
    user_ok = hmac.compare_digest(username.encode("utf-8"), config.username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), config.password.encode("utf-8"))
    return user_ok and pass_ok


def _sign(secret: str, payload: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_session_token(username: str, *, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    config = load_admin_config()
    expires_at = int(time.time()) + ttl_seconds
    payload = f"{username}:{expires_at}"
    signature = _sign(config.session_secret, payload)
    return f"{payload}:{signature}"


def verify_session_token(token: str) -> str | None:
    try:
        config = load_admin_config()
    except AdminAuthNotConfiguredError:
        return None

    parts = token.split(":")
    if len(parts) != 3:
        return None
    username, expires_raw, signature = parts
    try:
        expires_at = int(expires_raw)
    except ValueError:
        return None
    if expires_at < int(time.time()):
        return None

    expected = _sign(config.session_secret, f"{username}:{expires_at}")
    if not hmac.compare_digest(signature, expected):
        return None
    if not hmac.compare_digest(username, config.username):
        return None
    return username


def get_authenticated_admin(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    return verify_session_token(token)


def generate_csrf_token(request: Request) -> str:
    config = load_admin_config()
    session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    return _sign(config.session_secret, f"csrf:{session_token}")


def verify_csrf_token(request: Request, submitted_token: str) -> None:
    expected = generate_csrf_token(request)
    if not hmac.compare_digest(submitted_token, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid CSRF token",
        )
