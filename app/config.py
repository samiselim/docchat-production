"""Application settings, loaded from environment variables (12-factor)."""

from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "docchat"
    environment: str = "local"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://docchat:docchat@localhost:5432/docchat"

    # Auth: single admin password. Empty => auth disabled (refused in production).
    admin_password: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    session_max_age_s: int = 7 * 24 * 3600

    # Rate limits (per client IP, sliding window)
    rate_limit: str = "30/minute"
    login_rate_limit: str = "5/minute"

    # Guest mode (anonymous, temporary, isolated sessions). Disabled by default.
    guest_mode_enabled: bool = False
    guest_session_ttl_minutes: int = Field(default=30, ge=5, le=1440)
    guest_max_documents: int = Field(default=2, ge=1, le=50)
    guest_max_upload_mb: int = Field(default=5, ge=1, le=100)
    guest_max_questions: int = Field(default=10, ge=1, le=1000)
    guest_max_sessions_per_ip_per_day: int = Field(default=10, ge=1, le=10000)
    guest_global_daily_questions: int = Field(default=100, ge=1, le=1_000_000)
    guest_max_concurrent_processing: int = Field(default=2, ge=1, le=32)
    guest_max_pages: int = Field(default=20, ge=1, le=1000)
    guest_max_chunks: int = Field(default=120, ge=1, le=10000)
    guest_max_output_tokens: int = Field(default=512, ge=64, le=8192)
    guest_cleanup_interval_minutes: int = Field(default=15, ge=1, le=1440)
    guest_demo_enabled: bool = True  # built-in sample document for guests

    # Uploads / ingestion
    max_upload_mb: int = 10
    max_pages: int = 300
    # Text sections (chunks) per document: bounds embedding time and memory.
    max_chunks: int = Field(default=3000, ge=1, le=100_000)
    # Wall-clock budget for PDF text extraction, checked between pages.
    pdf_extract_timeout_s: int = Field(default=90, ge=5, le=1800)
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

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"prod", "production"}

    @model_validator(mode="after")
    def _guest_guards(self) -> "Settings":
        # Without an admin password every visitor is already the admin; guest isolation would be
        # meaningless, so refuse the combination outright.
        if self.guest_mode_enabled and not self.admin_password.get_secret_value():
            raise ValueError("GUEST_MODE_ENABLED=true requires ADMIN_PASSWORD to be set")
        if self.guest_max_upload_mb > self.max_upload_mb:
            raise ValueError("GUEST_MAX_UPLOAD_MB cannot exceed MAX_UPLOAD_MB")
        if self.guest_max_pages > self.max_pages:
            raise ValueError("GUEST_MAX_PAGES cannot exceed MAX_PAGES")
        if self.guest_max_chunks > self.max_chunks:
            raise ValueError("GUEST_MAX_CHUNKS cannot exceed MAX_CHUNKS")
        return self

    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        if self.is_production:
            if len(self.admin_password.get_secret_value()) < 12:
                raise ValueError("ADMIN_PASSWORD must be set (>= 12 chars) in production")
            if len(self.session_secret.get_secret_value()) < 32:
                raise ValueError("SESSION_SECRET must be set (>= 32 chars) in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
