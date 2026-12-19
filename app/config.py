"""Application settings, loaded from environment variables (12-factor)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "docchat"
    environment: str = "local"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://docchat:docchat@localhost:5432/docchat"


@lru_cache
def get_settings() -> Settings:
    return Settings()
