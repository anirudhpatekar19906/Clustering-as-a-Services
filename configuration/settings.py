
"""Central configuration for the Clustering-as-a-Service backend.

Environment variables use the CAAS_ prefix (for example, CAAS_REDIS_URL).
A project-root .env file is supported for local development.
"""

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOCAL_DATABASE_URL = "postgresql+psycopg://caas:caas@localhost:5432/caas"
LOCAL_REDIS_URL = "redis://localhost:6379/0"

LOCAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "host.docker.internal",
}

API_PREFIX_PATTERN = re.compile(r"^/[A-Za-z0-9/_-]+$")


def is_local_host(host: str) -> bool:
    """Identify loopback, unspecified, and local development hostnames."""
    normalized_host = host.strip().lower().rstrip(".")

    if normalized_host in LOCAL_HOSTNAMES:
        return True

    try:
        address = ipaddress.ip_address(normalized_host)
    except ValueError:
        return False

    return address.is_loopback or address.is_unspecified


def parse_service_url(
    value: str,
    allowed_schemes: set[str],
    service: str,
):
    """Validate the basic structure of a database or Redis URL."""
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid {service} URL.") from exc

    if parsed.scheme.lower() not in allowed_schemes:
        raise ValueError(
            f"Unsupported {service} URL scheme. "
            f"Expected one of: {', '.join(sorted(allowed_schemes))}."
        )

    if not hostname:
        raise ValueError(f"{service} URL must contain a hostname.")

    if any(character.isspace() for character in value):
        raise ValueError(f"{service} URL must not contain whitespace.")

    return parsed


def normalize_origin(origin: str) -> tuple[str, str, int]:
    """Return a canonical HTTP origin for duplicate detection."""
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("CAAS_CORS_ORIGINS contains an invalid origin.") from exc

    if not hostname:
        raise ValueError("CAAS_CORS_ORIGINS contains an invalid origin.")

    # Detect an explicitly supplied empty port. urlsplit().port returns None
    # for both an omitted port and an empty port.
    authority = parsed.netloc.rsplit("@", 1)[-1]

    if authority.endswith(":"):
        raise ValueError("CAAS_CORS_ORIGINS contains an empty port.")

    scheme = parsed.scheme.lower()
    normalized_hostname = hostname.lower().rstrip(".")

    if port is None:
        port = 443 if scheme == "https" else 80

    return scheme, normalized_hostname, port


class Settings(BaseSettings):
    """Validated settings shared by the API and background workers."""

    model_config = SettingsConfigDict(
        env_prefix="CAAS_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "Clustering-as-a-Service"
    environment: Literal["development", "test", "production"] = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Infrastructure
    database_url: str = LOCAL_DATABASE_URL
    redis_url: str = LOCAL_REDIS_URL
    queue_name: str = "clustering"
    job_timeout_seconds: int = Field(default=600, ge=30, le=3600)
    job_result_ttl_seconds: int = Field(default=86400, ge=60)
    cache_ttl_seconds: int = Field(default=3600, ge=0)

    # Dataset uploads and processing limits
    upload_dir: Path = PROJECT_ROOT / "storage" / "uploads"
    max_upload_size_mb: int = Field(default=25, ge=1, le=200)
    max_dataset_rows: int = Field(default=100_000, ge=2)
    max_dataset_columns: int = Field(default=100, ge=2)

    # Reproducible clustering defaults
    default_random_seed: int = 42
    kmeans_max_iterations: int = Field(default=300, ge=1)
    kmeans_tolerance: float = Field(default=1e-4, gt=0)
    max_clusters: int = Field(default=20, ge=2)
    silhouette_sample_size: int = Field(default=1500, ge=2)

    # Authentication
    jwt_secret_key: SecretStr | None = Field(default=None, repr=False)
    rate_limit_secret_key: SecretStr | None = Field(default=None, repr=False)
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=60, ge=1)

    @field_validator("upload_dir")
    @classmethod
    def resolve_upload_dir(cls, value: Path) -> Path:
        """Make a relative upload path independent of the working directory."""
        path = value if value.is_absolute() else PROJECT_ROOT / value
        return path.resolve()

    @field_validator("api_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        """Require a clean API prefix using a conservative character set."""
        if (
            not value.startswith("/")
            or value == "/"
            or value.endswith("/")
            or "//" in value
            or not API_PREFIX_PATTERN.fullmatch(value)
        ):
            raise ValueError(
                "API prefix must be an absolute path containing only "
                "letters, digits, underscores, hyphens, and slashes, "
                "without trailing or empty path segments."
            )

        if any(segment in {".", ".."} for segment in value.split("/")):
            raise ValueError("API prefix must not contain relative path segments.")

        return value

    @property
    def allowed_cors_origins(self) -> list[str]:
        """Parse comma-separated browser origins."""
        return [
            origin.strip()
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    def require_jwt_secret_key(self) -> str:
        """Fail clearly if token signing is attempted without a configured key."""
        if self.jwt_secret_key is None:
            raise RuntimeError(
                "Set CAAS_JWT_SECRET_KEY before using authentication."
            )
        return self.jwt_secret_key.get_secret_value()

    def require_rate_limit_secret_key(self) -> str:
        """Fail clearly if the rate-limit HMAC key is not configured."""
        if self.rate_limit_secret_key is None:
            raise RuntimeError(
                "Set CAAS_RATE_LIMIT_SECRET_KEY before using authentication rate limiting."
            )
        return self.rate_limit_secret_key.get_secret_value()

    @model_validator(mode="after")
    def validate_security_configuration(self) -> "Settings":
        """Validate infrastructure and security-sensitive configuration."""

        database = parse_service_url(
            self.database_url,
            {"postgresql", "postgresql+psycopg", "postgresql+psycopg2"},
            "Database",
        )

        redis = parse_service_url(
            self.redis_url,
            {"redis", "rediss"},
            "Redis",
        )

        # PostgreSQL URLs must identify the database explicitly.
        if not database.path or database.path == "/":
            raise ValueError(
                "Database URL must contain a non-empty database name."
            )

        origins = self.allowed_cors_origins
        normalized_origins = [
            normalize_origin(origin) for origin in origins
        ]

        if len(normalized_origins) != len(set(normalized_origins)):
            raise ValueError("CAAS_CORS_ORIGINS must not contain duplicate origins.")

        for origin in origins:
            try:
                parsed_origin = urlsplit(origin)
                hostname = parsed_origin.hostname
                _ = parsed_origin.port
                normalize_origin(origin)
            except ValueError as exc:
                raise ValueError("CAAS_CORS_ORIGINS contains an invalid origin.") from exc

            if (
                parsed_origin.scheme.lower() not in {"http", "https"}
                or not hostname
                or parsed_origin.username is not None
                or parsed_origin.password is not None
                or parsed_origin.path
                or parsed_origin.query
                or parsed_origin.fragment
                or "*" in origin
                or any(character.isspace() for character in origin)
            ):
                raise ValueError(
                    f"Invalid CORS origin: {origin!r}. "
                    "Provide an origin without a path, credentials, query, or fragment."
                )

        if self.environment == "production":
            if self.debug:
                raise ValueError("CAAS_DEBUG must be false in production.")

            if len(origins) == 0:
                raise ValueError("Production requires explicit CAAS_CORS_ORIGINS.")

            if any(
                urlsplit(origin).scheme.lower() != "https"
                for origin in origins
            ):
                raise ValueError("Production CORS origins must use HTTPS.")

            if is_local_host(database.hostname):
                raise ValueError(
                    "Production requires a non-local CAAS_DATABASE_URL."
                )

            if is_local_host(redis.hostname):
                raise ValueError(
                    "Production requires a non-local CAAS_REDIS_URL."
                )

            if (
                self.jwt_secret_key is None
                or len(self.jwt_secret_key.get_secret_value()) < 32
            ):
                raise ValueError(
                    "Production requires CAAS_JWT_SECRET_KEY of at least 32 characters."
                )

            if (
                self.rate_limit_secret_key is None
                or len(self.rate_limit_secret_key.get_secret_value()) < 32
            ):
                raise ValueError(
                    "Production requires CAAS_RATE_LIMIT_SECRET_KEY of at least 32 characters."
                )

            if (
                self.jwt_secret_key.get_secret_value()
                == self.rate_limit_secret_key.get_secret_value()
            ):
                raise ValueError(
                    "JWT and rate-limit secrets must be different."
                )

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Reuse the same validated configuration within each Python process."""
    return Settings()
