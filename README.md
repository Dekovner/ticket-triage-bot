# Ticket Triage Bot

Idempotent support-ticket webhook service built with FastAPI, SQLite, an OpenAI-compatible LLM classifier with a deterministic RU+EN fallback, and Telegram alert delivery with retry/backoff.

**Live Demo:** [https://auneu.space/triage/](https://auneu.space/triage/)

## Architecture

```mermaid
flowchart LR
    Client["Webhook / Demo UI"] -->|"POST /webhook/ticket"| API["FastAPI (app/main.py)"]
    API -->|"1. Check X-Webhook-Secret"| Auth{"Auth OK?"}
    Auth -->|"No"| Reject["401 / 403"]
    Auth -->|"Yes"| Claim[("SQLite Atomic Claim<br/>INSERT OR IGNORE")]
    Claim -->|"Already claimed"| Dup["200 OK (status: duplicate)"]
    Claim -->|"Claimed"| Clf["Classifier (app/classifier.py)"]
    Clf -->|"LLM_API_KEY set"| LLM["OpenAI-compatible API"]
    LLM -->|"Timeout / Invalid JSON"| Fallback["RU+EN Regex Fallback"]
    Clf -->|"No API key"| Fallback
    LLM --> Notify["Telegram Notifier (app/notifier.py)"]
    Fallback --> Notify
    Notify -->|"3x retry + backoff"| TG["Telegram Bot API"]
    Notify -->|"Update claimed row"| DB[("SQLite tickets")]
    DB --> Resp["200 OK (status: processed)"]
```

## Features

- **Atomic idempotent ingestion (`POST /webhook/ticket`)**: Claims `UNIQUE(event_id)` in SQLite via `INSERT OR IGNORE` **before** calling the LLM or Telegram, preventing concurrent TOCTOU duplicate races. Duplicate deliveries immediately return `200 OK` with `{"status": "duplicate", "ticket": ...}` without re-invoking classification or alerts.
- **Strict JSON LLM triage + bilingual RU+EN fallback (`app/classifier.py`)**: Calls any OpenAI-compatible chat completions endpoint with an explicit timeout and Pydantic schema validation. Automatically falls back to a deterministic word-boundary regex classifier (English + Russian keywords and natural Russian/English draft replies) when `LLM_API_KEY` is unset or the upstream API fails, exposing `classifier_mode: "llm" | "fallback"`.
- **Resilient Telegram alerts (`app/notifier.py`)**: Sends HTML-formatted alerts via `httpx` with explicit timeout and 3-attempt exponential backoff on `429`, `5xx`, and network errors. Gracefully returns `skipped_not_configured` when Telegram env vars are omitted.
- **Optional webhook & admin authentication**:
  - `WEBHOOK_SECRET`: validates `X-Webhook-Secret` on `POST /webhook/ticket` using constant-time comparison (`hmac.compare_digest`).
  - `ADMIN_TOKEN`: when set, protects `GET /api/tickets` via `Authorization: Bearer <token>` or `X-Admin-Token: <token>` (`401` if missing, `403` if invalid); left empty for public demo access.
- **Built-in Demo UI (`GET /`)**: Zero-build dark-themed dashboard with preset tickets (DNS/SSL, Failed Payment, RU Double Charge, Duplicate Webhook), custom ticket submission, and live stats (`GET /api/tickets`, `GET /health`).

## Fallback Classifier Evaluation

A 32-ticket bilingual evaluation set (`tests/eval_cases.json`, 17 EN + 15 RU across all 5 categories and 3 priorities, including substring edge cases like `"Where can I download the app?"`) is verified in CI and via the CLI benchmark:

```bash
python scripts/eval_fallback.py
```

| Slice | Total | Category Accuracy | Priority Accuracy | Exact Match |
| --- | ---: | ---: | ---: | ---: |
| **OVERALL** | 32 | 32/32 (100.0%) | 32/32 (100.0%) | 32/32 (100.0%) |
| `lang=en` | 17 | 17/17 (100.0%) | 17/17 (100.0%) | 17/17 (100.0%) |
| `lang=ru` | 15 | 15/15 (100.0%) | 15/15 (100.0%) | 15/15 (100.0%) |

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

Run lint, format check, tests, and fallback evaluation:

```bash
ruff check app tests scripts
ruff format --check app tests scripts
pytest -v
python scripts/eval_fallback.py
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

List recent tickets and category/priority stats (include `-H "Authorization: Bearer $ADMIN_TOKEN"` if `ADMIN_TOKEN` is set):

```bash
curl -s http://127.0.0.1:8090/api/tickets | jq
```

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `DB_PATH` | `./data/tickets.db` | Path to SQLite database (`/data/tickets.db` in Docker) |
| `WEBHOOK_SECRET` | *(empty)* | Optional shared secret for `X-Webhook-Secret` header |
| `ADMIN_TOKEN` | *(empty)* | Optional admin token (`Authorization: Bearer` or `X-Admin-Token`) for `GET /api/tickets` |
| `LLM_API_URL` | `https://api.openai.com/v1/chat/completions` | OpenAI-compatible chat completions endpoint |
| `LLM_API_KEY` | *(empty)* | API key; if empty, deterministic RU+EN fallback is used |
| `LLM_MODEL` | `gpt-4o-mini` | Model name sent to the LLM API |
| `TG_BOT_TOKEN` | *(empty)* | Telegram Bot API token |
| `TG_CHAT_ID` | *(empty)* | Target Telegram chat or channel ID |
| `HTTP_TIMEOUT` | `10` | Timeout in seconds for outbound LLM and Telegram calls |
