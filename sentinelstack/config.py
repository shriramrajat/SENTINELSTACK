import os
from typing import Any, Optional
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROD_ENVS = frozenset({"production", "prod"})
_ALLOWED_ENVS = frozenset({"development", "dev", "test", "production", "prod"})

_DEFAULT_DATABASE_URL = "postgresql+asyncpg://sentinel_user:sentinel_password@localhost:5432/sentinel_db"
_DEFAULT_REDIS_URL = "redis://localhost:6379/0"
_DEFAULT_SECRET_KEY = "unsafe-development-secret-key-change-in-prod"

_INSECURE_SECRET_KEYS = frozenset({
    _DEFAULT_SECRET_KEY,
    "dev_secret_key_12345",
    "prod_secret_key_change_me_immediately_987654321",
    "test_secret_key",
})

_PLACEHOLDER_MARKERS = ("change-me", "change_me", "changeme", "placeholder", "unsafe")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        frozen=True,
    )

    # Application Info
    APP_NAME: str = "SentinelStack v1"
    ENV: str

    # Database (PostgreSQL)
    DATABASE_URL: str = _DEFAULT_DATABASE_URL

    # Cache (Redis)
    REDIS_URL: str = _DEFAULT_REDIS_URL

    # Security
    SECRET_KEY: str = _DEFAULT_SECRET_KEY
    ALGORITHM: str = "HS256"
    # Operational & Logic Settings
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    INCIDENT_THRESHOLD_LATENCY_MS: float = 2000.0
    INCIDENT_THRESHOLD_ERROR_RATE: float = 10.0

    # Alerting
    WEBHOOK_URL: Optional[str] = None

    # AI / LLM Integration
    # If not provided, AIService will use MockLLM
    OPENAI_API_KEY: Optional[str] = None

    def __init__(self, **values: Any):
        # Never silently load local .env files when running in production.
        env_arg = values.get("ENV") if "ENV" in values else os.getenv("ENV", "")
        is_prod = isinstance(env_arg, str) and env_arg.strip().lower() in _PROD_ENVS
        if is_prod and "_env_file" not in values:
            values["_env_file"] = None
        super().__init__(**values)

    @property
    def is_production(self) -> bool:
        return self.ENV.strip().lower() in _PROD_ENVS

    @field_validator("ENV")
    @classmethod
    def validate_env(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("ENV must be explicitly set (one of: development, dev, test, production, prod).")
        normalized = v.strip().lower()
        if normalized not in _ALLOWED_ENVS:
            raise ValueError(
                f"Invalid ENV '{v}'. Must be one of: {', '.join(sorted(_ALLOWED_ENVS))}."
            )
        return v.strip()

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def coerce_database_url(cls, v: str) -> str:
        """
        Fly.io Postgres injects DATABASE_URL as 'postgres://...'
        SQLAlchemy's asyncpg driver requires 'postgresql+asyncpg://...'
        This validator silently fixes it so the app works on Fly without
        needing to manually override the secret after every Postgres attach.
        """
        if isinstance(v, str):
            if v.startswith("postgres://"):
                return "postgresql+asyncpg://" + v[len("postgres://"):]
            if v.startswith("postgresql://") and "+asyncpg" not in v:
                return "postgresql+asyncpg://" + v[len("postgresql://"):]
        return v

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        if not self.is_production:
            return self

        errors = []

        secret = self.SECRET_KEY.strip() if isinstance(self.SECRET_KEY, str) else ""
        secret_lower = secret.lower()
        if (
            "SECRET_KEY" not in self.model_fields_set
            or not secret
            or secret in _INSECURE_SECRET_KEYS
            or any(marker in secret_lower for marker in _PLACEHOLDER_MARKERS)
            or len(secret) < 32
        ):
            errors.append(
                "SECRET_KEY must be explicitly set to a strong random value (>= 32 chars) in production."
            )

        db_url = self.DATABASE_URL.strip() if isinstance(self.DATABASE_URL, str) else ""
        db_lower = db_url.lower()
        if (
            "DATABASE_URL" not in self.model_fields_set
            or not db_url
            or db_url == _DEFAULT_DATABASE_URL
            or "newstrongpassword123" in db_lower
            or "sentinel_password" in db_lower
            or any(marker in db_lower for marker in _PLACEHOLDER_MARKERS)
        ):
            errors.append(
                "DATABASE_URL must be explicitly set to a non-default production database URL."
            )

        redis_url = self.REDIS_URL.strip() if isinstance(self.REDIS_URL, str) else ""
        redis_lower = redis_url.lower()
        if (
            "REDIS_URL" not in self.model_fields_set
            or not redis_url
            or redis_url == _DEFAULT_REDIS_URL
            or any(marker in redis_lower for marker in _PLACEHOLDER_MARKERS)
        ):
            errors.append(
                "REDIS_URL must be explicitly set to a non-default production Redis URL."
            )

        if errors:
            raise ValueError("Invalid production configuration: " + " ".join(errors))

        return self


# Global settings instance
settings = Settings()