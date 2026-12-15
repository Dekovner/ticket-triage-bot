from __future__ import annotations

import html
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

PRIORITY_LABELS = {
    "high": "[HIGH]",
    "medium": "[MEDIUM]",
    "low": "[LOW]",
}


def format_alert_message(ticket: dict[str, Any]) -> str:
    prio = PRIORITY_LABELS.get(ticket["priority"], "[INFO]")
    category = html.escape(str(ticket["category"]).upper())
    user = html.escape(str(ticket["user"]))
    channel = html.escape(str(ticket["channel"]))
    summary = html.escape(str(ticket["summary"]))
    event_id = html.escape(str(ticket["event_id"]))
    mode = html.escape(str(ticket["classifier_mode"]))
    return (
        f"<b>{prio} {category} Ticket</b>\n"
        f"<b>User:</b> {user} ({channel})\n"
        f"<b>Summary:</b> {summary}\n"
        f"<b>Event:</b> <code>{event_id}</code> | <b>Mode:</b> {mode}"
    )


def send_telegram_alert(
    ticket: dict[str, Any],
    settings: Settings,
    max_attempts: int = 3,
    base_delay: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    if not settings.tg_bot_token or not settings.tg_chat_id:
        return "skipped_not_configured"

    url = f"https://api.telegram.org/bot{settings.tg_bot_token}/sendMessage"
    payload = {
        "chat_id": settings.tg_chat_id,
        "text": format_alert_message(ticket),
        "parse_mode": "HTML",
    }

    for attempt in range(max_attempts):
        try:
            resp = httpx.post(url, json=payload, timeout=settings.http_timeout)
            if resp.status_code == 200:
                return "sent"
            retryable = resp.status_code == 429 or resp.status_code >= 500
            if not retryable:
                logger.warning("Telegram returned non-retryable %s", resp.status_code)
                return f"failed_{resp.status_code}"
            logger.warning(
                "Telegram transient HTTP %s (attempt %d/%d)",
                resp.status_code,
                attempt + 1,
                max_attempts,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "Telegram network error (attempt %d/%d): %s",
                attempt + 1,
                max_attempts,
                exc,
            )

        if attempt < max_attempts - 1:
            sleep_fn(base_delay * (2**attempt))

    return "failed"
