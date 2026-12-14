from __future__ import annotations

import logging
import os
from collections.abc import Callable

from whatsapp.client import (
    WhatsAppAPIError,
    WhatsAppClient,
    WhatsAppConfigError,
    build_whatsapp_client_from_env,
)
from workers.runner import JobExecutionResult

logger = logging.getLogger(__name__)


def send_admin_error_alert(
    *,
    title: str,
    reason: str,
    flags: list[str] | None = None,
    client: WhatsAppClient | None = None,
) -> bool:
    """Send a best-effort WhatsApp alert to ADMIN_WHATSAPP_PHONE on critical errors."""
    admin_phone = os.getenv("ADMIN_WHATSAPP_PHONE", "").strip()
    if not admin_phone:
        return False

    try:
        wa_client = client if client is not None else build_whatsapp_client_from_env()
        wa_client.send_admin_alert(
            to=admin_phone,
            title=title[:120],
            reason=reason[:300],
            flags=flags or [],
        )
        return True
    except (WhatsAppAPIError, WhatsAppConfigError, ValueError):
        logger.exception("Failed to send admin WhatsApp error alert for title=%s", title)
        return False


def build_job_terminal_failure_alerter(
    *,
    client: WhatsAppClient | None = None,
) -> Callable[[JobExecutionResult], None]:
    """Create a JobRunner on_terminal_failure callback that alerts the admin."""

    def _on_terminal_failure(result: JobExecutionResult) -> None:
        flags = [
            f"job_id={result.job_id}",
            f"attempts={result.attempts}",
        ]
        if result.clinic_id is not None:
            flags.append(f"clinic_id={result.clinic_id}")
        send_admin_error_alert(
            title=f"Job failed: {result.job_type}",
            reason=result.last_error or "Unknown terminal job failure",
            flags=flags,
            client=client,
        )

    return _on_terminal_failure
