"""Fetch RSS/Atom feeds and turn entries into clean article rows."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from calendar import timegm
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

from .config import Topic

logger = logging.getLogger("spnews.feeds")

SUMMARY_CHARS = 400
_TRACKING_PARAMS = ("utm_", "at_", "fbclid", "gclid", "mc_", "ocid", "intcmp")
_HOST_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,10}$")
_MEDIA_URL_RE = re.compile(r"/(watch|videos?|iplayer|sounds|podcasts?|live-blog)/", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def canonicalize_url(raw: str) -> str | None:
    """Drop fragments and tracking parameters; None when the URL is malformed."""
    parts = urlsplit((raw or "").strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not _HOST_RE.match(host):
        return None
    query = [
        (k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(_TRACKING_PARAMS)
    ]
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query), ""))


def _clean(raw: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", raw or "")).split())


def parse_feed(content: bytes, feed_url: str, cutoff: datetime) -> list[dict[str, Any]]:
    """Entries published after cutoff. Undated entries are kept: the store dedups them by URL."""
    feed = feedparser.parse(content)
    source = _clean(feed.feed.get("title", "")) or feed_url
    rows = []
    for entry in feed.entries:
        url, title = canonicalize_url(entry.get("link", "")), _clean(entry.get("title", ""))
        if not url or not title or _MEDIA_URL_RE.search(url):
            continue
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        published = datetime.fromtimestamp(timegm(stamp), tz=UTC) if stamp else None
        if published and published < cutoff:
            continue
        rows.append(
            {
                "url": url,
                "source": source,
                "title": title,
                "summary": _clean(entry.get("summary", ""))[:SUMMARY_CHARS],
                "published_at": published.isoformat(timespec="seconds") if published else None,
            }
        )
    return rows


async def fetch_topic(
    client: httpx.AsyncClient, topic: Topic, fetch_hours: int
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Return (articles, failed feeds)."""
    cutoff = datetime.now(UTC) - timedelta(hours=fetch_hours)
    rows: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []

    async def one(url: str) -> None:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("[%s] feed failed %s: %r", topic.key, url, exc)
            failed.append({"url": url, "error": repr(exc)[:200]})
            return
        rows.extend(parse_feed(resp.content, url, cutoff))

    await asyncio.gather(*(one(url) for url in topic.feeds))
    return rows, failed
