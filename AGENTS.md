# AGENTS.md — ai-sports-news

> 每次工作前先读 `.workflow/kit/discipline.md`（六条常驻纪律 + 脊椎）。

## 项目定位与技术栈

按主题收集新闻，整理成事件 JSON，供用户自己的 agent（Mac mini 上 Docker 里的 Hermes）汇报：
- **Python 3.12 + uv**，`httpx` + `feedparser` 抓取 RSS
- **SQLite** 单文件（`data/news.db`）：文章只为去重，保留 30 天；事件长期保留，供前情追溯
- **LLM**：OpenAI 兼容接口，默认 DeepSeek `deepseek-flash`（思考模式），每个主题每次运行两次调用
- 主题、信源和取舍标准都在 `topics.toml`；用法与输出格式见 `README.md`

## 常用命令

```bash
uv sync
uv run pytest
uv run ruff check src tests
uv run spnews fetch   # 只收集新文章
uv run spnews run     # 收集并输出当天事件 JSON
```

## 协作与安全约定

- 秘钥与连接串仅存 `.env`，绝不写入代码或提交。
- 确定性逻辑（URL 规范化、RSS 解析、去重、前情链、LLM 输出校验）必须配不依赖外部 API 的单元测试。
- 架构与模块边界见 `.workflow/architecture.md`。
