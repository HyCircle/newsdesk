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

logger = logging.getLogger("newsdesk.feeds")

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


def _site(url: str) -> str:
    """The publisher as its domain: feed titles are often just "Tech" or differ between sections."""
    parts = urlsplit(url)
    host = parts.netloc.removeprefix("www.")
    if host == "github.com":  # the repository is the publisher
        return "/".join([host, *parts.path.split("/")[1:3]])
    return host


def _clean(raw: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", raw or "")).split())


def _published(entry: Any) -> datetime | None:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(timegm(stamp), tz=UTC) if stamp else None


def parse_feed(
    content: bytes, feed_url: str, cutoff: datetime
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Entries published after cutoff, and how much the feed keeps.

    Undated entries are kept: the store dedups them by URL. Raises ValueError for a web page.
    """
    feed = feedparser.parse(content)
    if not feed.version:
        raise ValueError("返回的内容不是 RSS 或 Atom")
    rows = []
    for entry in feed.entries:
        url, title = canonicalize_url(entry.get("link", "")), _clean(entry.get("title", ""))
        if not url or not title or _MEDIA_URL_RE.search(url):
            continue
        published = _published(entry)
        if published and published < cutoff:
            continue
        # Aggregators such as Google News name the real publisher on each entry.
        publisher = _clean(entry.get("source", {}).get("title", ""))
        rows.append(
            {
                "url": url,
                "feed": feed_url,
                "source": publisher or _site(url),
                "title": title,
                "summary": _clean(entry.get("summary", ""))[:SUMMARY_CHARS],
                "published_at": published.isoformat(timespec="seconds") if published else None,
            }
        )
    times = [t for e in feed.entries if (t := _published(e))]
    span = round((max(times) - min(times)).total_seconds() / 3600, 1) if times else None
    return rows, {"entries": len(feed.entries), "span_hours": span}


async def fetch_topics(
    topics: list[Topic], fetch_hours: int, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """For each topic key: (articles, one report per feed; failed feeds carry "error")."""
    cutoff = datetime.now(UTC) - timedelta(hours=fetch_hours)

    async def one(topic: Topic, url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            rows, stats = parse_feed(resp.content, url, cutoff)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("[%s] feed failed %s: %r", topic.key, url, exc)
            return [], {"url": url, "error": repr(exc)[:200]}
        return rows, {"url": url, **stats}

    async def all_of(topic: Topic) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        results = await asyncio.gather(*(one(topic, str(url)) for url in topic.feeds))
        return [row for rows, _ in results for row in rows], [report for _, report in results]

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (compatible; newsdesk)"},
        transport=transport,
    ) as client:
        results = await asyncio.gather(*(all_of(t) for t in topics))
    return {t.key: result for t, result in zip(topics, results, strict=True)}
