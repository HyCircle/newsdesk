"""SQLite storage: recent articles (for dedup) and events (kept, for history chains)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    topic        TEXT NOT NULL,
    url          TEXT NOT NULL,
    source       TEXT NOT NULL,
    title        TEXT NOT NULL,
    summary      TEXT NOT NULL,
    published_at TEXT,
    first_seen   TEXT NOT NULL,
    processed    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (topic, url)
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    topic      TEXT NOT NULL,
    date       TEXT NOT NULL,
    title      TEXT NOT NULL,
    facts      TEXT NOT NULL,
    importance TEXT NOT NULL,
    parent_id  INTEGER REFERENCES events(id),
    links      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_topic_date ON events (topic, date);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    def add_articles(self, topic: str, rows: list[dict[str, Any]]) -> int:
        """Insert unseen articles; returns how many were new."""
        before = self.db.total_changes
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO articles"
                " (topic, url, source, title, summary, published_at, first_seen)"
                " VALUES (:topic, :url, :source, :title, :summary, :published_at, :first_seen)",
                [{**r, "topic": topic, "first_seen": _now()} for r in rows],
            )
        return self.db.total_changes - before

    def pending(self, topic: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM articles WHERE topic = ? AND processed = 0"
            " ORDER BY COALESCE(published_at, first_seen) DESC",
            (topic,),
        )
        return [dict(r) for r in rows]

    def history(self, topic: str, today: date, days: int) -> list[dict[str, Any]]:
        """Recent events, newest first."""
        rows = self.db.execute(
            "SELECT id, date, title FROM events WHERE topic = ? AND date >= ? ORDER BY id DESC",
            (topic, (today - timedelta(days=days)).isoformat()),
        )
        return [dict(r) for r in rows]

    def commit_digest(
        self, topic: str, today: date, articles: list[dict[str, Any]], events: list[dict[str, Any]]
    ) -> None:
        """Save events and mark their input articles processed, atomically."""
        with self.db:
            self.db.executemany(
                "INSERT INTO events (topic, date, title, facts, importance, parent_id, links)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        topic,
                        today.isoformat(),
                        e["title"],
                        e["facts"],
                        e["importance"],
                        e["parent_id"],
                        json.dumps(e["links"], ensure_ascii=False),
                    )
                    for e in events
                ],
            )
            self.db.executemany(
                "UPDATE articles SET processed = 1 WHERE topic = ? AND url = ?",
                [(topic, a["url"]) for a in articles],
            )

    def prune_articles(self, days: int) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.db:
            self.db.execute(
                "DELETE FROM articles WHERE processed = 1 AND first_seen < ?", (cutoff,)
            )

    def events_on(self, topic: str, day: date) -> list[dict[str, Any]]:
        """Events of one day in importance order, each with its chain of earlier events."""
        rows = self.db.execute(
            "SELECT * FROM events WHERE topic = ? AND date = ?"
            " ORDER BY CASE importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, id",
            (topic, day.isoformat()),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "facts": r["facts"],
                "importance": r["importance"],
                "history": self._ancestors(r["parent_id"]),
                "links": json.loads(r["links"]),
            }
            for r in rows
        ]

    def _ancestors(self, parent_id: int | None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "WITH RECURSIVE chain AS ("
            " SELECT id, date, title, facts, parent_id FROM events WHERE id = ?"
            " UNION ALL"
            " SELECT e.id, e.date, e.title, e.facts, e.parent_id"
            " FROM events e JOIN chain c ON e.id = c.parent_id)"
            " SELECT id, date, title, facts FROM chain ORDER BY id DESC",
            (parent_id,),
        )
        return [dict(r) for r in rows]
