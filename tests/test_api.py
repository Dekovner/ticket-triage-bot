from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.classifier import classify_fallback, classify_ticket
from app.config import Settings
from app.main import create_app
from app.notifier import send_telegram_alert


def make_client(tmp_path: Path, **overrides: object) -> TestClient:
    settings = Settings(db_path=str(tmp_path / "test.db"), **overrides)  # type: ignore[arg-type]
    return TestClient(create_app(settings))


def test_health_and_demo_ui(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "db": "ok", "tickets_total": 0}

    ui = client.get("/")
    assert ui.status_code == 200
    assert "Ticket Triage Bot" in ui.text


def test_valid_ticket_triage_and_listing(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    payload = {
        "event_id": "evt-dns-1",
        "user": "ops@acme.io",
        "channel": "slack",
        "message": "Production SSL certificate expired and DNS CNAME is broken.",
    }

    res = client.post("/webhook/ticket", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "processed"
    ticket = body["ticket"]
    assert ticket["event_id"] == "evt-dns-1"
    assert ticket["category"] == "dns"
    assert ticket["priority"] == "high"
    assert ticket["classifier_mode"] == "fallback"
    assert ticket["notify_status"] == "skipped_not_configured"

    health = client.get("/health").json()
    assert health["tickets_total"] == 1

    listing = client.get("/api/tickets").json()
    assert len(listing["tickets"]) == 1
    assert listing["stats"]["total"] == 1
    assert listing["stats"]["by_category"] == {"dns": 1}
    assert listing["stats"]["by_priority"] == {"high": 1}


def test_duplicate_event_id_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    classify_calls = 0
    notify_calls = 0

    from app import main as main_module

    real_classify = main_module.classify_ticket
    real_notify = main_module.send_telegram_alert

    def tracked_classify(*args: object, **kwargs: object):
        nonlocal classify_calls
        classify_calls += 1
        return real_classify(*args, **kwargs)  # type: ignore[arg-type]

    def tracked_notify(*args: object, **kwargs: object):
        nonlocal notify_calls
        notify_calls += 1
        return real_notify(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(main_module, "classify_ticket", tracked_classify)
    monkeypatch.setattr(main_module, "send_telegram_alert", tracked_notify)

    client = make_client(tmp_path)
    payload = {
        "event_id": "evt-dup-42",
        "user": "billing@acme.io",
        "channel": "email",
        "message": "Stripe failed payment on invoice #104, card charged twice.",
    }

    first = client.post("/webhook/ticket", json=payload)
    assert first.status_code == 200
    assert first.json()["status"] == "processed"
    assert first.json()["ticket"]["category"] == "payment"

    second = client.post("/webhook/ticket", json=payload)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert second.json()["ticket"]["id"] == first.json()["ticket"]["id"]

    assert classify_calls == 1
    assert notify_calls == 1
    assert client.get("/health").json()["tickets_total"] == 1


def test_invalid_payload_returns_422(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    missing_fields = client.post("/webhook/ticket", json={"event_id": "evt-bad"})
    assert missing_fields.status_code == 422

    empty_message = client.post(
        "/webhook/ticket",
        json={"event_id": "evt-empty", "user": "u", "channel": "web", "message": ""},
    )
    assert empty_message.status_code == 422


def test_webhook_secret_auth(tmp_path: Path) -> None:
    client = make_client(tmp_path, webhook_secret="s3cr3t-token")
    payload = {
        "event_id": "evt-auth-1",
        "user": "alice@acme.io",
        "channel": "web",
        "message": "Cannot login after 2FA reset, account locked out.",
    }

    no_header = client.post("/webhook/ticket", json=payload)
    assert no_header.status_code == 401

    wrong_header = client.post(
        "/webhook/ticket",
        json=payload,
        headers={"X-Webhook-Secret": "wrong"},
    )
    assert wrong_header.status_code == 403

    ok = client.post(
        "/webhook/ticket",
        json=payload,
        headers={"X-Webhook-Secret": "s3cr3t-token"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "processed"
    assert ok.json()["ticket"]["category"] == "account"


def test_llm_classifier_success_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(llm_api_key="test-key", llm_model="gpt-4o-mini")

    ok_response = MagicMock()
    ok_response.raise_for_status.return_value = None
    ok_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "category": "bug",
                            "priority": "high",
                            "summary": "Checkout API returns HTTP 500",
                            "draft_reply": "We are investigating the checkout 500 error now.",
                        }
                    )
                }
            }
        ]
    }
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: ok_response)

    res = classify_ticket("Checkout throws 500 error", "u", "web", settings)
    assert res.classifier_mode == "llm"
    assert res.category == "bug"
    assert res.priority == "high"
    assert res.summary == "Checkout API returns HTTP 500"

    # Malformed JSON from LLM triggers deterministic fallback
    bad_json_resp = MagicMock()
    bad_json_resp.raise_for_status.return_value = None
    bad_json_resp.json.return_value = {"choices": [{"message": {"content": "not valid json"}}]}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: bad_json_resp)

    fallback_bad = classify_ticket("Invoice payment declined", "u", "email", settings)
    assert fallback_bad.classifier_mode == "fallback"
    assert fallback_bad.category == "payment"

    # Timeout from LLM triggers deterministic fallback
    def raise_timeout(*args: object, **kwargs: object) -> None:
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx, "post", raise_timeout)
    fallback_timeout = classify_ticket("SSL certificate expired on domain", "u", "web", settings)
    assert fallback_timeout.classifier_mode == "fallback"
    assert fallback_timeout.category == "dns"
    assert fallback_timeout.priority == "high"


def test_telegram_notifier_retries_and_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket = {
        "event_id": "evt-tg-1",
        "user": "ops@acme.io",
        "channel": "slack",
        "category": "bug",
        "priority": "high",
        "summary": "API returning 500",
        "classifier_mode": "fallback",
    }

    # Unconfigured -> graceful no-op
    assert send_telegram_alert(ticket, Settings()) == "skipped_not_configured"

    cfg = Settings(tg_bot_token="123:token", tg_chat_id="-100999")

    # 500 -> 429 -> 200 succeeds on third attempt with exponential backoff
    responses = [
        MagicMock(status_code=500),
        MagicMock(status_code=429),
        MagicMock(status_code=200),
    ]
    sleeps: list[float] = []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: responses.pop(0))

    status = send_telegram_alert(ticket, cfg, sleep_fn=sleeps.append)
    assert status == "sent"
    assert sleeps == [0.5, 1.0]

    # Persistent 500 exhausts all 3 attempts
    attempts = 0

    def always_500(*args: object, **kwargs: object) -> MagicMock:
        nonlocal attempts
        attempts += 1
        return MagicMock(status_code=500)

    sleeps.clear()
    monkeypatch.setattr(httpx, "post", always_500)
    assert send_telegram_alert(ticket, cfg, sleep_fn=sleeps.append) == "failed"
    assert attempts == 3
    assert sleeps == [0.5, 1.0]

    # Non-retryable 400 returns immediately without sleeping
    sleeps.clear()
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: MagicMock(status_code=400))
    assert send_telegram_alert(ticket, cfg, sleep_fn=sleeps.append) == "failed_400"
    assert sleeps == []


def test_fallback_classifier_edge_cases_and_russian_replies() -> None:
    ru_double = classify_fallback("Деньги списали дважды, подписка не активировалась")
    assert ru_double.category == "payment"
    assert ru_double.priority == "high"
    assert "оплате" in ru_double.draft_reply

    ru_login = classify_fallback("Не могу войти в аккаунт")
    assert ru_login.category == "account"
    assert ru_login.priority == "medium"
    assert "аккаунт" in ru_login.draft_reply

    en_download = classify_fallback("Where can I download the app?")
    assert en_download.category == "other"
    assert en_download.priority == "low"
    assert "support engineer" in en_download.draft_reply.lower()

    en_charged = classify_fallback("I was charged twice for my subscription")
    assert en_charged.category == "payment"
    assert en_charged.priority == "high"
    assert "billing" in en_charged.draft_reply.lower()


def test_fallback_eval_dataset_accuracy() -> None:
    eval_path = Path(__file__).resolve().parent / "eval_cases.json"
    cases = json.loads(eval_path.read_text(encoding="utf-8"))
    assert len(cases) == 32

    cat_correct = 0
    prio_correct = 0
    for case in cases:
        result = classify_fallback(case["message"])
        if result.category == case["expected_category"]:
            cat_correct += 1
        if result.priority == case["expected_priority"]:
            prio_correct += 1

    assert cat_correct / len(cases) >= 0.90
    assert prio_correct / len(cases) >= 0.90


def test_concurrent_duplicate_webhooks_process_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import main as main_module

    real_classify = main_module.classify_ticket
    real_notify = main_module.send_telegram_alert

    lock = threading.Lock()
    classify_calls = 0
    notify_calls = 0

    def slow_classify(*args: object, **kwargs: object):
        nonlocal classify_calls
        with lock:
            classify_calls += 1
        time.sleep(0.05)
        return real_classify(*args, **kwargs)  # type: ignore[arg-type]

    def tracked_notify(*args: object, **kwargs: object):
        nonlocal notify_calls
        with lock:
            notify_calls += 1
        return real_notify(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(main_module, "classify_ticket", slow_classify)
    monkeypatch.setattr(main_module, "send_telegram_alert", tracked_notify)

    client = make_client(tmp_path)
    payload = {
        "event_id": "evt-race-999",
        "user": "race@acme.io",
        "channel": "web",
        "message": "Production API is down with HTTP 500 error.",
    }

    barrier = threading.Barrier(5)

    def send_one(_: int) -> dict[str, object]:
        barrier.wait()
        resp = client.post("/webhook/ticket", json=payload)
        assert resp.status_code == 200
        return resp.json()

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(send_one, range(5)))

    statuses = [r["status"] for r in results]
    assert statuses.count("processed") == 1
    assert statuses.count("duplicate") == 4
    assert classify_calls == 1
    assert notify_calls == 1
    assert client.get("/health").json()["tickets_total"] == 1


def test_admin_token_protects_tickets_endpoint(tmp_path: Path) -> None:
    # Open when ADMIN_TOKEN is unset
    open_client = make_client(tmp_path / "open")
    assert open_client.get("/api/tickets").status_code == 200

    # Protected when ADMIN_TOKEN is set
    protected = make_client(tmp_path / "protected", admin_token="adm-secret-123")

    missing = protected.get("/api/tickets")
    assert missing.status_code == 401

    wrong_bearer = protected.get("/api/tickets", headers={"Authorization": "Bearer wrong-token"})
    assert wrong_bearer.status_code == 403

    wrong_scheme = protected.get("/api/tickets", headers={"Authorization": "Basic adm-secret-123"})
    assert wrong_scheme.status_code == 403

    wrong_header = protected.get("/api/tickets", headers={"X-Admin-Token": "wrong-token"})
    assert wrong_header.status_code == 403

    ok_bearer = protected.get("/api/tickets", headers={"Authorization": "Bearer adm-secret-123"})
    assert ok_bearer.status_code == 200
    assert "tickets" in ok_bearer.json()

    ok_header = protected.get("/api/tickets", headers={"X-Admin-Token": "adm-secret-123"})
    assert ok_header.status_code == 200
    assert "tickets" in ok_header.json()
