"""Fetch RSS/Atom feeds and turn entries into clean article rows."""

from __future__ import annotations

import html
import re
from calendar import timegm
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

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


def site(url: str) -> str:
    """The publisher as its domain: feed titles are often just "Tech" or differ between sections."""
    parts = urlsplit(url)
    host = parts.netloc.removeprefix("www.")
    if host == "github.com":  # the repository is the publisher
        return "/".join([host, *parts.path.split("/")[1:3]])
    return host


def clean(raw: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", raw or "")).split())


def _published(entry: Any) -> datetime | None:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(timegm(stamp), tz=UTC) if stamp else None


def parse_feed(content: bytes, cutoff: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Entries published after cutoff, and how much the feed keeps.

    Undated entries are kept: the store dedups them by URL. Raises ValueError for a web page.
    """
    feed = feedparser.parse(content)
    if not feed.version:
        raise ValueError("返回的内容不是 RSS 或 Atom")
    rows = []
    for entry in feed.entries:
        url, title = canonicalize_url(entry.get("link", "")), clean(entry.get("title", ""))
        if not url or not title or _MEDIA_URL_RE.search(url):
            continue
        published = _published(entry)
        if published and published < cutoff:
            continue
        # Aggregators such as Google News name the real publisher on each entry.
        publisher = clean(entry.get("source", {}).get("title", ""))
        rows.append(
            {
                "url": url,
                "source": publisher or site(url),
                "title": title,
                "summary": clean(entry.get("summary", ""))[:SUMMARY_CHARS],
                "published_at": published.isoformat(timespec="seconds") if published else None,
            }
        )
    times = [t for e in feed.entries if (t := _published(e))]
    span = round((max(times) - min(times)).total_seconds() / 3600, 1) if times else None
    return rows, {"entries": len(feed.entries), "span_hours": span}


async def fetch_feed(
    client: httpx.AsyncClient, url: str, cutoff: datetime
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    resp = await client.get(url)
    resp.raise_for_status()
    return parse_feed(resp.content, cutoff)
