
"""API liveness and readiness endpoint tests."""

import pytest
from fastapi.testclient import TestClient

import backend.main as main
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
    client,
    monkeypatch,
):
    """Readiness succeeds when both PostgreSQL and Redis respond."""

    monkeypatch.setattr(
        main,
        "ping_database",
        lambda: None,
    )

    def fake_redis_connection(redis_url):
        assert redis_url == main.get_settings().redis_url
        return FakeRedis(ping_result=True)

    monkeypatch.setattr(
        main,
        "create_redis_connection",
        fake_redis_connection,
    )

    response = client.get("/api/v1/ready")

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
    """A database failure must make the service not ready."""

    def database_failure():
        raise RuntimeError("Database unavailable")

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
            ping_error=ConnectionError("Redis unavailable")
        ),
    )

    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "ok",
        "redis": "unavailable",
    }
