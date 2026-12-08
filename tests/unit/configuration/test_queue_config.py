
"""Unit tests for Redis and RQ queue configuration."""

import backend.queue_config as queue_config
from configuration.settings import get_settings


def test_queue_constants_match_centralized_settings():
    """API and worker must use the centralized queue configuration."""
    settings = get_settings()

    assert queue_config.CLUSTERING_QUEUE_NAME == settings.queue_name
    assert (
        queue_config.CLUSTERING_JOB_TIMEOUT_SECONDS
        == settings.job_timeout_seconds
    )


def test_api_redis_connection_uses_short_socket_timeout(monkeypatch):
    """API Redis clients should use bounded, short socket timeouts."""
    captured = {}

    def fake_from_url(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return "fake-redis-client"

    monkeypatch.setattr(
        queue_config.Redis,
        "from_url",
        fake_from_url,
    )

    connection = queue_config.create_redis_connection(
        "redis://test-host:6379/1"
    )

    assert connection == "fake-redis-client"
    assert captured["url"] == "redis://test-host:6379/1"

    assert captured["kwargs"]["socket_connect_timeout"] == 3
    assert captured["kwargs"]["socket_timeout"] == 5
    assert captured["kwargs"]["socket_keepalive"] is True
    assert captured["kwargs"]["decode_responses"] is False


def test_worker_redis_connection_uses_long_socket_timeout(monkeypatch):
    """Worker Redis clients must tolerate blocking dequeue operations."""
    captured = {}

    def fake_from_url(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return "fake-worker-redis-client"

    monkeypatch.setattr(
        queue_config.Redis,
        "from_url",
        fake_from_url,
    )

    connection = queue_config.create_redis_connection(
        "redis://worker-host:6379/2",
        for_worker=True,
    )

    assert connection == "fake-worker-redis-client"
    assert captured["url"] == "redis://worker-host:6379/2"

    assert captured["kwargs"]["socket_connect_timeout"] == 3
    assert (
        captured["kwargs"]["socket_timeout"]
        == queue_config.REDIS_WORKER_SOCKET_TIMEOUT_SECONDS
    )
    assert captured["kwargs"]["socket_timeout"] > 405
    assert captured["kwargs"]["decode_responses"] is False


def test_clustering_queue_uses_injected_connection(monkeypatch):
    """Queue construction must use the configured name and timeout."""
    captured = {}

    def fake_queue(**kwargs):
        captured.update(kwargs)
        return "fake-clustering-queue"

    monkeypatch.setattr(
        queue_config,
        "Queue",
        fake_queue,
    )

    fake_connection = object()

    result = queue_config.create_clustering_queue(
        connection=fake_connection
    )

    assert result == "fake-clustering-queue"
    assert captured["name"] == queue_config.CLUSTERING_QUEUE_NAME
    assert captured["connection"] is fake_connection
    assert (
        captured["default_timeout"]
        == queue_config.CLUSTERING_JOB_TIMEOUT_SECONDS
    )


def test_ping_redis_returns_connection_health(monkeypatch):
    """Redis health checks must return the ping result."""
    class FakeRedis:
        def ping(self):
            return True

    monkeypatch.setattr(
        queue_config,
        "get_redis_connection",
        lambda: FakeRedis(),
    )

    assert queue_config.ping_redis() is True


def test_ping_redis_returns_false_when_ping_fails(monkeypatch):
    """A negative Redis ping must not be reported as healthy."""
    class FakeRedis:
        def ping(self):
            return False

    monkeypatch.setattr(
        queue_config,
        "get_redis_connection",
        lambda: FakeRedis(),
    )

    assert queue_config.ping_redis() is False
