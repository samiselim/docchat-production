"""Application settings, loaded from environment variables (12-factor)."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "docchat"
    environment: str = "local"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://docchat:docchat@localhost:5432/docchat"

    # Uploads / ingestion
    max_upload_mb: int = 10
    max_pages: int = 300
    chunk_size: int = 1000
    chunk_overlap: int = 150

    # Embeddings (local, CPU)
    embedding_provider: str = "fastembed"  # fastembed | fake (tests)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str | None = None

    # Retrieval
    top_k: int = 5
    min_score: float = 0.2

    # LLM (provider-agnostic). No key for the chosen provider => mock mode.
    llm_provider: str = "gemini"  # gemini | anthropic | openai | mock
    llm_model: str = ""  # empty => provider default (see app.llm.DEFAULT_MODELS)
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 3
    llm_max_output_tokens: int = 1024
    gemini_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")


@lru_cache
def get_settings() -> Settings:
    return Settings()
