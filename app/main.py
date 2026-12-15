from __future__ import annotations

import hmac
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.classifier import classify_ticket
from app.config import Settings, load_settings
from app.db import TicketDB
from app.notifier import send_telegram_alert

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class TicketWebhookIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)
    user: str = Field(min_length=1, max_length=128)
    channel: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)


def _verify_webhook_secret(configured: str, provided: str | None) -> None:
    if not configured:
        return
    if not provided:
        raise HTTPException(status_code=401, detail="Missing X-Webhook-Secret header")
    if not hmac.compare_digest(configured, provided):
        raise HTTPException(status_code=403, detail="Invalid X-Webhook-Secret header")


def _verify_admin_token(
    configured: str,
    authorization: str | None,
    x_admin_token: str | None,
) -> None:
    if not configured:
        return

    token: str | None = None
    if x_admin_token:
        token = x_admin_token.strip()
    elif authorization:
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
        else:
            raise HTTPException(status_code=403, detail="Invalid Authorization header")

    if not token:
        raise HTTPException(status_code=401, detail="Missing admin authentication token")
    if not hmac.compare_digest(configured, token):
        raise HTTPException(status_code=403, detail="Invalid admin authentication token")


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    db = TicketDB(cfg.db_path)

    app = FastAPI(
        title="Ticket Triage Bot",
        version="1.0.0",
        description="Idempotent webhook triage service with LLM classification and Telegram alerts.",
    )
    app.state.settings = cfg
    app.state.db = db

    @app.get("/", include_in_schema=False)
    def demo_ui() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health() -> JSONResponse:
        if not db.ping():
            return JSONResponse(
                status_code=503,
                content={"status": "error", "db": "unreachable", "tickets_total": 0},
            )
        return JSONResponse(content={"status": "ok", "db": "ok", "tickets_total": db.count()})

    @app.get("/api/tickets")
    def list_tickets(
        limit: int = Query(default=25, ge=1, le=200),
        authorization: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_admin_token(cfg.admin_token, authorization, x_admin_token)
        return {
            "tickets": db.list_recent(limit=limit),
            "stats": db.stats(),
        }

    @app.post("/webhook/ticket")
    def receive_ticket(
        payload: TicketWebhookIn,
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_webhook_secret(cfg.webhook_secret, x_webhook_secret)

        created_at = datetime.now(UTC).isoformat()
        claimed = db.claim_event(
            event_id=payload.event_id,
            user=payload.user,
            channel=payload.channel,
            message=payload.message,
            created_at=created_at,
        )
        if not claimed:
            existing = db.get_by_event_id(payload.event_id)
            return {"status": "duplicate", "ticket": existing}

        try:
            triage = classify_ticket(
                message=payload.message,
                user=payload.user,
                channel=payload.channel,
                settings=cfg,
            )

            record: dict[str, Any] = {
                "event_id": payload.event_id,
                "user": payload.user,
                "channel": payload.channel,
                "message": payload.message,
                "category": triage.category,
                "priority": triage.priority,
                "summary": triage.summary,
                "draft_reply": triage.draft_reply,
                "classifier_mode": triage.classifier_mode,
                "notify_status": "pending",
                "created_at": created_at,
            }
            notify_status = send_telegram_alert(record, cfg)
            saved = db.complete_ticket(
                event_id=payload.event_id,
                category=triage.category,
                priority=triage.priority,
                summary=triage.summary,
                draft_reply=triage.draft_reply,
                classifier_mode=triage.classifier_mode,
                notify_status=notify_status,
            )
            return {"status": "processed", "ticket": saved}
        except Exception:
            db.release_claim(payload.event_id)
            raise

    return app


app = create_app()
