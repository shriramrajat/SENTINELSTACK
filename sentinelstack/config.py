import ipaddress
import os
from typing import Any, Optional, Tuple, Union
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROD_ENVS = frozenset({"production", "prod"})
_ALLOWED_ENVS = frozenset({"development", "dev", "test", "production", "prod"})
_ALLOWED_FAILURE_MODES = frozenset({"fallback", "fail_open", "fail_closed"})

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

    # Reverse Proxy / Client IP Trust
    # Comma-separated IPv4/IPv6 addresses or CIDRs (e.g. "10.0.0.0/8,fdaa::/16")
    TRUSTED_PROXIES: str = ""
    # Enable only when deployed behind Fly Proxy (overwrites Fly-Client-IP at edge)
    TRUST_FLY_CLIENT_IP: bool = False

    # Rate Limiter Redis Failure Policy
    RATE_LIMIT_FAILURE_MODE: str = "fallback"
    REDIS_CIRCUIT_BREAKER_SECONDS: float = 5.0

    # Reverse Proxy & Upstream Routing (Operator-controlled JSON arrays)
    PROXY_UPSTREAMS: str = ""
    PROXY_ROUTES: str = ""
    PROXY_CONNECT_TIMEOUT_SECONDS: float = 5.0
    PROXY_READ_TIMEOUT_SECONDS: float = 30.0
    PROXY_WRITE_TIMEOUT_SECONDS: float = 30.0
    PROXY_POOL_TIMEOUT_SECONDS: float = 5.0
    PROXY_MAX_CONNECTIONS: int = 100
    PROXY_MAX_KEEPALIVE_CONNECTIONS: int = 20
    PROXY_KEEPALIVE_EXPIRY_SECONDS: float = 30.0
    PROXY_MAX_REQUEST_BODY_BYTES: int = 10_485_760  # 10 MiB

    # CORS & Metrics Access Control
    CORS_ALLOWED_ORIGINS: str = ""
    METRICS_AUTH_TOKEN: Optional[str] = None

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

    @property
    def trusted_proxy_networks(
        self,
    ) -> Tuple[Union[ipaddress.IPv4Network, ipaddress.IPv6Network], ...]:
        if not self.TRUSTED_PROXIES.strip():
            return ()
        return tuple(
            ipaddress.ip_network(entry.strip(), strict=False)
            for entry in self.TRUSTED_PROXIES.split(",")
        )

    @field_validator("TRUSTED_PROXIES")
    @classmethod
    def validate_trusted_proxies(cls, v: str) -> str:
        if not isinstance(v, str):
            raise ValueError("TRUSTED_PROXIES must be a comma-separated string of IPs or CIDRs.")
        stripped = v.strip()
        if not stripped:
            return ""
        for item in stripped.split(","):
            entry = item.strip()
            if not entry:
                raise ValueError("TRUSTED_PROXIES contains an empty entry.")
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid TRUSTED_PROXIES entry '{entry}': {exc}") from exc
        return stripped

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

    @field_validator("RATE_LIMIT_FAILURE_MODE")
    @classmethod
    def validate_rate_limit_failure_mode(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError(
                "RATE_LIMIT_FAILURE_MODE must be one of: fallback, fail_open, fail_closed."
            )
        normalized = v.strip().lower()
        if normalized not in _ALLOWED_FAILURE_MODES:
            raise ValueError(
                f"Invalid RATE_LIMIT_FAILURE_MODE '{v}'. Must be one of: {', '.join(sorted(_ALLOWED_FAILURE_MODES))}."
            )
        return normalized

    @field_validator("REDIS_CIRCUIT_BREAKER_SECONDS")
    @classmethod
    def validate_circuit_breaker_seconds(cls, v: float) -> float:
        if v < 0:
            raise ValueError("REDIS_CIRCUIT_BREAKER_SECONDS must be >= 0.")
        return float(v)

    @field_validator(
        "PROXY_CONNECT_TIMEOUT_SECONDS",
        "PROXY_READ_TIMEOUT_SECONDS",
        "PROXY_WRITE_TIMEOUT_SECONDS",
        "PROXY_POOL_TIMEOUT_SECONDS",
        "PROXY_KEEPALIVE_EXPIRY_SECONDS",
    )
    @classmethod
    def validate_positive_proxy_floats(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Proxy timeout and keepalive settings must be > 0.")
        return float(v)

    @property
    def cors_origins(self) -> Tuple[str, ...]:
        if not self.CORS_ALLOWED_ORIGINS.strip():
            return ()
        return tuple(o.strip() for o in self.CORS_ALLOWED_ORIGINS.split(",") if o.strip())

    @field_validator("CORS_ALLOWED_ORIGINS")
    @classmethod
    def validate_cors_origins(cls, v: str) -> str:
        if not isinstance(v, str):
            raise ValueError("CORS_ALLOWED_ORIGINS must be a comma-separated string.")
        stripped = v.strip()
        if not stripped:
            return ""
        for item in stripped.split(","):
            origin = item.strip()
            if origin == "*":
                raise ValueError("Wildcard '*' is not permitted in CORS_ALLOWED_ORIGINS.")
            if not (origin.startswith("http://") or origin.startswith("https://")):
                raise ValueError(f"Invalid CORS origin '{origin}': must start with http:// or https://.")
        return stripped

    @field_validator("PROXY_MAX_CONNECTIONS", "PROXY_MAX_KEEPALIVE_CONNECTIONS", "PROXY_MAX_REQUEST_BODY_BYTES")
    @classmethod
    def validate_positive_proxy_ints(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("Proxy connection pool and body size limits must be > 0.")
        return int(v)

    def build_route_registry(self):
        from sentinelstack.proxy.config import RouteRegistry
        return RouteRegistry.from_json_strings(self.PROXY_UPSTREAMS, self.PROXY_ROUTES)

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

    @model_validator(mode="after")
    def validate_proxy_routing_config(self) -> "Settings":
        # Validate PROXY_UPSTREAMS and PROXY_ROUTES eagerly at startup.
        self.build_route_registry()
        return self


# Global settings instance
settings = Settings()