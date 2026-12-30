# newsdesk

给 agent 用的新闻工具：按主题收集新闻，整理成去重、能追溯前情的事件，以 JSON 输出。

你对自己的 agent 说想关注什么，它用 newsdesk 建主题、收集、挑选，再按你要的频率和风格汇报。

```text
fetch（定时）   RSS → 去重 → 存下文章
brief           补抓 RSS，加上 Hacker News 和 Reddit → LLM 合并与筛选 → LLM 对照历史 → 列出没报过的事件
pick            取选中事件的链接和前情，标记为已报
```

## 安装（写给 agent）

把这一节交给 agent，它可以照着装完。需要 Python 3.12 以上。

1. **选数据目录**：放主题、秘钥和数据库。默认 `~/.newsdesk`。在容器里要选会保留的目录，并让 `NEWSDESK_HOME` 指向它，定时任务的环境也要有这个变量。
2. **安装程序**：
   ```bash
   uv tool install git+https://github.com/HyCircle/newsdesk
   ```
   没有 uv 时用虚拟环境，同样放在会保留的目录，再把命令链接到 PATH 里：
   ```bash
   python3 -m venv <目录>/newsdesk-venv
   <目录>/newsdesk-venv/bin/pip install git+https://github.com/HyCircle/newsdesk
   ln -s <目录>/newsdesk-venv/bin/newsdesk <PATH 里的目录>/newsdesk
   ```
3. **配置 LLM**：任何 OpenAI 兼容接口都行，默认 DeepSeek。把 `DEEPSEEK_API_KEY=…` 写进数据目录的 `.env`；秘钥由用户提供，或经用户同意从现有环境里复制，不要显示出来。只放在环境变量里不够：有的 harness 运行定时任务时会去掉秘钥。换其他服务时写 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`，见 [.env.example](.env.example)。
   要用 Reddit 源时，另装 [donsetch](https://github.com/dondai44423/donsetch)（没有它，RSS 和 Hacker News 照常可用）。定时任务的 PATH 里没有它时，在 `.env` 写 `DONSETCH_PATH=完整路径`。
4. **安装 Skill**：`newsdesk skill <你的 skills 目录>`，写出 `<skills 目录>/newsdesk/SKILL.md`。
5. **和用户定主题**：读刚装好的 Skill，按「新建」一节做，写法参考 [topics.example.toml](topics.example.toml)。用户要确认两次：先确认分几个主题、各自看什么和不看什么，再看过试跑的实例后确认启用。
6. **试播一次**：问清播报的时间、条数和风格，按 Skill「汇报新闻」写出一条真实的播报给用户看，改到用户确认。`brief` 里有 `error` 时先解决。
7. **建定时任务**：每 2 小时运行 `newsdesk fetch`；播报任务按刚确认的时间和样式建。没有定时功能的 agent 用系统的 cron、launchd 或任务计划。让收集任务实际触发一次，确认退出码是 0。
8. **告诉用户结果**：有哪些主题和信源、什么时候播报，以及想调整时直接说就行。

更新：重新运行第 2 步（uv 加 `--force`，pip 加 `--force-reinstall`）和第 4 步。

## 命令

命令说明、主题格式和播报做法都在 [SKILL.md](src/newsdesk/SKILL.md)。`newsdesk <命令> --help` 有全部参数。结果输出到 stdout，日志输出到 stderr。

`brief` 的输出：

```jsonc
{
  "generated_at": "…",
  "topics": [{
    "key": "f1", "name": "F1",
    "error": null,               // 整理失败的原因；文章留到下次
    "failed_sources": [],
    "older_unreported": 3,       // 时间范围之外还没报过的
    "events": [{
      "id": 12, "title": "…", "facts": "…",
      "importance": "high",
      "importance_was": "low",   // 只在后来升高时出现
      "sources": ["bbc.co.uk", "the-race.com"],
      "first_published": "…", "updated_at": "…",
      "is_follow_up": true
    }]
  }]
}
```

`pick` 和 `search` 的事件另有 `topic`、`last_reported_at`、`history`（前情，新到旧）和 `links`。

## 开发

```bash
uv sync
uv run pytest
uv run ruff check src tests
```

[MIT License](LICENSE)
