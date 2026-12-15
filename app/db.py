from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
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
        self._init_lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        if not self._initialized:
            with self._init_lock:
                if not self._initialized:
                    if self.path != ":memory:":
                        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
                    init_conn = sqlite3.connect(self.path, timeout=15.0)
                    try:
                        init_conn.execute("PRAGMA busy_timeout = 15000;")
                        init_conn.execute("PRAGMA journal_mode = WAL;")
                        init_conn.executescript(SCHEMA_SQL)
                        init_conn.commit()
                    finally:
                        init_conn.close()
                    self._initialized = True

        conn = sqlite3.connect(self.path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000;")
        return conn

    def ping(self) -> bool:
        try:
            with closing(self._connect()) as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM tickets").fetchone()
            return int(row["cnt"])

    def get_by_event_id(self, event_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM tickets WHERE event_id = ?", (event_id,)).fetchone()
            return dict(row) if row else None

    def claim_event(
        self,
        event_id: str,
        user: str,
        channel: str,
        message: str,
        created_at: str,
    ) -> bool:
        sql = """
        INSERT OR IGNORE INTO tickets (
            event_id, user, channel, message,
            category, priority, summary, draft_reply,
            classifier_mode, notify_status, created_at
        ) VALUES (
            ?, ?, ?, ?,
            'pending', 'pending', '', '',
            'pending', 'pending', ?
        )
        """
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(sql, (event_id, user, channel, message, created_at))
            return cur.rowcount == 1

    def complete_ticket(
        self,
        event_id: str,
        *,
        category: str,
        priority: str,
        summary: str,
        draft_reply: str,
        classifier_mode: str,
        notify_status: str,
    ) -> dict[str, Any]:
        sql = """
        UPDATE tickets
        SET category = ?,
            priority = ?,
            summary = ?,
            draft_reply = ?,
            classifier_mode = ?,
            notify_status = ?
        WHERE event_id = ?
        """
        with closing(self._connect()) as conn, conn:
            conn.execute(
                sql,
                (
                    category,
                    priority,
                    summary,
                    draft_reply,
                    classifier_mode,
                    notify_status,
                    event_id,
                ),
            )
            row = conn.execute("SELECT * FROM tickets WHERE event_id = ?", (event_id,)).fetchone()
            if row is None:
                raise RuntimeError(f"Claimed ticket disappeared for event_id={event_id}")
            return dict(row)

    def release_claim(self, event_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM tickets WHERE event_id = ? AND classifier_mode = 'pending'",
                (event_id,),
            )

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
            with closing(self._connect()) as conn, conn:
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
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM tickets ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            total = int(conn.execute("SELECT COUNT(*) AS cnt FROM tickets").fetchone()["cnt"])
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
