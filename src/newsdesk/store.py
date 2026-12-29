"""SQLite storage: recent articles and long-lived events. All timestamps are UTC ISO strings."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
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
    id               INTEGER PRIMARY KEY,
    topic            TEXT NOT NULL,
    title            TEXT NOT NULL,
    facts            TEXT NOT NULL,
    importance       TEXT NOT NULL,
    first_importance TEXT NOT NULL,
    parent_id        INTEGER REFERENCES events(id),
    links            TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    reported_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_topic_updated ON events (topic, updated_at);
"""

IMPORTANCE = ("low", "medium", "high")
_BY_IMPORTANCE = "CASE importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
# Longer than any digest takes; a crashed holder releases the lock at once.
_LOCK_TIMEOUT = 900


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def local(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone().isoformat(timespec="minutes")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def digest_lock(self) -> Iterator[None]:
        """One digest at a time across processes; the others wait here."""
        lock = sqlite3.connect(
            self.path.with_suffix(".lock"), timeout=_LOCK_TIMEOUT, isolation_level=None
        )
        try:
            lock.execute("BEGIN EXCLUSIVE")
            yield
        finally:
            lock.close()

    def add_articles(self, topic: str, rows: list[dict[str, Any]], now: datetime) -> int:
        """Insert unseen articles; returns how many were new."""
        before = self.db.total_changes
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO articles"
                " (topic, url, source, title, summary, published_at, first_seen)"
                " VALUES (:topic, :url, :source, :title, :summary, :published_at, :first_seen)",
                [{**r, "topic": topic, "first_seen": iso(now)} for r in rows],
            )
        return self.db.total_changes - before

    def pending(self, topic: str) -> list[dict[str, Any]]:
        """Articles not yet digested, newest first."""
        rows = self.db.execute(
            "SELECT * FROM articles WHERE topic = ? AND processed = 0"
            " ORDER BY COALESCE(published_at, first_seen) DESC",
            (topic,),
        )
        return [dict(r) for r in rows]

    def history(self, topic: str, since: datetime) -> list[dict[str, Any]]:
        """Events updated since then, most recently updated first."""
        rows = self.db.execute(
            "SELECT * FROM events WHERE topic = ? AND updated_at >= ?"
            " ORDER BY updated_at DESC, id DESC",
            (topic, iso(since)),
        )
        return [{**dict(r), "sources": _sources(json.loads(r["links"]))} for r in rows]

    def commit_digest(
        self,
        topic: str,
        now: datetime,
        articles: list[dict[str, Any]],
        events: list[dict[str, Any]],
        repeats: list[dict[str, Any]],
    ) -> None:
        """Save new events, fold repeats into theirs and mark the articles processed, atomically."""
        stamp = iso(now)
        with self.db:
            for e in events:
                self.db.execute(
                    "INSERT INTO events (topic, title, facts, importance, first_importance,"
                    " parent_id, links, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        topic, e["title"], e["facts"], e["importance"], e["importance"],
                        e["parent_id"], _dump(e["links"]), stamp, stamp,
                    ),
                )
            for r in repeats:
                old = self.db.execute(
                    "SELECT importance, links FROM events WHERE id = ?", (r["id"],)
                ).fetchone()
                links = json.loads(old["links"])
                known = {link["url"] for link in links}
                links += [link for link in r["links"] if link["url"] not in known]
                self.db.execute(
                    "UPDATE events SET importance = ?, links = ?, updated_at = ? WHERE id = ?",
                    (
                        max(old["importance"], r["importance"], key=IMPORTANCE.index),
                        _dump(links), stamp, r["id"],
                    ),
                )
            self.db.executemany(
                "UPDATE articles SET processed = 1 WHERE topic = ? AND url = ?",
                [(topic, a["url"]) for a in articles],
            )

    def prune_articles(self, before: datetime) -> None:
        with self.db:
            self.db.execute(
                "DELETE FROM articles WHERE processed = 1 AND first_seen < ?", (iso(before),)
            )

    def unreported(self, topic: str, since: datetime) -> tuple[list[dict[str, Any]], int]:
        """Candidates updated since then, most important first, and how many older ones exist."""
        rows = self.db.execute(
            "SELECT * FROM events WHERE topic = ? AND reported_at IS NULL AND updated_at >= ?"
            f" ORDER BY {_BY_IMPORTANCE}, updated_at DESC, id",
            (topic, iso(since)),
        ).fetchall()
        [older] = self.db.execute(
            "SELECT COUNT(*) FROM events"
            " WHERE topic = ? AND reported_at IS NULL AND updated_at < ?",
            (topic, iso(since)),
        ).fetchone()
        return [_candidate(r) for r in rows], older

    def pick(self, ids: list[int], now: datetime) -> list[dict[str, Any]]:
        """Full events in the given order, marked as reported. Unknown ids mark nothing."""
        with self.db:
            # Take the write lock before reading, so a concurrent pick sees this one.
            self.db.execute("BEGIN IMMEDIATE")
            rows = [
                self.db.execute("SELECT * FROM events WHERE id = ?", (i,)).fetchone() for i in ids
            ]
            if missing := [i for i, r in zip(ids, rows, strict=True) if r is None]:
                raise ValueError(f"没有这些编号：{missing}")
            self.db.executemany(
                "UPDATE events SET reported_at = ? WHERE id = ?", [(iso(now), i) for i in ids]
            )
        return [self._full(r) for r in rows]

    def search(
        self, words: list[str], topics: list[str], since: datetime | None, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        """Events matching every word, newest first, and the total number of matches."""
        where, params = ["1"], []
        for word in words:
            where.append("instr(lower(title || ' ' || facts || ' ' || links), lower(?))")
            params.append(word)
        if topics:
            where.append(f"topic IN ({', '.join('?' * len(topics))})")
            params += topics
        if since:
            where.append("updated_at >= ?")
            params.append(iso(since))
        condition = " AND ".join(where)
        [total] = self.db.execute(
            f"SELECT COUNT(*) FROM events WHERE {condition}", params
        ).fetchone()
        rows = self.db.execute(
            f"SELECT * FROM events WHERE {condition} ORDER BY updated_at DESC, id DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [self._full(r) for r in rows], total

    def topics_with_events(self) -> set[str]:
        return {r["topic"] for r in self.db.execute("SELECT DISTINCT topic FROM events")}

    def _full(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            **_candidate(row),
            "topic": row["topic"],
            "last_reported_at": row["reported_at"] and local(row["reported_at"]),
            "history": self._ancestors(row["parent_id"]),
            "links": json.loads(row["links"]),
        }

    def _ancestors(self, parent_id: int | None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "WITH RECURSIVE chain AS ("
            " SELECT id, created_at, title, facts, parent_id FROM events WHERE id = ?"
            " UNION ALL"
            " SELECT e.id, e.created_at, e.title, e.facts, e.parent_id"
            " FROM events e JOIN chain c ON e.id = c.parent_id)"
            " SELECT id, created_at, title, facts FROM chain ORDER BY id DESC",
            (parent_id,),
        )
        return [
            {"id": r["id"], "date": local(r["created_at"])[:10], "title": r["title"],
             "facts": r["facts"]}
            for r in rows
        ]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _sources(links: list[dict[str, Any]]) -> list[str]:
    return sorted({link["source"] for link in links})


def _candidate(row: sqlite3.Row) -> dict[str, Any]:
    """What an agent needs to choose, without the links and history it needs to write."""
    links = json.loads(row["links"])
    first = min((x["published_at"] for x in links if x["published_at"]), default=row["created_at"])
    raised = row["importance"] != row["first_importance"]
    return {
        "id": row["id"],
        "title": row["title"],
        "facts": row["facts"],
        "importance": row["importance"],
        **({"importance_was": row["first_importance"]} if raised else {}),
        "sources": _sources(links),
        "first_published": local(first),
        "updated_at": local(row["updated_at"]),
        "is_follow_up": row["parent_id"] is not None,
    }
