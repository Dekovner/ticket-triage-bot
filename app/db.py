from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    user TEXT NOT NULL,
    channel TEXT NOT NULL,
    message TEXT NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    summary TEXT NOT NULL,
    draft_reply TEXT NOT NULL,
    classifier_mode TEXT NOT NULL,
    notify_status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_created_at ON tickets (id DESC);
"""


class TicketDB:
    def __init__(self, path: str) -> None:
        self.path = path
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        if not self._initialized and self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        if not self._initialized:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            self._initialized = True
        return conn

    def ping(self) -> bool:
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM tickets").fetchone()
            return int(row["cnt"])

    def get_by_event_id(self, event_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE event_id = ?", (event_id,)
            ).fetchone()
            return dict(row) if row else None

    def insert(self, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        sql = """
        INSERT INTO tickets (
            event_id, user, channel, message,
            category, priority, summary, draft_reply,
            classifier_mode, notify_status, created_at
        ) VALUES (
            :event_id, :user, :channel, :message,
            :category, :priority, :summary, :draft_reply,
            :classifier_mode, :notify_status, :created_at
        )
        """
        try:
            with self._connect() as conn:
                cur = conn.execute(sql, record)
                row = conn.execute(
                    "SELECT * FROM tickets WHERE id = ?", (cur.lastrowid,)
                ).fetchone()
                return dict(row), True
        except sqlite3.IntegrityError:
            existing = self.get_by_event_id(record["event_id"])
            if existing is None:
                raise
            return existing, False

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tickets ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = int(
                conn.execute("SELECT COUNT(*) AS cnt FROM tickets").fetchone()["cnt"]
            )
            cat_rows = conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM tickets GROUP BY category"
            ).fetchall()
            prio_rows = conn.execute(
                "SELECT priority, COUNT(*) AS cnt FROM tickets GROUP BY priority"
            ).fetchall()
        return {
            "total": total,
            "by_category": {r["category"]: int(r["cnt"]) for r in cat_rows},
            "by_priority": {r["priority"]: int(r["cnt"]) for r in prio_rows},
        }
