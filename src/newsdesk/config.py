"""Data directory, settings from environment / .env, and topics from topics.toml."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def data_dir() -> Path:
    return Path(os.environ.get("NEWSDESK_HOME") or "~/.newsdesk").expanduser()


class HackerNews(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = ""  # empty: the whole site
    min_points: int = Field(ge=1)


class Reddit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sub: str = Field(pattern=r"^\w+$")
    min_score: int = Field(ge=1)


class Topic(BaseModel):
    # A misspelled field must fail loudly: agents edit this file by hand.
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str
    enabled: bool
    keep: str = Field(min_length=2)
    drop: str = Field(min_length=2)
    feeds: list[HttpUrl] = []
    hackernews: list[HackerNews] = []
    reddit: list[Reddit] = []

    @model_validator(mode="after")
    def _has_source(self) -> Topic:
        if not (self.feeds or self.hackernews or self.reddit):
            raise ValueError("feeds、hackernews、reddit 至少要有一项")
        return self


class TopicsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: list[Topic] = []

    @model_validator(mode="after")
    def _unique_keys(self) -> TopicsFile:
        keys = [t.key for t in self.topic]
        if dupes := {k for k in keys if keys.count(k) > 1}:
            raise ValueError(f"主题 key 重复：{sorted(dupes)}")
        return self


def load_topics(home: Path) -> list[Topic]:
    path = home / "topics.toml"
    if not path.exists():
        raise ValueError(f"还没有主题配置：{path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return TopicsFile.model_validate(data).topic
    except ValueError as exc:  # TOMLDecodeError and ValidationError are ValueErrors
        raise ValueError(f"{path} 有错误：{exc}") from exc


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file_encoding="utf-8", extra="ignore")

    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-flash"
    llm_api_key: str | None = None
    deepseek_api_key: str | None = None

    donsetch_path: str = "donsetch"

    fetch_hours: int = 48
    history_days: int = 14
    article_retention_days: int = 30
    auto_digest_hours: int = 24

    @classmethod
    def load(cls, home: Path) -> Settings:
        return cls(_env_file=home / ".env")

    def resolved_llm_api_key(self) -> str:
        key = self.llm_api_key
        if "deepseek.com" in self.llm_base_url:
            key = self.deepseek_api_key or key
        if not key:
            raise ValueError(
                f"没有 {self.llm_base_url} 的秘钥：在 {data_dir() / '.env'} 或环境变量里设置"
                " DEEPSEEK_API_KEY 或 LLM_API_KEY"
            )
        return key
