from functools import lru_cache

from psycopg.conninfo import conninfo_to_dict
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Databases: always connect with the read-only role, never with the owner.
    # Either one DATABASE_URL, or DATASETS as JSON: {"chinook": "postgresql://...", "financial": "..."}.
    # The first entry of DATASETS is the default dataset.
    database_url: str = "postgresql://nlq_readonly:nlq_readonly@localhost:5432/chinook"
    datasets: dict[str, str] = {}
    schema_name: str = "public"
    include_glossary: bool = True
    max_rows: int = 200
    statement_timeout_ms: int = 15000

    # LLM: any OpenAI-compatible endpoint (Ollama, vLLM, Azure OpenAI gateway, ...).
    llm_base_url: str = "http://localhost:11434/v1"
    llm_model: str = "qwen2.5:7b-instruct"
    llm_api_key: str = "ollama"
    llm_timeout_s: float = 120.0
    max_steps: int = 6
    # Rows echoed back to the model per tool call (the UI still gets up to max_rows).
    model_rows: int = 30

    # API: optional shared key and CORS origins (comma separated).
    api_key: str | None = None
    cors_origins: str = "http://localhost:5173"

    def dataset_urls(self) -> dict[str, str]:
        """Dataset name -> connection URL. Without DATASETS, the name is DATABASE_URL's dbname."""
        if self.datasets:
            return dict(self.datasets)
        name = conninfo_to_dict(self.database_url).get("dbname") or "default"
        return {str(name): self.database_url}

    @field_validator("api_key")
    @classmethod
    def blank_api_key_means_disabled(cls, value: str | None) -> str | None:
        # docker compose passes API_KEY="" when it is unset; treat that as "no key required".
        return value or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
