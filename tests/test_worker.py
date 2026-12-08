
"""Unit tests for RQ worker startup and execution."""

from redis.exceptions import RedisError

import backend.worker as worker_module


class FakeRedis:
    """Minimal Redis connection used by worker tests."""

    def __init__(self, ping_result=True, ping_error=None):
        self.ping_result = ping_result
        self.ping_error = ping_error
        self.ping_calls = 0

    def ping(self):
        self.ping_calls += 1

        if self.ping_error is not None:
            raise self.ping_error

        return self.ping_result


def test_create_worker_uses_windows_simple_worker(monkeypatch):
    """Windows must use SimpleWorker with the worker Redis connection."""
    captured = {}

    connection = FakeRedis()
    queue = object()

    class FakeWindowsWorker:
        def __init__(self, queues, connection):
            captured["queues"] = queues
            captured["connection"] = connection

    monkeypatch.setattr(worker_module.os, "name", "nt")
    monkeypatch.setattr(
        worker_module,
        "get_worker_redis_connection",
        lambda: connection,
    )
    monkeypatch.setattr(
        worker_module,
        "create_clustering_queue",
        lambda connection: queue,
    )
    monkeypatch.setattr(
        worker_module,
        "WindowsSimpleWorker",
        FakeWindowsWorker,
    )

    result = worker_module.create_worker()

    assert isinstance(result, FakeWindowsWorker)
    assert captured["queues"] == [queue]
    assert captured["connection"] is connection


def test_create_worker_uses_standard_worker_on_linux(monkeypatch):
    """Non-Windows deployments must use the process-isolated RQ Worker."""
    captured = {}

    connection = FakeRedis()
    queue = object()

    class FakeStandardWorker:
        def __init__(self, queues, connection):
            captured["queues"] = queues
            captured["connection"] = connection

    monkeypatch.setattr(worker_module.os, "name", "posix")
    monkeypatch.setattr(
        worker_module,
        "get_worker_redis_connection",
        lambda: connection,
    )
    monkeypatch.setattr(
        worker_module,
        "create_clustering_queue",
        lambda connection: queue,
    )
    monkeypatch.setattr(
        worker_module,
        "Worker",
        FakeStandardWorker,
    )

    result = worker_module.create_worker()

    assert isinstance(result, FakeStandardWorker)
    assert captured["queues"] == [queue]
    assert captured["connection"] is connection


def test_main_checks_redis_and_starts_worker_in_burst_mode(monkeypatch):
    """Burst mode must be forwarded to the RQ worker."""
    connection = FakeRedis()
    captured = {}

    class FakeWorker:
        def work(self, burst=False):
            captured["burst"] = burst

    monkeypatch.setattr(
        worker_module,
        "get_worker_redis_connection",
        lambda: connection,
    )
    monkeypatch.setattr(
        worker_module,
        "create_worker",
        lambda: FakeWorker(),
    )
    monkeypatch.setattr(
        worker_module.logging,
        "basicConfig",
        lambda **kwargs: None,
    )

    result = worker_module.main(["--burst"])

    assert result == 0
    assert connection.ping_calls == 1
    assert captured["burst"] is True


def test_main_starts_worker_without_burst_mode(monkeypatch):
    """Normal worker execution must use burst=False."""
    connection = FakeRedis()
    captured = {}

    class FakeWorker:
        def work(self, burst=False):
            captured["burst"] = burst

    monkeypatch.setattr(
        worker_module,
        "get_worker_redis_connection",
        lambda: connection,
    )
    monkeypatch.setattr(
        worker_module,
        "create_worker",
        lambda: FakeWorker(),
    )
    monkeypatch.setattr(
        worker_module.logging,
        "basicConfig",
        lambda **kwargs: None,
    )

    result = worker_module.main([])

    assert result == 0
    assert connection.ping_calls == 1
    assert captured["burst"] is False


def test_main_returns_error_when_redis_is_unavailable(monkeypatch):
    """Redis connection failures must stop worker startup cleanly."""
    def unavailable_connection():
        raise RedisError("Redis unavailable")

    monkeypatch.setattr(
        worker_module,
        "get_worker_redis_connection",
        unavailable_connection,
    )
    monkeypatch.setattr(
        worker_module.logging,
        "basicConfig",
        lambda **kwargs: None,
    )

    def unexpected_worker_creation():
        raise AssertionError("Worker must not start without Redis")

    monkeypatch.setattr(
        worker_module,
        "create_worker",
        unexpected_worker_creation,
    )

    result = worker_module.main([])

    assert result == 1
