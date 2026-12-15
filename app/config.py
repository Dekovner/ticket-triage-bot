from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_path: str = "./data/tickets.db"
    webhook_secret: str = ""
    admin_token: str = ""
    llm_api_url: str = "https://api.openai.com/v1/chat/completions"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    tg_bot_token: str = ""
    tg_chat_id: str = ""
    http_timeout: float = 10.0


def load_settings() -> Settings:
    return Settings(
        db_path=os.getenv("DB_PATH", "./data/tickets.db"),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
        admin_token=os.getenv("ADMIN_TOKEN", "").strip(),
        llm_api_url=os.getenv("LLM_API_URL", "https://api.openai.com/v1/chat/completions").strip(),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
        tg_bot_token=os.getenv("TG_BOT_TOKEN", "").strip(),
        tg_chat_id=os.getenv("TG_CHAT_ID", "").strip(),
        http_timeout=float(os.getenv("HTTP_TIMEOUT", "10")),
    )
