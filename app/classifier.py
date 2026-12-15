from __future__ import annotations

import logging
import re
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

CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")


def _compile_patterns(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


CATEGORY_PATTERNS: dict[Category, tuple[re.Pattern[str], ...]] = {
    "payment": _compile_patterns(
        (
            # English
            r"(?<!\w)payments?(?!\w)",
            r"(?<!\w)invoices?(?!\w)",
            r"(?<!\w)billing(?!\w)",
            r"(?<!\w)cards?(?!\w)",
            r"(?<!\w)charg(?:ed|es|ing)(?!\w)",
            r"(?<!\w)overcharg(?:ed|es|ing|e)(?!\w)",
            r"(?<!\w)refunds?(?!\w)",
            r"(?<!\w)stripe(?!\w)",
            r"(?<!\w)declined(?!\w)",
            r"(?<!\w)subscriptions?(?!\w)",
            r"(?<!\w)receipts?(?!\w)",
            r"(?<!\w)double\s+charg(?:e|ed)(?!\w)",
            r"(?<!\w)charged\s+twice(?!\w)",
            # Russian
            r"(?<!\w)оплат[а-яё]*",
            r"(?<!\w)списа(?:л[аио]?|н[а-яё]*|ть)",
            r"(?<!\w)ден(?:ьг|ег)[а-яё]*",
            r"(?<!\w)подписк[а-яё]*",
            r"(?<!\w)возврат[а-яё]*",
            r"(?<!\w)карт[ауыеой](?!\w)",
            r"(?<!\w)плат[её]ж[а-яё]*",
            r"(?<!\w)чек[ауоме]?(?!\w)",
            r"(?<!\w)инвойс[а-яё]*",
            r"(?<!\w)сч[её]т[ауеом]?(?!\w)",
            r"(?<!\w)тариф[а-яё]*",
            r"(?<!\w)транзакц[а-яё]*",
        )
    ),
    "dns": _compile_patterns(
        (
            # English
            r"(?<!\w)dns(?!\w)",
            r"(?<!\w)ssl(?!\w)",
            r"(?<!\w)tls(?!\w)",
            r"(?<!\w)certificates?(?!\w)",
            r"(?<!\w)domains?(?!\w)",
            r"(?<!\w)subdomains?(?!\w)",
            r"(?<!\w)cname(?!\w)",
            r"(?<!\w)nameservers?(?!\w)",
            r"(?<!\w)mx\s+records?(?!\w)",
            r"(?<!\w)a\s+records?(?!\w)",
            r"(?<!\w)txt\s+records?(?!\w)",
            r"(?<!\w)https(?!\w)",
            r"(?<!\w)nxdomain(?!\w)",
            r"(?<!\w)cloudflare(?!\w)",
            # Russian
            r"(?<!\w)сертификат[а-яё]*",
            r"(?<!\w)домен[а-яё]*",
            r"(?<!\w)поддомен[а-яё]*",
            r"(?<!\w)днс(?!\w)",
            r"(?<!\w)запис[а-яё]*\s+(?:dns|cname|mx|txt)(?!\w)",
        )
    ),
    "bug": _compile_patterns(
        (
            # English
            r"(?<!\w)bugs?(?!\w)",
            r"(?<!\w)crash(?:es|ed|ing)?(?!\w)",
            r"(?<!\w)errors?(?!\w)",
            r"(?<!\w)500(?!\w)",
            r"(?<!\w)502(?!\w)",
            r"(?<!\w)503(?!\w)",
            r"(?<!\w)504(?!\w)",
            r"(?<!\w)5xx(?!\w)",
            r"(?<!\w)exceptions?(?!\w)",
            r"(?<!\w)broken(?!\w)",
            r"(?<!\w)timeouts?(?!\w)",
            r"(?<!\w)freez(?:e|es|ing|ed)(?!\w)",
            r"(?<!\w)fails?(?!\w)",
            r"(?<!\w)failing(?!\w)",
            r"(?<!\w)stack\s*trace(?!\w)",
            r"(?<!\w)outages?(?!\w)",
            r"(?<!\w)down(?!\w)",
            # Russian
            r"(?<!\w)баг[а-яё]*",
            r"(?<!\w)ошибк[а-яё]*",
            r"(?<!\w)падает(?!\w)",
            r"(?<!\w)упал[аои]?(?!\w)",
            r"(?<!\w)вылетает(?!\w)",
            r"(?<!\w)вылетел[аои]?(?!\w)",
            r"(?<!\w)зависает(?!\w)",
            r"(?<!\w)завис[а-яё]*",
            r"(?<!\w)не\s+работает(?!\w)",
            r"(?<!\w)сломал[а-яё]*",
            r"(?<!\w)сломан[а-яё]*",
            r"(?<!\w)таймаут[а-яё]*",
            r"(?<!\w)недоступ(?:ен|на|но|ны)(?!\w)",
            r"(?<!\w)сбо[йяюе](?!\w)",
        )
    ),
    "account": _compile_patterns(
        (
            # English
            r"(?<!\w)log\s*in(?!\w)",
            r"(?<!\w)sign\s*in(?!\w)",
            r"(?<!\w)passwords?(?!\w)",
            r"(?<!\w)2fa(?!\w)",
            r"(?<!\w)mfa(?!\w)",
            r"(?<!\w)locked(?!\w)",
            r"(?<!\w)access(?!\w)",
            r"(?<!\w)accounts?(?!\w)",
            r"(?<!\w)permissions?(?!\w)",
            r"(?<!\w)sso(?!\w)",
            r"(?<!\w)tokens?(?!\w)",
            r"(?<!\w)reset(?!\w)",
            r"(?<!\w)invites?(?!\w)",
            r"(?<!\w)roles?(?!\w)",
            # Russian
            r"(?<!\w)войти(?!\w)",
            r"(?<!\w)вход[ауеом]?(?!\w)",
            r"(?<!\w)логин[а-яё]*",
            r"(?<!\w)парол[а-яё]*",
            r"(?<!\w)аккаунт[а-яё]*",
            r"(?<!\w)уч[её]тн[а-яё]*",
            r"(?<!\w)доступ[а-яё]*",
            r"(?<!\w)заблокирован[а-яё]*",
            r"(?<!\w)разблокир[а-яё]*",
            r"(?<!\w)двухфактор[а-яё]*",
            r"(?<!\w)авторизац[а-яё]*",
            r"(?<!\w)правах?(?!\w)",
            r"(?<!\w)приглаш[а-яё]*",
        )
    ),
}

HIGH_PRIORITY_PATTERNS: tuple[re.Pattern[str], ...] = _compile_patterns(
    (
        # English
        r"(?<!\w)urgent(?:ly)?(?!\w)",
        r"(?<!\w)outages?(?!\w)",
        r"(?<!\w)down(?!\w)",
        r"(?<!\w)production(?!\w)",
        r"(?<!\w)prod(?!\w)",
        r"(?<!\w)500(?!\w)",
        r"(?<!\w)502(?!\w)",
        r"(?<!\w)503(?!\w)",
        r"(?<!\w)504(?!\w)",
        r"(?<!\w)double\s+charg(?:e|ed)(?!\w)",
        r"(?<!\w)charged\s+twice(?!\w)",
        r"(?<!\w)declined(?!\w)",
        r"(?<!\w)failed\s+payment(?!\w)",
        r"(?<!\w)ssl\s+(?:certificate\s+)?expired(?!\w)",
        r"(?<!\w)certificate\s+expired(?!\w)",
        r"(?<!\w)locked\s+out(?!\w)",
        r"(?<!\w)critical(?!\w)",
        r"(?<!\w)asap(?!\w)",
        r"(?<!\w)nxdomain(?!\w)",
        r"(?<!\w)data\s+loss(?!\w)",
        # Russian
        r"(?<!\w)дважды(?!\w)",
        r"(?<!\w)двойн[а-яё]*\s+списан[а-яё]*",
        r"(?<!\w)срочно(?!\w)",
        r"(?<!\w)критич[а-яё]*",
        r"(?<!\w)не\s+работает(?!\w)",
        r"(?<!\w)упал[аои]?(?!\w)",
        r"(?<!\w)падает(?!\w)",
        r"(?<!\w)прод[ауе]?(?!\w)",
        r"(?<!\w)продакш[еэ]?н[а-яё]*",
        r"(?<!\w)заблокирован[а-яё]*",
        r"(?<!\w)ист[её]к[а-яё]*\s+(?:ssl|сертификат[а-яё]*)",
        r"(?<!\w)(?:ssl|сертификат[а-яё]*)\s+ист[её]к[а-яё]*",
        r"(?<!\w)недоступ(?:ен|на|но|ны)(?!\w)",
        r"(?<!\w)отклон[её]н[а-яё]*",
    )
)

DRAFT_REPLIES_EN: dict[Category, str] = {
    "payment": "Thanks for reaching out about billing. We are checking the transaction and will follow up shortly.",
    "dns": "Thanks for reporting the domain/SSL issue. We are inspecting your DNS records and certificate status now.",
    "bug": "Thanks for flagging this bug. We have logged it for engineering to investigate and will update you soon.",
    "account": "Thanks for contacting support. We are reviewing your account access and will help you sign back in.",
    "other": "Thanks for your message. A support engineer has received your ticket and will reply shortly.",
}

DRAFT_REPLIES_RU: dict[Category, str] = {
    "payment": "Спасибо за обращение по оплате. Мы уже проверяем транзакцию и скоро вернёмся с ответом.",
    "dns": "Спасибо за сообщение о проблеме с доменом/SSL. Сейчас проверяем DNS-записи и статус сертификата.",
    "bug": "Спасибо, что сообщили об ошибке. Мы передали тикет команде разработки и скоро дадим обновление.",
    "account": "Спасибо за обращение в поддержку. Мы проверяем доступ к вашему аккаунту и поможем восстановить вход.",
    "other": "Спасибо за сообщение. Инженер поддержки получил ваш тикет и скоро ответит.",
}


class LLMSchema(BaseModel):
    category: Category
    priority: Priority
    summary: str = Field(min_length=1, max_length=240)
    draft_reply: str = Field(min_length=1, max_length=1000)


class TriageResult(LLMSchema):
    classifier_mode: ClassifierMode


def classify_fallback(message: str) -> TriageResult:
    scores: dict[Category, int] = {
        cat: sum(1 for pat in patterns if pat.search(message))
        for cat, patterns in CATEGORY_PATTERNS.items()
    }
    best_cat = max(scores, key=lambda c: scores[c])
    category: Category = best_cat if scores[best_cat] > 0 else "other"

    if any(pat.search(message) for pat in HIGH_PRIORITY_PATTERNS):
        priority: Priority = "high"
    elif category in ("payment", "dns", "bug", "account"):
        priority = "medium"
    else:
        priority = "low"

    clean = " ".join(message.split())
    summary = clean if len(clean) <= 110 else f"{clean[:107].rstrip()}..."
    replies = DRAFT_REPLIES_RU if CYRILLIC_RE.search(message) else DRAFT_REPLIES_EN

    return TriageResult(
        category=category,
        priority=priority,
        summary=summary,
        draft_reply=replies[category],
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
