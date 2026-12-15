from __future__ import annotations

import logging
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.config import Settings

logger = logging.getLogger(__name__)

Category = Literal["payment", "bug", "dns", "account", "other"]
Priority = Literal["low", "medium", "high"]
ClassifierMode = Literal["llm", "fallback"]

SYSTEM_PROMPT = (
    "You are a support ticket triage classifier. "
    "Respond ONLY with valid JSON matching this schema: "
    '{"category": "payment|bug|dns|account|other", '
    '"priority": "low|medium|high", '
    '"summary": "short one-line summary", '
    '"draft_reply": "concise, polite support reply"}.'
)

CATEGORY_KEYWORDS: dict[Category, tuple[str, ...]] = {
    "payment": (
        "payment",
        "invoice",
        "billing",
        "card",
        "charged",
        "refund",
        "stripe",
        "declined",
        "subscription",
        "receipt",
        "double charge",
    ),
    "dns": (
        "dns",
        "ssl",
        "tls",
        "certificate",
        "domain",
        "cname",
        "nameserver",
        "mx record",
        "https",
        "nxdomain",
        "cloudflare",
        "a record",
    ),
    "bug": (
        "bug",
        "crash",
        "error",
        "500",
        "502",
        "503",
        "exception",
        "broken",
        "timeout",
        "freeze",
        "fails",
        "stack trace",
        "outage",
        "down",
    ),
    "account": (
        "login",
        "password",
        "2fa",
        "mfa",
        "locked",
        "access",
        "account",
        "permission",
        "sso",
        "token",
        "reset",
        "invite",
        "role",
    ),
}

HIGH_PRIORITY_TERMS = (
    "urgent",
    "outage",
    "down",
    "production",
    "prod",
    "500",
    "502",
    "503",
    "double charge",
    "charged twice",
    "declined",
    "failed payment",
    "ssl expired",
    "certificate expired",
    "locked out",
    "critical",
    "asap",
)

DRAFT_REPLIES: dict[Category, str] = {
    "payment": "Thanks for reaching out about billing. We are checking the transaction and will follow up shortly.",
    "dns": "Thanks for reporting the domain/SSL issue. We are inspecting your DNS records and certificate status now.",
    "bug": "Thanks for flagging this bug. We have logged it for engineering to investigate and will update you soon.",
    "account": "Thanks for contacting support. We are reviewing your account access and will help you sign back in.",
    "other": "Thanks for your message. A support engineer has received your ticket and will reply shortly.",
}


class LLMSchema(BaseModel):
    category: Category
    priority: Priority
    summary: str = Field(min_length=1, max_length=240)
    draft_reply: str = Field(min_length=1, max_length=1000)


class TriageResult(LLMSchema):
    classifier_mode: ClassifierMode


def classify_fallback(message: str) -> TriageResult:
    lowered = message.lower()

    scores: dict[Category, int] = {
        cat: sum(1 for kw in keywords if kw in lowered)
        for cat, keywords in CATEGORY_KEYWORDS.items()
    }
    best_cat = max(scores, key=lambda c: scores[c])
    category: Category = best_cat if scores[best_cat] > 0 else "other"

    if any(term in lowered for term in HIGH_PRIORITY_TERMS):
        priority: Priority = "high"
    elif category in ("payment", "dns", "bug", "account"):
        priority = "medium"
    else:
        priority = "low"

    clean = " ".join(message.split())
    summary = clean if len(clean) <= 110 else f"{clean[:107].rstrip()}..."

    return TriageResult(
        category=category,
        priority=priority,
        summary=summary,
        draft_reply=DRAFT_REPLIES[category],
        classifier_mode="fallback",
    )


def _classify_via_llm(message: str, user: str, channel: str, settings: Settings) -> TriageResult:
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.llm_model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"User: {user}\nChannel: {channel}\nMessage: {message}",
            },
        ],
    }
    resp = httpx.post(
        settings.llm_api_url,
        headers=headers,
        json=payload,
        timeout=settings.http_timeout,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    parsed = LLMSchema.model_validate_json(content)
    return TriageResult(
        category=parsed.category,
        priority=parsed.priority,
        summary=parsed.summary.strip(),
        draft_reply=parsed.draft_reply.strip(),
        classifier_mode="llm",
    )


def classify_ticket(message: str, user: str, channel: str, settings: Settings) -> TriageResult:
    if not settings.llm_api_key:
        return classify_fallback(message)
    try:
        return _classify_via_llm(message, user, channel, settings)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
        logger.warning("LLM classification failed, using fallback: %s", exc)
        return classify_fallback(message)
