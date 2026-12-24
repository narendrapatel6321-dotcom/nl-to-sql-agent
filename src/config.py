"""Settings from .env and a provider-agnostic LLM client."""
from __future__ import annotations

import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from openai import OpenAI
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_s: float = 60
    llm_max_retries: int = 4

    db_path: Path = Path("data/olist.duckdb")
    db_memory_limit: str = "1GB"
    db_threads: int = 2
    db_max_temp_size: str = "1GB"
    query_timeout_s: float = 15
    max_rows: int = 500

    @property
    def db_file(self) -> Path:
        return self.db_path if self.db_path.is_absolute() else ROOT / self.db_path


@lru_cache
def get_settings() -> Settings:
    return Settings()


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_s: float  # includes any retry waits


class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> LLMResponse: ...


class OpenAICompatibleClient:
    """The openai SDK retries 408/409/429/5xx and connection errors
    with jittered exponential backoff, so there is no custom retry loop."""

    def __init__(self, settings: Settings | None = None):
        s = settings or get_settings()
        missing = [
            name
            for name, value in {
                "LLM_BASE_URL": s.llm_base_url,
                "LLM_API_KEY": s.llm_api_key.get_secret_value(),
                "LLM_MODEL": s.llm_model,
            }.items()
            if not value
        ]
        if missing:
            raise ValueError(f"Missing in .env: {', '.join(missing)}")
        self.model = s.llm_model
        self._client = OpenAI(
            base_url=s.llm_base_url,
            api_key=s.llm_api_key.get_secret_value(),
            timeout=s.llm_timeout_s,
            max_retries=s.llm_max_retries,
        )

    def complete(self, system: str, user: str) -> LLMResponse:
        start = time.perf_counter()
        r = self._client.chat.completions.create(
            model=self.model,
            temperature=0,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        usage = r.usage
        return LLMResponse(
            text=r.choices[0].message.content or "",
            model=r.model,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            latency_s=time.perf_counter() - start,
        )


class LazyLLMClient:
    """Reads .env on the first call, so importing a module or listing MCP tools needs no key."""

    def __init__(self) -> None:
        self._client: OpenAICompatibleClient | None = None

    def complete(self, system: str, user: str) -> LLMResponse:
        if self._client is None:
            self._client = OpenAICompatibleClient()
        return self._client.complete(system, user)
