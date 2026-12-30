"""Hacker News stories above a score, from the public Algolia search API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from .feeds import canonicalize_url, clean, site

_API = "https://hn.algolia.com/api/v1/search_by_date"


async def fetch_stories(
    client: httpx.AsyncClient, query: str, min_points: int, cutoff: datetime
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Stories posted after cutoff; an empty query means the whole site."""
    resp = await client.get(
        _API,
        params={
            "query": query,
            "tags": "story",
            "numericFilters": f"points>={min_points},created_at_i>{int(cutoff.timestamp())}",
            "hitsPerPage": 100,
            # Matches in the text or with typos allowed are mostly unrelated stories.
            "restrictSearchableAttributes": "title,url",
            "typoTolerance": "false",
            "advancedSyntax": "true",
        },
    )
    resp.raise_for_status()
    rows = []
    for hit in resp.json()["hits"]:
        url = canonicalize_url(hit.get("url") or "") or (
            f"https://news.ycombinator.com/item?id={hit['objectID']}"
        )
        published = datetime.fromtimestamp(hit["created_at_i"], tz=UTC)
        rows.append(
            {
                "url": url,
                "source": site(url),
                "title": clean(hit["title"]),
                "summary": f"Hacker News {hit['points']} 分，{hit.get('num_comments') or 0} 条评论",
                "published_at": published.isoformat(timespec="seconds"),
            }
        )
    return rows, {}
