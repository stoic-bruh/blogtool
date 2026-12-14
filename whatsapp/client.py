from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml
from pydantic import BaseModel, Field

DEFAULT_WHATSAPP_CONFIG_PATH = Path("config/whatsapp.yaml")
MAX_TEMPLATE_PARAM_LENGTH = 1024
MAX_QUICK_REPLY_PAYLOAD_LENGTH = 256
MAX_ERROR_FALLBACK_LENGTH = 200

_RECIPIENT_PATTERN = re.compile(r"^\+?[1-9]\d{6,14}$")
_CONTROL_WS_PATTERN = re.compile(r"[\r\n\t]+")
_MULTI_SPACE_PATTERN = re.compile(r" {2,}")

HttpTransport = Callable[[str, dict[str, str], bytes], tuple[int, bytes]]


class WhatsAppConfigError(RuntimeError):
    """Raised when WhatsApp configuration or credentials are missing/invalid."""


class WhatsAppAPIError(RuntimeError):
    """Raised when the Meta WhatsApp Cloud API returns an error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class WhatsAppTemplates(BaseModel):
    preview: str = Field(min_length=1)
    confirmation: str = Field(min_length=1)
    failure_alert: str = Field(min_length=1)
    admin_alert: str = Field(min_length=1)


class WhatsAppConfig(BaseModel):
    graph_api_version: str = Field(min_length=1)
    language_code: str = Field(min_length=1)
    templates: WhatsAppTemplates


@dataclass(frozen=True)
class WhatsAppSendResult:
    message_id: str | None
    raw_response: dict[str, Any]


class WhatsAppClient(Protocol):
    def send_preview(
        self,
        *,
        to: str,
        title: str,
        summary: str,
        preview_url: str,
        hold_payload: str,
    ) -> WhatsAppSendResult: ...

    def send_confirmation(
        self,
        *,
        to: str,
        title: str,
        public_url: str,
    ) -> WhatsAppSendResult: ...

    def send_failure_alert(
        self,
        *,
        to: str,
        title: str,
        error: str,
    ) -> WhatsAppSendResult: ...

    def send_admin_alert(
        self,
        *,
        to: str,
        title: str,
        reason: str,
        flags: list[str],
    ) -> WhatsAppSendResult: ...

    def send_text(
        self,
        *,
        to: str,
        body: str,
    ) -> WhatsAppSendResult: ...


def load_whatsapp_config(path: Path = DEFAULT_WHATSAPP_CONFIG_PATH) -> WhatsAppConfig:
    if not path.exists():
        raise WhatsAppConfigError(f"WhatsApp config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise WhatsAppConfigError(f"Invalid WhatsApp config format in {path}")
    return WhatsAppConfig.model_validate(raw)


def _validate_recipient(to: str) -> str:
    cleaned = re.sub(r"[\s\-()]+", "", to.strip())
    if not _RECIPIENT_PATTERN.fullmatch(cleaned):
        raise ValueError("Invalid WhatsApp recipient phone number")
    return cleaned


def _sanitize_template_param(value: str, *, max_length: int = MAX_TEMPLATE_PARAM_LENGTH) -> str:
    cleaned = _CONTROL_WS_PATTERN.sub(" ", value)
    cleaned = _MULTI_SPACE_PATTERN.sub(" ", cleaned).strip()
    if len(cleaned) > max_length:
        return cleaned[:max_length]
    return cleaned


def _format_api_error(status_code: int, parsed: dict[str, Any], raw_bytes: bytes) -> str:
    error_obj = parsed.get("error")
    if isinstance(error_obj, dict):
        code = error_obj.get("code")
        message = error_obj.get("message")
        if code is not None or message is not None:
            safe_msg = (
                str(message)[:MAX_ERROR_FALLBACK_LENGTH] if message is not None else "Unknown error"
            )
            return f"WhatsApp API error {status_code} (code={code}): {safe_msg}"
    fallback = raw_bytes.decode("utf-8", errors="replace").strip()[:MAX_ERROR_FALLBACK_LENGTH]
    return f"WhatsApp API error {status_code}: {fallback or 'Unknown error'}"


def _default_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        err_body = exc.read()
        return int(exc.code), err_body
    except urllib.error.URLError as exc:
        raise WhatsAppAPIError(f"WhatsApp network error: {exc.reason}") from exc


class HttpWhatsAppClient:
    """Meta WhatsApp Cloud API v21.0 client."""

    def __init__(
        self,
        *,
        access_token: str,
        phone_number_id: str,
        config: WhatsAppConfig,
        transport: HttpTransport | None = None,
    ) -> None:
        if not access_token:
            raise WhatsAppConfigError("WHATSAPP_ACCESS_TOKEN is required")
        if not phone_number_id:
            raise WhatsAppConfigError("WHATSAPP_PHONE_NUMBER_ID is required")
        self._access_token = access_token
        self._phone_number_id = phone_number_id
        self._config = config
        self._transport = transport or _default_transport

    @property
    def _messages_url(self) -> str:
        return (
            f"https://graph.facebook.com/{self._config.graph_api_version}"
            f"/{self._phone_number_id}/messages"
        )

    def _post(self, payload: dict[str, Any]) -> WhatsAppSendResult:
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }
        body = json.dumps(payload).encode("utf-8")
        status_code, resp_bytes = self._transport(self._messages_url, headers, body)
        try:
            loaded = json.loads(resp_bytes.decode("utf-8"))
            parsed: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = {}

        if status_code >= 400:
            raise WhatsAppAPIError(
                _format_api_error(status_code, parsed, resp_bytes),
                status_code=status_code,
            )

        message_id: str | None = None
        messages = parsed.get("messages")
        if isinstance(messages, list) and messages and isinstance(messages[0], dict):
            raw_id = messages[0].get("id")
            if isinstance(raw_id, str):
                message_id = raw_id
        return WhatsAppSendResult(message_id=message_id, raw_response=parsed)

    def _build_template_payload(
        self,
        *,
        to: str,
        template_name: str,
        body_params: list[str],
        quick_reply_payload: str | None = None,
    ) -> dict[str, Any]:
        validated_to = _validate_recipient(to)
        sanitized_params = [_sanitize_template_param(value) for value in body_params]
        components: list[dict[str, Any]] = [
            {
                "type": "body",
                "parameters": [{"type": "text", "text": value} for value in sanitized_params],
            }
        ]
        if quick_reply_payload is not None:
            sanitized_payload = _sanitize_template_param(
                quick_reply_payload,
                max_length=MAX_QUICK_REPLY_PAYLOAD_LENGTH,
            )
            components.append(
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": "0",
                    "parameters": [{"type": "payload", "payload": sanitized_payload}],
                }
            )
        return {
            "messaging_product": "whatsapp",
            "to": validated_to,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": self._config.language_code},
                "components": components,
            },
        }

    def send_preview(
        self,
        *,
        to: str,
        title: str,
        summary: str,
        preview_url: str,
        hold_payload: str,
    ) -> WhatsAppSendResult:
        payload = self._build_template_payload(
            to=to,
            template_name=self._config.templates.preview,
            body_params=[title, summary, preview_url],
            quick_reply_payload=hold_payload,
        )
        return self._post(payload)

    def send_confirmation(
        self,
        *,
        to: str,
        title: str,
        public_url: str,
    ) -> WhatsAppSendResult:
        payload = self._build_template_payload(
            to=to,
            template_name=self._config.templates.confirmation,
            body_params=[title, public_url],
        )
        return self._post(payload)

    def send_failure_alert(
        self,
        *,
        to: str,
        title: str,
        error: str,
    ) -> WhatsAppSendResult:
        payload = self._build_template_payload(
            to=to,
            template_name=self._config.templates.failure_alert,
            body_params=[title, error],
        )
        return self._post(payload)

    def send_admin_alert(
        self,
        *,
        to: str,
        title: str,
        reason: str,
        flags: list[str],
    ) -> WhatsAppSendResult:
        flags_text = ", ".join(flags) if flags else "none"
        payload = self._build_template_payload(
            to=to,
            template_name=self._config.templates.admin_alert,
            body_params=[title, reason, flags_text],
        )
        return self._post(payload)

    def send_text(
        self,
        *,
        to: str,
        body: str,
    ) -> WhatsAppSendResult:
        validated_to = _validate_recipient(to)
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": validated_to,
            "type": "text",
            "text": {"body": body},
        }
        return self._post(payload)


class FakeWhatsAppClient:
    """In-memory WhatsApp client for deterministic tests."""

    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []
        self._counter = 0

    def _record(self, entry: dict[str, Any]) -> WhatsAppSendResult:
        self._counter += 1
        msg_id = f"wamid.fake.{self._counter}"
        self.sent_messages.append({**entry, "message_id": msg_id})
        return WhatsAppSendResult(message_id=msg_id, raw_response={"id": msg_id})

    def send_preview(
        self,
        *,
        to: str,
        title: str,
        summary: str,
        preview_url: str,
        hold_payload: str,
    ) -> WhatsAppSendResult:
        return self._record(
            {
                "kind": "preview",
                "to": to,
                "title": title,
                "summary": summary,
                "preview_url": preview_url,
                "hold_payload": hold_payload,
            }
        )

    def send_confirmation(
        self,
        *,
        to: str,
        title: str,
        public_url: str,
    ) -> WhatsAppSendResult:
        return self._record(
            {
                "kind": "confirmation",
                "to": to,
                "title": title,
                "public_url": public_url,
            }
        )

    def send_failure_alert(
        self,
        *,
        to: str,
        title: str,
        error: str,
    ) -> WhatsAppSendResult:
        return self._record(
            {
                "kind": "failure_alert",
                "to": to,
                "title": title,
                "error": error,
            }
        )

    def send_admin_alert(
        self,
        *,
        to: str,
        title: str,
        reason: str,
        flags: list[str],
    ) -> WhatsAppSendResult:
        return self._record(
            {
                "kind": "admin_alert",
                "to": to,
                "title": title,
                "reason": reason,
                "flags": flags,
            }
        )

    def send_text(
        self,
        *,
        to: str,
        body: str,
    ) -> WhatsAppSendResult:
        return self._record(
            {
                "kind": "text",
                "to": to,
                "body": body,
            }
        )


def build_whatsapp_client_from_env(
    config_path: Path = DEFAULT_WHATSAPP_CONFIG_PATH,
) -> HttpWhatsAppClient:
    access_token = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
    phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    config = load_whatsapp_config(config_path)
    return HttpWhatsAppClient(
        access_token=access_token,
        phone_number_id=phone_number_id,
        config=config,
    )
