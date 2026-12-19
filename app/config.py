"""Application settings, loaded from environment variables (12-factor)."""

from functools import lru_cache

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
