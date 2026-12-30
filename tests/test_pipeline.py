"""Offline tests through the CLI commands: real parsing, SQLite and LLM-reply handling; only HTTP
is faked."""

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from newsdesk import cli, reddit
from newsdesk.config import HackerNews, Reddit, Settings, load_topics
from newsdesk.feeds import canonicalize_url, parse_feed
from newsdesk.llm import ChatClient
from newsdesk.sources import fetch_topics
from newsdesk.store import Store

RSS = b"""<rss version="2.0"><channel><title>Example</title>
<item><title>Boss &amp;amp; team split</title><link>https://example.com/a?utm_source=rss&amp;id=1</link>
  <description>&lt;p&gt;He &lt;b&gt;left&lt;/b&gt;.&lt;/p&gt;</description><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Via aggregator</title><link>https://news.google.com/rss/articles/X</link>
  <source url="https://bbc.com">BBC</source><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Old</title><link>https://example.com/old</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>Clip</title><link>https://example.com/watch/video/1</link><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Broken</title><link>https://www.bbc.co.ukundefined</link></item>
</channel></rss>"""

TOPICS = """
[[topic]]
key = "f1"
name = "F1"
enabled = true
keep = "重要的"
drop = "预测"
feeds = ["https://a.test/rss", "https://b.test/rss"]
[[topic]]
key = "paused"
name = "暂停的"
enabled = false
keep = "重要的"
drop = "预测"
feeds = ["https://paused.test/rss"]
"""


class World:
    """Fake feeds and LLM around the real commands."""

    def __init__(self, home, monkeypatch):
        (home / "topics.toml").write_text(TOPICS, encoding="utf-8")
        self.settings = Settings(_env_file=None, llm_api_key="k", llm_base_url="https://llm.test")
        self.topics = load_topics(home)
        self.store = Store(home / "news.db")
        self.items: dict[str, list[tuple[str, str]]] = {}  # host -> [(path, title)]
        self.stories: list[dict] = []
        self.replies: list[dict] = []
        self.prompts: list[str] = []
        self.fetched: list[str] = []
        transport = httpx.MockTransport(self.handle)
        monkeypatch.setattr(cli, "_client", lambda s: ChatClient(s.llm_base_url, "m", "k", transport))
        monkeypatch.setattr(cli, "fetch_topics", lambda *a: fetch_topics(*a, transport=transport))

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "llm.test":
            self.prompts.append(json.loads(request.content)["messages"][-1]["content"])
            content = json.dumps(self.replies.pop(0))
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        self.fetched.append(host)
        if host == "hn.algolia.com":
            assert "points>=50" in request.url.params["numericFilters"]
            return httpx.Response(200, json={"hits": self.stories})
        if host not in self.items:
            return httpx.Response(502)
        date = format_datetime(datetime.now(UTC))
        items = "".join(
            f"<item><title>{title}</title><link>https://{host}/{path}</link>"
            f"<pubDate>{date}</pubDate></item>"
            for path, title in self.items[host]
        )
        return httpx.Response(
            200, text=f"<rss version='2.0'><channel><title>{host}</title>{items}</channel></rss>"
        )

    async def brief(self, *replies: dict, since=timedelta(hours=48)) -> dict:
        self.replies = list(replies)
        report, _ = await cli.cmd_brief(
            self.settings, self.store, cli._enabled(self.topics, []), since
        )
        assert self.replies == []
        [topic] = report["topics"]
        return topic

    async def fetch(self, *replies: dict) -> bool:
        self.replies = list(replies)
        ok = await cli.cmd_fetch(self.settings, self.store, cli._enabled(self.topics, []))
        assert self.replies == []
        return ok

    def age(self, table: str, column: str, hours: int) -> None:
        stamp = (datetime.now(UTC) - timedelta(hours=hours)).isoformat(timespec="seconds")
        with self.store.db:
            self.store.db.execute(f"UPDATE {table} SET {column} = ?", (stamp,))


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.store.close()


def grouped(*events: dict) -> dict:
    return {"events": list(events)}


def event(title: str, *articles: int, importance="medium", keep=True) -> dict:
    return {
        "title": title, "facts": "事实", "importance": importance, "keep": keep,
        "articles": list(articles),
    }


def related(*links: tuple) -> dict:
    keys = ("event", "kind", "target", "importance")
    return {"links": [dict(zip(keys, (*link, None, None), strict=False)) for link in links]}


def test_canonicalize_url():
    assert canonicalize_url("https://X.com/a?at_medium=RSS&id=1#top") == "https://x.com/a?id=1"
    assert canonicalize_url("https://www.bbc.co.ukundefined") is None
    assert canonicalize_url("javascript:alert(1)") is None


def test_parse_feed_keeps_only_recent_valid_articles():
    rows, stats = parse_feed(RSS, datetime(2026, 12, 27, tzinfo=UTC))
    assert [(r["url"], r["title"], r["summary"], r["source"]) for r in rows] == [
        ("https://example.com/a?id=1", "Boss & team split", "He left .", "example.com"),
        ("https://news.google.com/rss/articles/X", "Via aggregator", "", "BBC"),
    ]
    assert stats == {"entries": 5, "span_hours": 672.0}


def test_web_page_is_not_an_empty_feed():
    with pytest.raises(ValueError, match="RSS"):
        parse_feed(b"<html><body>Log in</body></html>", datetime.now(UTC))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("enabled = true\n", "", "enabled"),
        ('name = "F1"', 'name = "F1"\nmax_events = 3', "max_events"),
        ('key = "paused"', 'key = "f1"', "重复"),
        ('name = "F1"', "name = F1", "topics.toml"),
        ('feeds = ["https://paused.test/rss"]', "", "至少要有一项"),
    ],
)
def test_bad_topics_file_is_rejected(tmp_path, old, new, message):
    (tmp_path / "topics.toml").write_text(TOPICS.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_topics(tmp_path)


async def test_brief_then_pick_reports_each_event_once(world):
    world.items = {"a.test": [("1", "one"), ("2", "two")]}
    topic = await world.brief(grouped(event("事件甲", 0), event("事件乙", 1, importance="high")))
    assert [e["title"] for e in topic["events"]] == ["事件乙", "事件甲"]
    assert "links" not in topic["events"][0]
    assert [f["source"] for f in topic["failed_sources"]] == ["https://b.test/rss"]
    assert "paused.test" not in world.fetched

    chosen = topic["events"][0]["id"]
    [picked] = world.store.pick([chosen], datetime.now(UTC))
    assert picked["links"][0]["url"].startswith("https://a.test/")
    assert picked["last_reported_at"] is None
    # No new articles: no LLM call, and the event left over is still offered.
    assert [e["title"] for e in (await world.brief())["events"]] == ["事件甲"]
    [again] = world.store.pick([chosen], datetime.now(UTC))
    assert again["last_reported_at"] is not None


async def test_unknown_id_marks_nothing(world):
    world.items = {"a.test": [("1", "one")]}
    [e] = (await world.brief(grouped(event("事件甲", 0))))["events"]
    with pytest.raises(ValueError, match="999"):
        world.store.pick([e["id"], 999], datetime.now(UTC))
    assert len((await world.brief())["events"]) == 1


async def test_repeat_raises_the_original_and_progress_links_back(world):
    world.items = {"a.test": [("1", "one")]}
    [first] = (await world.brief(grouped(event("事件甲", 0, importance="low"))))["events"]

    world.items = {"b.test": [("2", "same story"), ("3", "next step"), ("4", "noise")]}
    topic = await world.brief(
        grouped(event("甲又报", 0), event("甲的后续", 1, keep=False), event("杂讯", 2, keep=False)),
        related((0, "repeat", first["id"], "high"), (1, "progress", first["id"]), (2, "new")),
    )
    raised, follow_up = topic["events"]
    assert (raised["id"], raised["importance"], raised["importance_was"]) == (
        first["id"], "high", "low",
    )
    assert raised["sources"] == ["a.test", "b.test"]
    assert (follow_up["title"], follow_up["is_follow_up"]) == ("甲的后续", True)
    [full] = world.store.pick([follow_up["id"]], datetime.now(UTC))
    assert [h["title"] for h in full["history"]] == ["事件甲"]

    # A later, weaker repeat never lowers importance, and a reported event stays reported.
    world.store.pick([first["id"]], datetime.now(UTC))
    world.items = {"b.test": [("5", "again")]}
    topic = await world.brief(
        grouped(event("甲再报", 0)), related((0, "repeat", first["id"], "low"))
    )
    assert topic["events"] == []
    [found], total = world.store.search(["事件甲", "again"], ["f1"], None, 10)
    assert (found["importance"], total) == ("high", 1)


async def test_window_hides_old_events_but_counts_them(world):
    world.items = {"a.test": [("1", "one")]}
    await world.brief(grouped(event("事件甲", 0)))
    world.age("events", "updated_at", 72)
    topic = await world.brief()
    assert (topic["events"], topic["older_unreported"]) == ([], 1)
    assert len((await world.brief(since=timedelta(days=7)))["events"]) == 1


async def test_fetch_digests_only_overdue_topics(world):
    world.items = {"a.test": [("1", "one")]}
    assert await world.fetch()  # would fail on any LLM call: no reply is queued
    world.age("articles", "first_seen", 25)
    assert await world.fetch(grouped(event("事件甲", 0)))
    assert [e["title"] for e in (await world.brief())["events"]] == ["事件甲"]
    world.items = {}
    assert not await world.fetch()  # every feed down is a failure


async def test_invalid_reply_is_retried_then_left_pending(world):
    world.items = {"a.test": [("1", "one")]}
    bad = grouped(event("事件错", 7))
    topic = await world.brief(bad, bad)
    assert "Grouping" in topic["error"]
    assert "缺 [0]" in world.prompts[1]
    topic = await world.brief(bad, grouped(event("事件对", 0)))
    assert (topic["error"], [e["title"] for e in topic["events"]]) == (None, ["事件对"])


async def test_try_shows_kept_and_dropped_without_storing(world):
    world.items = {"paused.test": [("1", "one"), ("2", "two")]}
    world.replies = [grouped(event("事件留", 0), event("事件丢", 1, keep=False))]
    result = await cli.cmd_try(world.settings, world.topics[1])
    assert [e["title"] for e in result["kept"]] == ["事件留"]
    assert [e["title"] for e in result["dropped"]] == ["事件丢"]
    [feed] = result["sources"]
    assert (feed["recent"], feed["kept"], feed["without_summary"]) == (2, 1, 2)
    assert world.store.pending("paused") == []


# Lines as printed by donsetch 5.5.9 for old.reddit.com.
REDDIT_PAGE = """https://www.reddit.com/r/LocalLLaMA/top/?t=day

# reddit (3 items)

- [MiniCPM-o 5.5 just dropped [35B]](https://www.reddit.com/r/LocalLLaMA/comments/1ywik73/minicpmo_55/) — (huggingface.co) · 623 pts · u/a-b · 108 comments
- [Mistral 5 Nano getting tired](https://www.reddit.com/r/LocalLLaMA/comments/1ywc229/mistral_5/) — 100 pts · u/c
- [96GB consumer card?](https://www.reddit.com/r/LocalLLaMA/comments/1yw4x02/96gb/) — 87 pts · u/d · 121 comments"""


async def test_brief_reads_hacker_news_and_reddit_but_fetch_only_rss(world, monkeypatch):
    pages = [{"ok": True, "content": REDDIT_PAGE}]

    async def donsetch(command, url):
        assert url == "https://old.reddit.com/r/LocalLLaMA/top/?t=day"
        return pages.pop(0)

    monkeypatch.setattr(reddit, "_donsetch", donsetch)
    topic = world.topics[0]
    topic.hackernews = [HackerNews(min_points=50)]
    topic.reddit = [Reddit(sub="LocalLLaMA", min_score=100)]
    now = int(datetime.now(UTC).timestamp())
    world.stories = [
        {"objectID": "1", "title": "Linked", "url": "https://www.x.org/p?utm_source=hn",
         "points": 80, "num_comments": 3, "created_at_i": now},
        {"objectID": "2", "title": "Ask HN", "points": 60, "created_at_i": now},
    ]
    world.items = {"a.test": [("1", "one")]}
    assert await world.fetch()
    assert (len(world.store.pending("f1")), len(pages)) == (1, 1)
    assert "hn.algolia.com" not in world.fetched

    report = await world.brief(grouped(event("事件甲", 0, 1, 2, 3, 4)))
    assert [f["source"] for f in report["failed_sources"]] == ["https://b.test/rss"]
    [found], _ = world.store.search([], ["f1"], None, 10)
    assert {(x["url"], x["title"], x["source"]) for x in found["links"]} == {
        ("https://a.test/1", "one", "a.test"),
        ("https://www.x.org/p", "Linked", "x.org"),
        ("https://news.ycombinator.com/item?id=2", "Ask HN", "news.ycombinator.com"),
        ("https://www.reddit.com/r/LocalLLaMA/comments/1ywik73/minicpmo_55/",
         "MiniCPM-o 5.5 just dropped [35B]", "r/LocalLLaMA"),
        ("https://www.reddit.com/r/LocalLLaMA/comments/1ywc229/mistral_5/",
         "Mistral 5 Nano getting tired", "r/LocalLLaMA"),
    }

    # A wall or an unknown page layout is a failed source, not a quiet day.
    pages[:] = [{"ok": False, "error": {"message": "bot wall"}}]
    assert "bot wall" in (await world.brief())["failed_sources"][-1]["error"]
    pages[:] = [{"ok": True, "content": "# r/x\n\n1. **Title** · 1 pts"}]
    assert "reddit:LocalLLaMA" in [f["source"] for f in (await world.brief())["failed_sources"]]


async def test_reddit_without_donsetch_fails_only_that_source(world):
    world.settings.donsetch_path = "no-such-donsetch"
    world.topics[0].reddit = [Reddit(sub="x", min_score=1)]
    world.items = {"a.test": [("1", "one")], "b.test": []}
    report = await world.brief(grouped(event("事件甲", 0)))
    [failed] = report["failed_sources"]
    assert "DONSETCH_PATH" in failed["error"]
    assert len(report["events"]) == 1


def test_only_one_digest_runs_at_a_time(tmp_path, monkeypatch):
    monkeypatch.setattr("newsdesk.store._LOCK_TIMEOUT", 0.1)
    first, second = Store(tmp_path / "news.db"), Store(tmp_path / "news.db")
    with first.digest_lock(), pytest.raises(Exception, match="locked"), second.digest_lock():
        pass
    with second.digest_lock():
        pass
    first.close()
    second.close()
