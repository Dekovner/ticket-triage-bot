# Ticket Triage Bot

Idempotent support-ticket webhook service built with FastAPI, SQLite, an OpenAI-compatible LLM classifier with a deterministic rule-based fallback, and Telegram alert delivery with retry/backoff.

## Architecture

```mermaid
flowchart LR
    Client["Webhook / Demo UI"] -->|"POST /webhook/ticket"| API["FastAPI (app/main.py)"]
    API -->|"1. Check X-Webhook-Secret"| Auth{"Auth OK?"}
    Auth -->|"No"| Reject["401 / 403"]
    Auth -->|"Yes"| DB[("SQLite UNIQUE(event_id)")]
    DB -->|"Duplicate"| Dup["200 OK (status: duplicate)"]
    DB -->|"New event"| Clf["Classifier (app/classifier.py)"]
    Clf -->|"LLM_API_KEY set"| LLM["OpenAI-compatible API"]
    LLM -->|"Timeout / Invalid JSON"| Fallback["Rule-based Fallback"]
    Clf -->|"No API key"| Fallback
    LLM --> Notify["Telegram Notifier (app/notifier.py)"]
    Fallback --> Notify
    Notify -->|"3x retry + backoff"| TG["Telegram Bot API"]
    Notify -->|"Persist record"| DB
    DB --> Resp["200 OK (status: processed)"]
```

## Features

- **Idempotent ingestion (`POST /webhook/ticket`)**: Deduplicates by `UNIQUE(event_id)` in SQLite. Duplicate deliveries return `200 OK` with `{"status": "duplicate", "ticket": ...}` without re-invoking the LLM or re-sending Telegram alerts.
- **Strict JSON LLM triage + automatic fallback (`app/classifier.py`)**: Calls any OpenAI-compatible chat completions endpoint with a 10s timeout and Pydantic schema validation. Automatically falls back to a deterministic keyword/priority classifier when `LLM_API_KEY` is unset or the upstream API fails, exposing `classifier_mode: "llm" | "fallback"`.
- **Resilient Telegram alerts (`app/notifier.py`)**: Sends HTML-formatted alerts via `httpx` with explicit timeout and 3-attempt exponential backoff on `429`, `5xx`, and network errors. Gracefully returns `skipped_not_configured` when Telegram env vars are omitted.
- **Optional webhook authentication**: Validates `X-Webhook-Secret` using constant-time comparison when `WEBHOOK_SECRET` is configured.
- **Built-in Demo UI (`GET /`)**: Zero-build dark-themed dashboard with preset tickets (DNS/SSL, Failed Payment, Duplicate Webhook), custom ticket submission, and live stats (`GET /api/tickets`, `GET /health`).

## Quick Start (Docker)

```bash
cp .env.example .env
docker compose up --build -d
```

The service listens on `http://127.0.0.1:8090`:
- Demo UI: `http://127.0.0.1:8090/`
- OpenAPI docs: `http://127.0.0.1:8090/docs`
- Health check: `http://127.0.0.1:8090/health`

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8090
```

Run lint and tests:

```bash
ruff check app tests
pytest -v
```

## Example `curl` Requests

Health check:

```bash
curl -s http://127.0.0.1:8090/health | jq
```

Send a ticket webhook:

```bash
curl -s -X POST http://127.0.0.1:8090/webhook/ticket \
  -H "Content-Type: application/json" \
  -d '{
    "event_id": "evt-2026-001",
    "user": "ops@acme.io",
    "channel": "slack",
    "message": "Production SSL certificate expired on api.acme.io and DNS resolves to NXDOMAIN."
  }' | jq
```

Replay the same `event_id` to verify deduplication (`status: "duplicate"`):

```bash
curl -s -X POST http://127.0.0.1:8090/webhook/ticket \
  -H "Content-Type: application/json" \
  -d '{
    "event_id": "evt-2026-001",
    "user": "ops@acme.io",
    "channel": "slack",
    "message": "Production SSL certificate expired on api.acme.io and DNS resolves to NXDOMAIN."
  }' | jq
```

List recent tickets and category/priority stats:

```bash
curl -s http://127.0.0.1:8090/api/tickets | jq
```

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `DB_PATH` | `./data/tickets.db` | Path to SQLite database (`/data/tickets.db` in Docker) |
| `WEBHOOK_SECRET` | *(empty)* | Optional shared secret for `X-Webhook-Secret` header |
| `LLM_API_URL` | `https://api.openai.com/v1/chat/completions` | OpenAI-compatible chat completions endpoint |
| `LLM_API_KEY` | *(empty)* | API key; if empty, deterministic fallback is used |
| `LLM_MODEL` | `gpt-4o-mini` | Model name sent to the LLM API |
| `TG_BOT_TOKEN` | *(empty)* | Telegram Bot API token |
| `TG_CHAT_ID` | *(empty)* | Target Telegram chat or channel ID |
| `HTTP_TIMEOUT` | `10` | Timeout in seconds for outbound LLM and Telegram calls |
