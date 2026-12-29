# spnews

按主题收集新闻，整理成去重、可追溯前情的事件，以 JSON 交给 agent 汇报。

```text
RSS → 去重（SQLite）→ LLM 合并与筛选 → LLM 判断前情 → data/events/YYYY-MM-DD.json
```

## 使用

```bash
uv sync
cp .env.example .env     # 填入 DEEPSEEK_API_KEY
uv run spnews fetch      # 只收集新文章；有的源只保留最近 10 条，宜每几小时跑一次
uv run spnews run        # 收集，并把当天事件写成 JSON
```

`run` 可以一天跑多次：每次只处理新文章，当天文件包含当天全部事件。有主题失败时退出码为 1，该主题的文章留到下次处理。

## 主题

在 `topics.toml` 里增删主题。每个主题包含信源 `feeds`、用自然语言写的取舍标准 `criteria` 和每次运行的事件上限 `max_events`。

## 输出

```jsonc
{
  "date": "2026-12-28",
  "generated_at": "…",            // 判断数据是否过期
  "topics": [{
    "key": "f1", "name": "F1",
    "error": null,                // 该主题本次失败的原因
    "failed_feeds": [],           // 本次没抓到的源
    "events": [{
      "id": 1, "title": "…", "facts": "…",
      "importance": "high|medium|low",
      "history": [{"id": 0, "date": "…", "title": "…", "facts": "…"}],  // 前情，新到旧
      "links": [{"source": "…", "title": "…", "url": "…", "published_at": "…"}]
    }]
  }]
}
```

## 开发

```bash
uv run pytest
uv run ruff check src tests
```

[MIT License](LICENSE)
