"""Minimal OpenAI-compatible chat client returning schema-validated JSON."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

logger = logging.getLogger("newsdesk.llm")

T = TypeVar("T", bound=BaseModel)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
_ATTEMPTS = 3


class ChatClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model = model
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=15.0),
            headers={"Authorization": f"Bearer {api_key}"},
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _post(self, payload: dict[str, Any]) -> str:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                resp = await self._http.post(self.url, json=payload)
                if resp.status_code not in _RETRYABLE_STATUS or attempt == _ATTEMPTS:
                    break
                reason = f"HTTP {resp.status_code}"
            except httpx.TransportError as exc:
                if attempt == _ATTEMPTS:
                    raise
                reason = repr(exc)
            logger.warning("LLM %s (attempt %d/%d), retrying", reason, attempt, _ATTEMPTS)
            await asyncio.sleep(1.5 * 2**attempt)
        resp.raise_for_status()
        data = resp.json()
        self.usage["calls"] += 1
        for key in ("prompt_tokens", "completion_tokens"):
            self.usage[key] += data.get("usage", {}).get(key, 0)
        return data["choices"][0]["message"].get("content") or ""

    async def chat_json(
        self, system: str, user: str, schema: type[T], check: Callable[[T], None]
    ) -> T:
        """Validate the reply with schema and check (raises ValueError).

        One retry carries the exact error back to the model; a second failure raises.
        """
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        for attempt in (1, 2):
            raw = await self._post(
                {
                    "model": self.model,
                    "messages": messages,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                }
            )
            try:
                result = schema.model_validate(json.loads(raw))
                check(result)
                return result
            except ValueError as exc:  # JSONDecodeError and ValidationError are ValueErrors
                error = str(exc)[:600]
                logger.warning("%s rejected (attempt %d/2): %s", schema.__name__, attempt, error)
                messages += [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"输出未通过校验：{error}\n请修正后重新输出完整 JSON。"},
                ]
        raise RuntimeError(f"{schema.__name__} invalid after retry: {error}")
