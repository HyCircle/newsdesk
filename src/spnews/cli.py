"""CLI: `spnews fetch` collects feeds, `spnews run` also writes the day's events as JSON."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Settings, Topic
from .digest import digest_topic
from .feeds import fetch_topic
from .llm import ChatClient
from .store import Store

logger = logging.getLogger("spnews")


async def fetch(settings: Settings, store: Store, topics: list[Topic]) -> dict[str, list[Any]]:
    """Store new articles for every topic; returns failed feeds by topic."""
    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (compatible; spnews)"}
    ) as client:
        results = await asyncio.gather(
            *(fetch_topic(client, t, settings.fetch_hours) for t in topics)
        )
    failed = {}
    for topic, (rows, topic_failed) in zip(topics, results, strict=True):
        new = store.add_articles(topic.key, rows)
        failed[topic.key] = topic_failed
        logger.info(
            "[%s] %d recent articles, %d new, %d/%d feeds failed",
            topic.key, len(rows), new, len(topic_failed), len(topic.feeds),
        )
    return failed


async def run(settings: Settings, store: Store, topics: list[Topic], llm: ChatClient) -> bool:
    """Fetch, digest and write {output_dir}/{date}.json. Returns False if any topic failed."""
    now = datetime.now(ZoneInfo(settings.timezone))
    failed_feeds = await fetch(settings, store, topics)
    outcomes = await asyncio.gather(
        *(digest_topic(store, llm, t, now.date(), settings.history_days) for t in topics),
        return_exceptions=True,
    )
    store.prune_articles(settings.article_retention_days)
    report = {"date": now.date().isoformat(), "generated_at": now.isoformat(timespec="seconds"), "topics": []}
    for topic, outcome in zip(topics, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            logger.error("[%s] digest failed", topic.key, exc_info=outcome)
        report["topics"].append(
            {
                "key": topic.key,
                "name": topic.name,
                "error": repr(outcome) if outcome else None,
                "failed_feeds": failed_feeds[topic.key],
                "events": store.events_on(topic.key, now.date()),
            }
        )
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    path = settings.output_dir / f"{report['date']}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("wrote %s, LLM usage %s", path, llm.usage)
    return not any(outcomes)


async def _main(command: str) -> bool:
    settings = Settings()
    topics = settings.topics()
    store = Store(settings.db_path)
    try:
        if command == "fetch":
            await fetch(settings, store, topics)
            return True
        llm = ChatClient(settings.llm_base_url, settings.llm_model, settings.resolved_llm_api_key())
        try:
            return await run(settings, store, topics, llm)
        finally:
            await llm.aclose()
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="spnews", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", help="only collect new articles; run it often, feeds are short")
    sub.add_parser("run", help="fetch, then write the day's events as JSON")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.exit(0 if asyncio.run(_main(args.command)) else 1)
