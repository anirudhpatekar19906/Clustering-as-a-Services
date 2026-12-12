"""Unit tests for Redis-backed authentication rate limiting."""

import hashlib
import hmac

import pytest

from backend import rate_limiting as limiter


class FakeRedis:
    """Minimal Redis substitute for rate-limiter unit tests."""

    def __init__(self):
        self.values = {}
        self.expirations = {}
        self.deleted = []
        self.eval_calls = []

    def eval(self, script, numkeys, *args):
        self.eval_calls.append((script, numkeys, *args))

        keys = args[:numkeys]
        limits_and_window = args[numkeys:]

        if numkeys == 2:
            ip_key, email_key = keys
            _, _, window = limits_and_window

            ip_count = self.values.get(ip_key, 0) + 1
            email_count = self.values.get(email_key, 0) + 1

            self.values[ip_key] = ip_count
            self.values[email_key] = email_count

            self.expirations.setdefault(ip_key, window)
            self.expirations.setdefault(email_key, window)

            return [
                ip_count,
                email_count,
                self.expirations[ip_key],
                self.expirations[email_key],
            ]

        key = keys[0]
        _, window = limits_and_window

        count = self.values.get(key, 0) + 1
        self.values[key] = count
        self.expirations.setdefault(key, window)

        return [count, self.expirations[key]]


    def delete(self, key):
        self.deleted.append(key)
        self.values.pop(key, None)
        self.expirations.pop(key, None)


def expected_key(identifier, secret, namespace):
    digest = hmac.new(
        secret.encode(),
        identifier.encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"caas:rate-limit:{namespace}:{digest}"


def test_key_uses_keyed_hash_and_namespace():
    key = limiter._key(
        "user@example.test",
        secret="test-secret",
        namespace="login-email",
    )

    assert key == expected_key(
        "user@example.test",
        "test-secret",
        "login-email",
    )
    assert "user@example.test" not in key


def test_increment_sets_counter_expiry_on_first_request():
    redis = FakeRedis()

    limiter._increment(
        redis,
        "test-key",
        limit=5,
        window_seconds=900,
    )

    assert redis.values["test-key"] == 1
    assert redis.expirations["test-key"] == 900


def test_increment_preserves_existing_expiry():
    redis = FakeRedis()
    redis.values["test-key"] = 2
    redis.expirations["test-key"] = 500

    limiter._increment(
        redis,
        "test-key",
        limit=5,
        window_seconds=900,
    )

    assert redis.values["test-key"] == 3
    assert redis.expirations["test-key"] == 500


def test_increment_raises_after_limit_is_exceeded():
    redis = FakeRedis()
    redis.values["test-key"] = 5
    redis.expirations["test-key"] = 120

    with pytest.raises(limiter.RateLimitExceeded) as error:
        limiter._increment(
            redis,
            "test-key",
            limit=5,
            window_seconds=900,
        )

    assert error.value.retry_after == 120


def test_retry_after_is_never_less_than_one():
    error = limiter.RateLimitExceeded(0)

    assert error.retry_after == 1



def test_login_checks_ip_and_normalized_email():
    redis = FakeRedis()

    limiter.check_login_rate_limit(
        redis=redis,
        client_ip="127.0.0.1",
        email=" USER@EXAMPLE.TEST ",
        secret="test-secret",
    )

    assert len(redis.eval_calls) == 1

    keys = [
        key
        for call in redis.eval_calls
        for key in call[2 : 2 + call[1]]
    ]

    assert expected_key(
        "127.0.0.1",
        "test-secret",
        "login-ip",
    ) in keys

    assert expected_key(
        "127.0.0.1\0user@example.test",
        "test-secret",
        "login-email-ip",
    ) in keys


def test_login_email_counter_isolated_by_ip():
    redis = FakeRedis()

    limiter.check_login_rate_limit(
        redis=redis,
        client_ip="127.0.0.1",
        email="user@example.test",
        secret="test-secret",
    )

    limiter.check_login_rate_limit(
        redis=redis,
        client_ip="192.168.1.10",
        email="user@example.test",
        secret="test-secret",
    )

    email_ip_keys = [
        key
        for call in redis.eval_calls
        for key in call[2 : 2 + call[1]][1:2]
    ]

    assert len(set(email_ip_keys)) == 2



def test_successful_login_clears_only_email_ip_counter():
    redis = FakeRedis()

    limiter.clear_login_email_attempts(
        redis=redis,
        client_ip="127.0.0.1",
        email=" USER@EXAMPLE.TEST ",
        secret="test-secret",
    )

    assert redis.deleted == [
        expected_key(
            "127.0.0.1\0user@example.test",
            "test-secret",
            "login-email-ip",
        )
    ]


def test_registration_checks_ip_counter():
    redis = FakeRedis()

    limiter.check_registration_rate_limit(
        redis=redis,
        client_ip="127.0.0.1",
        secret="test-secret",
    )

    assert len(redis.eval_calls) == 1

    _, numkeys, key, limit, window = redis.eval_calls[0]

    assert numkeys == 1
    assert key == expected_key(
        "127.0.0.1",
        "test-secret",
        "register-ip",
    )
    assert limit == limiter.REGISTER_IP_LIMIT
    assert window == limiter.REGISTER_WINDOW_SECONDS
