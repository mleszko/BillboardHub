from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    app_name: str = "BillboardHub API"
    app_env: str = "development"
    app_mode_default: str = "auth"
    allowed_origins: str = "http://localhost:3000,http://localhost:5173"
    allowed_origin_regex: str = r"https://([a-z0-9-]+\.)*railway\.app"

    # For local development we default to SQLite. In production use Supabase Postgres.
    database_url: str = "sqlite+aiosqlite:///./billboardhub.db"

    # Legacy OpenAI settings (kept for backward compatibility).
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"

    # New multi-provider LLM settings.
    llm_primary_provider: str = "anthropic"
    llm_fallback_provider: str = "mistral"

    anthropic_api_key: str = ""
    anthropic_model_import: str = "claude-3-5-sonnet-latest"
    anthropic_model_hubert: str = "claude-3-5-sonnet-latest"

    mistral_api_key: str = ""
    mistral_model_import: str = "mistral-large-latest"
    mistral_model_hubert: str = "mistral-large-latest"

    # Supabase Auth JWT secret (optional in local dev).
    supabase_jwt_secret: str = ""
    supabase_url: str = Field(default="", validation_alias=AliasChoices("SUPABASE_URL", "VITE_SUPABASE_URL"))
    supabase_anon_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUPABASE_ANON_KEY", "VITE_SUPABASE_ANON", "VITE_SUPABASE_ANON_KEY"),
    )
    supabase_service_role_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY", "SUPABASE_KEY"),
    )
    # Expected `aud` claim of Supabase access tokens.
    supabase_jwt_audience: str = Field(
        default="authenticated", validation_alias="SUPABASE_JWT_AUDIENCE"
    )
    # SECURITY: when true, requests without Authorization may authenticate as any user via
    # x-dev-user-id / x-dev-user-email headers. Local development and tests only; never in production.
    allow_dev_auth_headers: bool = Field(default=False, validation_alias="ALLOW_DEV_AUTH_HEADERS")

    # Import: when false, column mapping uses only local heuristics (no LLM / no row samples sent externally).
    import_use_llm: bool = Field(default=True, validation_alias="IMPORT_USE_LLM")
    import_llm_row_repair: bool = Field(default=False, validation_alias="IMPORT_LLM_ROW_REPAIR")
    # Private Supabase Storage bucket keeping the original uploaded import files (must be created manually).
    import_archive_bucket: str = Field(default="client-imports", validation_alias="IMPORT_ARCHIVE_BUCKET")
    maps_link_resolve_timeout_seconds: float = Field(
        default=5.0, validation_alias="MAPS_LINK_RESOLVE_TIMEOUT_SECONDS"
    )
    geocoding_endpoint: str = "https://nominatim.openstreetmap.org/search"
    geocoding_user_agent: str = ""
    contract_photo_max_bytes: int = Field(default=700_000, validation_alias="CONTRACT_PHOTO_MAX_BYTES")
    contract_photo_bucket: str = Field(
        default="contract-photos",
        validation_alias=AliasChoices("CONTRACT_PHOTO_BUCKET", "SUPABASE_STORAGE_BUCKET"),
    )
    contract_photo_max_dimension_px: int = Field(
        default=1280, validation_alias="CONTRACT_PHOTO_MAX_DIMENSION_PX"
    )

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
