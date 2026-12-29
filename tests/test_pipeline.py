"""Offline tests: real feed parsing, SQLite and LLM-reply handling; only HTTP is faked."""

import json
from datetime import UTC, date, datetime

import httpx
import pytest

from spnews.config import Topic
from spnews.digest import digest_topic
from spnews.feeds import canonicalize_url, parse_feed
from spnews.llm import ChatClient
from spnews.store import Store

TOPIC = Topic(key="f1", name="F1", criteria="留重要的", feeds=["https://example.com/rss"], max_events=5)

RSS = b"""<rss version="2.0"><channel><title>Example</title>
<item><title>Boss &amp;amp; team split</title><link>https://example.com/a?utm_source=rss&amp;id=1</link>
  <description>&lt;p&gt;He &lt;b&gt;left&lt;/b&gt;.&lt;/p&gt;</description><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Old</title><link>https://example.com/old</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>Clip</title><link>https://example.com/watch/video/1</link><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Broken</title><link>https://www.bbc.co.ukundefined</link></item>
</channel></rss>"""


def article(url: str, title: str) -> dict:
    return {"url": url, "source": "S", "title": title, "summary": "", "published_at": None}


def llm_replying(*replies: dict) -> tuple[ChatClient, list[dict]]:
    requests, queue = [], list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        content = json.dumps(queue.pop(0))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return ChatClient("https://llm.test", "m", "k", httpx.MockTransport(handler)), requests


def event(title: str, *articles: int) -> dict:
    return {"title": title, "facts": "事实", "importance": "medium", "articles": list(articles)}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "news.db")
    yield s
    s.close()


def test_canonicalize_url():
    assert canonicalize_url("https://X.com/a?at_medium=RSS&id=1#top") == "https://x.com/a?id=1"
    assert canonicalize_url("https://www.bbc.co.ukundefined") is None
    assert canonicalize_url("javascript:alert(1)") is None


def test_parse_feed_keeps_only_recent_valid_articles():
    rows = parse_feed(RSS, "https://example.com/rss", datetime(2026, 12, 27, tzinfo=UTC))
    assert [(r["url"], r["title"], r["summary"], r["source"]) for r in rows] == [
        ("https://example.com/a?id=1", "Boss & team split", "He left .", "Example")
    ]


async def test_events_link_back_through_history(store):
    days = [date(2026, 12, 26), date(2026, 12, 27), date(2026, 12, 28)]
    for n, day in enumerate(days, start=1):
        assert store.add_articles("f1", [article(f"https://e.com/{n}", f"t{n}")]) == 1
        replies = [{"events": [event(f"事件{n}", 0)]}]
        if n > 1:
            replies.append({"links": [{"event": 0, "parent_id": n - 1}]})
        llm, _ = llm_replying(*replies)
        await digest_topic(store, llm, TOPIC, day, history_days=14)

    [latest] = store.events_on("f1", days[-1])
    assert [h["title"] for h in latest["history"]] == ["事件2", "事件1"]
    assert latest["links"][0]["url"] == "https://e.com/3"
    # The same article arriving again is neither new nor pending.
    assert store.add_articles("f1", [article("https://e.com/3", "t3")]) == 0
    assert store.pending("f1") == []


async def test_invalid_reply_is_retried_with_the_error(store):
    store.add_articles("f1", [article("https://e.com/1", "t1")])
    llm, requests = llm_replying({"events": [event("错误事件", 7)]}, {"events": [event("正确事件", 0)]})
    await digest_topic(store, llm, TOPIC, date(2026, 12, 28), history_days=14)
    assert "不存在的编号" in requests[1]["messages"][-1]["content"]
    assert [e["title"] for e in store.events_on("f1", date(2026, 12, 28))] == ["正确事件"]


async def test_failed_digest_leaves_articles_pending(store):
    store.add_articles("f1", [article("https://e.com/1", "t1")])
    llm, _ = llm_replying({"events": [event("错误事件", 7)]}, {"events": [event("错误事件", 7)]})
    with pytest.raises(RuntimeError):
        await digest_topic(store, llm, TOPIC, date(2026, 12, 28), history_days=14)
    assert len(store.pending("f1")) == 1
    assert store.events_on("f1", date(2026, 12, 28)) == []
