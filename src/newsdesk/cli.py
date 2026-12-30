"""Collect news by topic and hand it to an agent as JSON on stdout. Logs go to stderr."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

from .config import Settings, Topic, data_dir, load_topics
from .digest import digest_topic, group_articles
from .llm import ChatClient
from .sources import fetch_topics
from .store import Store, iso

logger = logging.getLogger("newsdesk")


def _enabled(topics: list[Topic], keys: list[str]) -> list[Topic]:
    by_key = {t.key: t for t in topics}
    if unknown := [k for k in keys if k not in by_key]:
        raise ValueError(f"没有主题 {unknown}；已配置：{list(by_key)}")
    if off := [k for k in keys if not by_key[k].enabled]:
        raise ValueError(f"主题已关闭：{off}")
    return [t for t in topics if t.enabled and (not keys or t.key in keys)]


def _client(settings: Settings) -> ChatClient:
    return ChatClient(settings.llm_base_url, settings.llm_model, settings.resolved_llm_api_key())


async def _collect(
    settings: Settings, store: Store, topics: list[Topic], rss_only: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """Store new articles; returns the failed sources of each topic."""
    failed = {}
    for key, (rows, reports) in (await fetch_topics(topics, settings, rss_only)).items():
        new = store.add_articles(key, rows, datetime.now(UTC))
        failed[key] = [r for r in reports if "error" in r]
        logger.info(
            "[%s] %d recent articles, %d new, %d/%d sources failed",
            key, len(rows), new, len(failed[key]), len(reports),
        )
    store.prune_articles(datetime.now(UTC) - timedelta(days=settings.article_retention_days))
    return failed


async def _digest(settings: Settings, store: Store, topics: list[Topic]) -> dict[str, str]:
    """Digest pending articles; returns the error of each topic that failed."""
    if not any(store.pending(t.key) for t in topics):
        return {}
    with store.digest_lock():
        llm = _client(settings)
        now = datetime.now(UTC)
        try:
            outcomes = await asyncio.gather(
                *(digest_topic(store, llm, t, now, settings.history_days) for t in topics),
                return_exceptions=True,
            )
        finally:
            await llm.aclose()
    logger.info("LLM usage %s", llm.usage)
    errors = {}
    for topic, outcome in zip(topics, outcomes, strict=True):
        if outcome is not None:
            logger.error("[%s] digest failed", topic.key, exc_info=outcome)
            errors[topic.key] = repr(outcome)
    return errors


async def cmd_fetch(settings: Settings, store: Store, topics: list[Topic]) -> bool:
    settings.resolved_llm_api_key()  # needed only when articles wait too long; fail on day one
    # Feeds drop old entries within hours; Hacker News and Reddit can wait for the next brief.
    failed = await _collect(settings, store, topics, rss_only=True)
    overdue = iso(datetime.now(UTC) - timedelta(hours=settings.auto_digest_hours))
    waiting = [t for t in topics if any(a["first_seen"] < overdue for a in store.pending(t.key))]
    errors = await _digest(settings, store, waiting)
    all_failed = [t.key for t in topics if t.feeds and len(failed[t.key]) == len(t.feeds)]
    if all_failed:
        logger.error("every feed failed for %s", all_failed)
    return not errors and not all_failed


async def cmd_brief(
    settings: Settings, store: Store, topics: list[Topic], window: timedelta
) -> tuple[dict[str, Any], bool]:
    failed = await _collect(settings, store, topics)
    errors = await _digest(settings, store, topics)
    now = datetime.now(UTC)
    report = []
    for t in topics:
        events, older = store.unreported(t.key, now - window)
        report.append(
            {
                "key": t.key,
                "name": t.name,
                "error": errors.get(t.key),
                "failed_sources": failed[t.key],
                "older_unreported": older,
                "events": events,
            }
        )
    return {
        "generated_at": now.astimezone().isoformat(timespec="minutes"),
        "next": "选好后运行 newsdesk pick <id…>：返回链接和前情，并标记为已报",
        "topics": report,
    }, not errors


async def cmd_try(settings: Settings, topic: Topic) -> dict[str, Any]:
    now = datetime.now(UTC)
    [(rows, reports)] = (await fetch_topics([topic], settings)).values()
    articles = [{**r, "first_seen": iso(now)} for r in {r["url"]: r for r in rows}.values()]
    grouped = []
    if articles:
        llm = _client(settings)
        try:
            grouped = await group_articles(llm, topic, articles, now)
        finally:
            await llm.aclose()

    kept = {a for e in grouped if e.keep for a in e.articles}
    for report in reports:
        if "error" not in report:
            own = [i for i, a in enumerate(articles) if a["feed"] == report["source"]]
            report["recent"] = len(own)
            report["kept"] = len(kept.intersection(own))
            report["without_summary"] = sum(not articles[i]["summary"] for i in own)

    def show(keep: bool) -> list[dict[str, Any]]:
        return [
            {
                "title": e.title,
                "facts": e.facts,
                "importance": e.importance,
                "articles": [f"{articles[a]['source']}｜{articles[a]['title']}" for a in e.articles],
            }
            for e in grouped
            if e.keep is keep
        ]

    return {
        "topic": topic.key,
        "enabled": topic.enabled,
        "hours": settings.fetch_hours,
        "sources": reports,
        "kept": show(True),
        "dropped": show(False),
    }


def cmd_skill(target: Path) -> dict[str, Any]:
    path = target.expanduser() / "newsdesk" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        files("newsdesk").joinpath("SKILL.md").read_text(encoding="utf-8"),
        encoding="utf-8", newline="\n",
    )
    return {"written": str(path)}


def _span(text: str) -> timedelta:
    match = re.fullmatch(r"(\d+)([hd])", text)
    if not match:
        raise argparse.ArgumentTypeError("写成 48h 或 7d 这样的形式")
    return timedelta(**{{"h": "hours", "d": "days"}[match[2]]: int(match[1])})


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="newsdesk", description=__doc__,
        epilog="数据目录：环境变量 NEWSDESK_HOME，默认 ~/.newsdesk（topics.toml、.env、news.db）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", help="只抓取 RSS 新文章；由定时任务每 2 小时运行")
    brief = sub.add_parser("brief", help="补抓、整理，列出还没报过的事件")
    brief.add_argument("--since", type=_span, default=_span("48h"), help="默认 48h；如 7d")
    pick = sub.add_parser("pick", help="返回选中事件的链接和前情，并标记为已报")
    pick.add_argument("ids", type=int, nargs="+", metavar="id")
    search = sub.add_parser("search", help="查已有事件，包括已报的；不改变状态")
    search.add_argument("words", nargs="*", help="须全部出现在标题、事实或原文标题里")
    search.add_argument("--since", type=_span, help="如 7d；不填则不限时间")
    search.add_argument("--limit", type=int, default=30)
    for command in (brief, search):
        command.add_argument("--topic", action="append", default=[], help="主题 key，可重复")
    sub.add_parser("try", help="校验配置并试跑一个主题，不入库").add_argument("topic")
    sub.add_parser("skill", help="把 Skill 写到 <目录>/newsdesk/SKILL.md").add_argument(
        "directory", type=Path
    )
    return parser


async def _run(args: argparse.Namespace) -> tuple[Any, bool]:
    """Returns (JSON output or None, success)."""
    if args.command == "skill":
        return cmd_skill(args.directory), True
    home = data_dir()
    settings = Settings.load(home)
    if args.command == "try":
        topic = next((t for t in load_topics(home) if t.key == args.topic), None)
        if topic is None:
            raise ValueError(f"没有主题 {args.topic}")
        return await cmd_try(settings, topic), True
    store = Store(home / "news.db")
    try:
        if args.command == "pick":
            return {"events": store.pick(args.ids, datetime.now(UTC))}, True
        if args.command == "search":
            known = store.topics_with_events() | {t.key for t in load_topics(home)}
            if unknown := set(args.topic) - known:
                raise ValueError(f"没有这些主题：{sorted(unknown)}；已有：{sorted(known)}")
            since = args.since and datetime.now(UTC) - args.since
            events, total = store.search(args.words, args.topic, since, args.limit)
            return {"total": total, "events": events}, True
        topics = load_topics(home)
        if args.command == "fetch":
            return None, await cmd_fetch(settings, store, _enabled(topics, []))
        return await cmd_brief(settings, store, _enabled(topics, args.topic), args.since)
    finally:
        store.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        output, ok = asyncio.run(_run(args))
    except ValueError as exc:
        sys.exit(f"newsdesk: {exc}")
    if output is not None:
        print(json.dumps(output, ensure_ascii=False, indent=1))
    sys.exit(0 if ok else 1)
