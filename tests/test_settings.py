
"""Automated tests for centralized CaaS configuration."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from configuration.settings import PROJECT_ROOT, Settings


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
        Settings(
            _env_file=None,
            job_timeout_seconds=timeout,
        )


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
    settings = Settings(
        _env_file=None,
        environment="production",
        database_url="postgresql+psycopg://user:password@db.example.com/caas",
        jwt_secret_key="a" * 40,
        cors_origins="https://app.example.com",
        debug=False,
    )

    assert settings.environment == "production"
    assert settings.debug is False
    assert settings.allowed_cors_origins == [
        "https://app.example.com"
    ]


def test_production_rejects_debug_mode():
    """Production must not run with debug enabled."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            database_url="postgresql+psycopg://user:password@db.example.com/caas",
            jwt_secret_key="a" * 40,
            cors_origins="https://app.example.com",
            debug=True,
        )


def test_production_rejects_weak_jwt_secret():
    """Production requires a JWT signing secret of at least 32 characters."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            database_url="postgresql+psycopg://user:password@db.example.com/caas",
            jwt_secret_key="short-secret",
            cors_origins="https://app.example.com",
        )


def test_production_rejects_wildcard_cors():
    """Production must use explicit browser origins."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            database_url="postgresql+psycopg://user:password@db.example.com/caas",
            jwt_secret_key="a" * 40,
            cors_origins="*",
        )
