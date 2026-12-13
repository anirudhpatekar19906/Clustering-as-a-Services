
"""API liveness, readiness, middleware, and CORS tests."""

import logging

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import SQLAlchemyError

from backend import main
from configuration.settings import Settings


class FakeRedis:
    """Minimal context-managed Redis client for readiness tests."""

    def __init__(self, ping_result=True, ping_error=None):
        self.ping_result = ping_result
        self.ping_error = ping_error

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def ping(self):
        if self.ping_error is not None:
            raise self.ping_error
        return self.ping_result


@pytest.fixture
def client():
    """Create an isolated API application for each test."""
    settings = Settings(_env_file=None)
    application = main.create_app(settings)

    with TestClient(application) as test_client:
        yield test_client


def test_health_endpoint_does_not_require_external_services(
    client,
    monkeypatch,
):
    """Liveness should succeed even if infrastructure is unavailable."""

    def unexpected_database_check():
        raise AssertionError("Liveness must not check PostgreSQL")

    def unexpected_redis_check(*args, **kwargs):
        raise AssertionError("Liveness must not check Redis")

    monkeypatch.setattr(
        main,
        "ping_database",
        unexpected_database_check,
    )
    monkeypatch.setattr(
        main,
        "create_redis_connection",
        unexpected_redis_check,
    )

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "caas-api",
    }
    assert response.headers.get("X-Request-ID")


def test_readiness_returns_200_when_dependencies_are_healthy(
    monkeypatch,
):
    """Readiness succeeds when both PostgreSQL and Redis respond."""
    settings = Settings(_env_file=None)
    application = main.create_app(settings)

    monkeypatch.setattr(
        main,
        "ping_database",
        lambda: None,
    )

    def fake_redis_connection(redis_url):
        assert redis_url == settings.redis_url
        return FakeRedis(ping_result=True)

    monkeypatch.setattr(
        main,
        "create_redis_connection",
        fake_redis_connection,
    )

    with TestClient(application) as test_client:
        response = test_client.get("/api/v1/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "ok",
        "redis": "ok",
    }


def test_readiness_returns_503_when_database_is_unavailable(
    client,
    monkeypatch,
):
    """A SQLAlchemy failure must make the service not ready."""

    def database_failure():
        raise SQLAlchemyError("Database unavailable")

    monkeypatch.setattr(
        main,
        "ping_database",
        database_failure,
    )
    monkeypatch.setattr(
        main,
        "create_redis_connection",
        lambda redis_url: FakeRedis(ping_result=True),
    )

    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "unavailable",
        "redis": "ok",
    }


def test_readiness_returns_503_when_redis_ping_is_false(
    client,
    monkeypatch,
):
    """A negative Redis ping must make the service not ready."""

    monkeypatch.setattr(
        main,
        "ping_database",
        lambda: None,
    )
    monkeypatch.setattr(
        main,
        "create_redis_connection",
        lambda redis_url: FakeRedis(ping_result=False),
    )

    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "ok",
        "redis": "unavailable",
    }


def test_readiness_returns_503_when_redis_connection_fails(
    client,
    monkeypatch,
):
    """A Redis connection exception must be handled safely."""

    monkeypatch.setattr(
        main,
        "ping_database",
        lambda: None,
    )
    monkeypatch.setattr(
        main,
        "create_redis_connection",
        lambda redis_url: FakeRedis(
            ping_error=RedisConnectionError("Redis unavailable")
        ),
    )

    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "ok",
        "redis": "unavailable",
    }


def test_unhandled_exception_returns_json_500_with_request_id(caplog):
    """Unhandled endpoint exceptions should return a traceable JSON error."""
    settings = Settings(_env_file=None)
    application = main.create_app(settings)

    def failing_endpoint():
        raise RuntimeError("Internal test exception")

    application.add_api_route(
        "/test-error",
        failing_endpoint,
        methods=["GET"],
    )

    with (
        caplog.at_level(logging.INFO, logger="caas.api"),
        TestClient(application) as test_client,
    ):
        response = test_client.get("/test-error")

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error"

    request_id = response.headers.get("X-Request-ID")
    assert request_id
    assert response.json()["request_id"] == request_id

    assert "Internal test exception" in caplog.text
    assert "GET /test-error -> 500" in caplog.text


def test_cors_allows_configured_origin():
    """Configured browser origins should pass CORS preflight checks."""
    origin = "https://app.example.com"

    settings = Settings(
        _env_file=None,
        cors_origins=origin,
    )
    application = main.create_app(settings)

    with TestClient(application) as test_client:
        response = test_client.options(
            "/health",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Request-ID",
            },
        )

    assert response.status_code == 200
    assert response.headers.get("Access-Control-Allow-Origin") == origin
    assert "GET" in response.headers.get("Access-Control-Allow-Methods", "")
    assert "X-Request-ID" in response.headers.get("Access-Control-Allow-Headers", "")


def test_cors_rejects_unconfigured_origin():
    """Unconfigured browser origins must not receive CORS permission."""
    settings = Settings(
        _env_file=None,
        cors_origins="https://app.example.com",
    )
    application = main.create_app(settings)

    with TestClient(application) as test_client:
        response = test_client.options(
            "/health",
            headers={
                "Origin": "https://untrusted.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 400
    assert response.headers.get("Access-Control-Allow-Origin") != (
        "https://untrusted.example.com"
    )
