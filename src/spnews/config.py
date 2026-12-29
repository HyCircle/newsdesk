"""Settings from environment / .env, and topic definitions from topics.toml."""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Topic(BaseModel):
    key: str
    name: str
    criteria: str
    feeds: list[str] = Field(min_length=1)
    max_events: int = 12


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-flash"
    llm_api_key: str | None = None
    deepseek_api_key: str | None = None

    timezone: str = "America/Chicago"
    topics_file: Path = PROJECT_ROOT / "topics.toml"
    db_path: Path = PROJECT_ROOT / "data" / "news.db"
    output_dir: Path = PROJECT_ROOT / "data" / "events"

    fetch_hours: int = 48
    history_days: int = 14
    article_retention_days: int = 30

    def resolved_llm_api_key(self) -> str:
        key = self.llm_api_key
        if "deepseek.com" in self.llm_base_url:
            key = self.deepseek_api_key or key
        if not key:
            raise ValueError(f"No API key for {self.llm_base_url}: set LLM_API_KEY in .env")
        return key

    def topics(self) -> list[Topic]:
        data = tomllib.loads(self.topics_file.read_text(encoding="utf-8"))
        return [Topic.model_validate(t) for t in data["topic"]]
