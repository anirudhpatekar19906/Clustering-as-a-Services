
"""Automated tests for centralized CaaS configuration."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from configuration.settings import PROJECT_ROOT, Settings

VALID_PRODUCTION_SETTINGS = {
    "environment": "production",
    "database_url": "postgresql+psycopg://user:password@db.example.com/caas",
    "redis_url": "rediss://user:password@redis.example.com:6379/0",
    "jwt_secret_key": "a" * 40,
    "rate_limit_secret_key": "b" * 40,
    "cors_origins": "https://app.example.com",
    "debug": False,
}


def create_production_settings(**overrides):
    """Build valid production settings with selected overrides."""
    return Settings(
        _env_file=None,
        **(VALID_PRODUCTION_SETTINGS | overrides),
    )


def test_default_configuration():
    """Verify safe development defaults."""
    settings = Settings(_env_file=None)

    assert settings.environment == "development"
    assert settings.queue_name == "clustering"
    assert settings.job_timeout_seconds == 600
    assert settings.job_result_ttl_seconds == 86400
    assert settings.cache_ttl_seconds == 3600
    assert settings.max_upload_size_mb == 25
    assert settings.default_random_seed == 42


def test_environment_variable_overrides(monkeypatch):
    """Verify CAAS-prefixed environment variables are loaded."""
    monkeypatch.setenv("CAAS_QUEUE_NAME", "test-clustering")
    monkeypatch.setenv("CAAS_JOB_TIMEOUT_SECONDS", "900")
    monkeypatch.setenv("CAAS_MAX_UPLOAD_SIZE_MB", "50")

    settings = Settings(_env_file=None)

    assert settings.queue_name == "test-clustering"
    assert settings.job_timeout_seconds == 900
    assert settings.max_upload_size_mb == 50


@pytest.mark.parametrize("timeout", [29, 3601])
def test_invalid_job_timeout_is_rejected(timeout):
    """Reject job timeouts outside the configured limits."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, job_timeout_seconds=timeout)


def test_relative_upload_directory_is_resolved_from_project_root():
    """Relative upload paths must not depend on the current directory."""
    settings = Settings(
        _env_file=None,
        upload_dir=Path("storage/test-uploads"),
    )

    expected = (PROJECT_ROOT / "storage" / "test-uploads").resolve()

    assert settings.upload_dir == expected
    assert settings.upload_dir.is_absolute()


def test_valid_production_configuration_is_accepted():
    """Accept production settings with required security configuration."""
    settings = create_production_settings()

    assert settings.environment == "production"
    assert settings.debug is False
    assert settings.allowed_cors_origins == ["https://app.example.com"]


def test_production_rejects_debug_mode():
    """Production must not run with debug enabled."""
    with pytest.raises(ValidationError, match="CAAS_DEBUG"):
        create_production_settings(debug=True)


@pytest.mark.parametrize(
    "secret",
    [None, "short-secret"],
)
def test_production_rejects_missing_or_weak_jwt_secret(secret):
    """Production requires a sufficiently strong JWT signing secret."""
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        create_production_settings(jwt_secret_key=secret)


@pytest.mark.parametrize(
    "secret",
    [None, "short-secret"],
)
def test_production_rejects_missing_or_weak_rate_limit_secret(secret):
    """Production requires a sufficiently strong rate-limit secret."""
    with pytest.raises(ValidationError, match="RATE_LIMIT_SECRET_KEY"):
        create_production_settings(rate_limit_secret_key=secret)


def test_production_rejects_identical_authentication_secrets():
    """JWT and rate-limit secrets must not be reused."""
    with pytest.raises(ValidationError, match="must be different"):
        create_production_settings(rate_limit_secret_key="a" * 40)


@pytest.mark.parametrize(
    "redis_url",
    [
        "redis://localhost:6379/0",
        "redis://127.0.0.1:6379/0",
        "redis://0.0.0.0:6379/0",
    ],
)
def test_production_rejects_local_redis(redis_url):
    """Production must not silently use local Redis."""
    with pytest.raises(ValidationError, match="non-local.*REDIS"):
        create_production_settings(redis_url=redis_url)


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql+psycopg://user:password@localhost/caas",
        "postgresql+psycopg://user:password@127.0.0.1/caas",
        "postgresql+psycopg://user:password@0.0.0.0/caas",
    ],
)
def test_production_rejects_local_database(database_url):
    """Production must not use local PostgreSQL endpoints."""
    with pytest.raises(ValidationError, match="non-local.*DATABASE"):
        create_production_settings(database_url=database_url)


def test_production_rejects_wildcard_cors():
    """Production must use explicit browser origins."""
    with pytest.raises(ValidationError):
        create_production_settings(cors_origins="*")


@pytest.mark.parametrize(
    "origin",
    [
        "http://app.example.com",
        "https://app.example.com/path",
        "https://user:password@app.example.com",
        "https://app.example.com?query=1",
        "https://app.example.com#fragment",
    ],
)
def test_production_rejects_unsafe_cors_origins(origin):
    """Production CORS must contain HTTPS origins without extra URL components."""
    with pytest.raises(ValidationError):
        create_production_settings(cors_origins=origin)


def test_duplicate_cors_origins_are_rejected():
    """Duplicate CORS entries should not silently pass validation."""
    with pytest.raises(ValidationError, match="duplicate"):
        Settings(
            _env_file=None,
            cors_origins="http://localhost:3000,http://localhost:3000",
        )


@pytest.mark.parametrize(
    "cors_origins",
    [
        "https://example.com,https://example.com:443",
        "https://EXAMPLE.com,https://example.com",
    ],
)
def test_equivalent_cors_origins_are_rejected(cors_origins):
    """Reject origins that are equivalent after URL normalization."""
    with pytest.raises(ValidationError, match="duplicate"):
        create_production_settings(cors_origins=cors_origins)


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com:",
        "https://example.com:invalid",
        "https://example.com:99999",
    ],
)
def test_invalid_cors_ports_are_rejected(origin):
    """Reject empty, malformed, and out-of-range CORS ports."""
    with pytest.raises(ValidationError):
        create_production_settings(cors_origins=origin)


@pytest.mark.parametrize(
    "database_url",
    [
        "mysql://user:password@db.example.com/caas",
        "postgresql://",
        "postgresql://db.example.com:invalid/caas",
        "postgresql://db.example.com",
        "postgresql://db.example.com/",
    ],
)
def test_invalid_database_urls_are_rejected(database_url):
    """Reject unsupported, malformed, or incomplete database URLs."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url=database_url,
        )


@pytest.mark.parametrize(
    "redis_url",
    [
        "http://redis.example.com",
        "redis://",
        "redis://redis.example.com:invalid",
    ],
)
def test_invalid_redis_urls_are_rejected(redis_url):
    """Reject unsupported or malformed Redis URLs."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            redis_url=redis_url,
        )


@pytest.mark.parametrize(
    "api_prefix",
    [
        "api/v1",
        "/",
        "/api/v1/",
        "/api//v1",
        "/api/../admin",
        "/api/v1?query=1",
        "/api/v1#fragment",
        "/api/v1 path",
        "/api\\v1",
        "/api/%2e%2e/admin",
        "/api/v1;param",
        "/api/v1@admin",
    ],
)
def test_invalid_api_prefixes_are_rejected(api_prefix):
    """API prefixes must contain only permitted path characters."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            api_prefix=api_prefix,
        )


def test_private_network_redis_without_tls_is_allowed():
    """Allow Redis over an intentionally isolated private network."""
    settings = create_production_settings(
        redis_url="redis://redis.internal:6379/0",
    )

    assert settings.redis_url == "redis://redis.internal:6379/0"


def test_development_defaults_remain_compatible():
    """Local Docker development endpoints must remain valid."""
    settings = Settings(
        _env_file=None,
        database_url=(
            "postgresql+psycopg://caas:caas@localhost:5432/caas"
        ),
        redis_url="redis://localhost:6379/0",
    )

    assert settings.environment == "development"
