"""Today's top posts of a subreddit, read through the donsetch command.

Reddit closed its feeds and refuses plain HTTP clients; donsetch is a separate program that the
user installs and keeps up to date.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from typing import Any

# - [title](permalink) — (domain) · 1,234 pts · u/author · 56 comments
_POST_RE = re.compile(
    r"^- \[(?P<title>.+)\]\((?P<url>https://www\.reddit\.com/r/\w+/comments/[^\s)]+)\) — (?P<rest>.*)$",
    re.MULTILINE,
)
_SCORE_RE = re.compile(r"(\d+) pts")
_COMMENTS_RE = re.compile(r"(\d+) comments?")


async def _donsetch(command: str, url: str) -> dict[str, Any]:
    path = shutil.which(command)
    if path is None:
        raise ValueError(f"找不到 {command}：Reddit 源需要它，装好后把 DONSETCH_PATH 设为完整路径")
    process = await asyncio.create_subprocess_exec(
        path, "fetch", url, "--links=urls", "--max-chars", "60000", "--deadline-ms", "30000", "--json",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    return json.loads(stdout)


async def fetch_top(
    command: str, sub: str, min_score: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Posts of the last day with at least min_score. The page gives no posting time."""
    # www.reddit.com lists only three posts without JavaScript.
    page = await _donsetch(command, f"https://old.reddit.com/r/{sub}/top/?t=day")
    if not page["ok"]:
        raise ValueError(page["error"]["message"])
    posts = list(_POST_RE.finditer(page["content"]))
    if not posts:
        raise ValueError("没有读到带链接的帖子：版块当天帖子太少，或 donsetch 的输出格式变了")
    rows = []
    for post in posts:
        score = _SCORE_RE.search(post["rest"])
        if score is None or int(score[1]) < min_score:
            continue
        comments = _COMMENTS_RE.search(post["rest"])
        rows.append(
            {
                "url": post["url"],
                "source": f"r/{sub}",
                "title": post["title"],
                "summary": f"Reddit {score[1]} 分，{comments[1] if comments else 0} 条评论",
                "published_at": None,
            }
        )
    return rows, {"entries": len(posts)}
