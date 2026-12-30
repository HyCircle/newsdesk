"""Fetch every source of the topics; each kind of source has its own module."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from .config import Settings, Topic
from .feeds import fetch_feed
from .hackernews import fetch_stories
from .reddit import fetch_top

logger = logging.getLogger("newsdesk.sources")

Fetched = tuple[list[dict[str, Any]], dict[str, Any]]


async def fetch_topics(
    topics: list[Topic],
    settings: Settings,
    rss_only: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """For each topic key: (articles, one report per source; failed sources carry "error")."""
    cutoff = datetime.now(UTC) - timedelta(hours=settings.fetch_hours)
    one_at_a_time = asyncio.Semaphore(1)  # Reddit blocks bursts

    async def reddit(sub: str, min_score: int) -> Fetched:
        async with one_at_a_time:
            return await fetch_top(settings.donsetch_path, sub, min_score)

    async def one(topic: Topic, name: str, job: Awaitable[Fetched]) -> Fetched:
        try:
            rows, stats = await job
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("[%s] source failed %s: %r", topic.key, name, exc)
            return [], {"source": name, "error": repr(exc)[:200]}
        return [{**row, "feed": name} for row in rows], {"source": name, **stats}

    async def all_of(topic: Topic) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        jobs = [(str(url), fetch_feed(client, str(url), cutoff)) for url in topic.feeds]
        if not rss_only:
            jobs += [
                (f"hackernews:{h.query}", fetch_stories(client, h.query, h.min_points, cutoff))
                for h in topic.hackernews
            ]
            jobs += [(f"reddit:{r.sub}", reddit(r.sub, r.min_score)) for r in topic.reddit]
        results = await asyncio.gather(*(one(topic, name, job) for name, job in jobs))
        return [row for rows, _ in results for row in rows], [report for _, report in results]

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (compatible; newsdesk)"},
        transport=transport,
    ) as client:
        results = await asyncio.gather(*(all_of(t) for t in topics))
    return {t.key: result for t, result in zip(topics, results, strict=True)}
