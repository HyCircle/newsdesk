# AGENTS.md — newsdesk

> 每次工作前先读 `.workflow/kit/discipline.md`（六条常驻纪律 + 脊椎）。

## 项目定位与技术栈

给 agent 用的新闻 CLI：按主题收集新闻，整理成事件 JSON，由用户自己的 agent（首先是 Docker 里的 Hermes）挑选和汇报：
- **Python 3.12+ + uv**，`httpx` + `feedparser` 抓取 RSS 和 Hacker News；Reddit 靠外部命令 `donsetch`（可选）
- **SQLite** 单文件：文章保留 30 天，事件长期保留，供前情追溯
- **LLM**：OpenAI 兼容接口，默认 DeepSeek `deepseek-flash`（思考模式）
- 主题、秘钥和数据库在数据目录（`NEWSDESK_HOME`，默认 `~/.newsdesk`），不在仓库里
- agent 的用法在 `src/newsdesk/SKILL.md`，随包发布；命令或输出变了要同步改它

## 常用命令

```bash
uv sync
uv run pytest
uv run ruff check src tests
# 开发时用仓库内（已忽略）的数据目录和秘钥跑真实流程
NEWSDESK_HOME=data/newsdesk uv run --env-file .env newsdesk brief
```

## 协作与安全约定

- 秘钥只存 `.env`，绝不写入代码或提交。
- 确定性逻辑（URL 规范化、RSS 解析、去重、已报状态、前情链、LLM 输出校验）必须配不依赖外部 API 的单元测试。
- 设计与取舍见 `.workflow/decisions/`，现状见 `.workflow/architecture.md`，待办见 `.workflow/TODO.md`。
