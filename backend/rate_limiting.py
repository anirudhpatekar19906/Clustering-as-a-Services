"""Redis-backed rate limiting for authentication endpoints."""

import hashlib
import hmac

from redis import Redis

from backend.queue_config import get_redis_connection

LOGIN_IP_LIMIT = 5
LOGIN_EMAIL_LIMIT = 5
LOGIN_WINDOW_SECONDS = 15 * 60

REGISTER_IP_LIMIT = 5
REGISTER_WINDOW_SECONDS = 60 * 60


_INCREMENT_ONE_SCRIPT = """
local count = redis.call("INCR", KEYS[1])
if count == 1 then
    redis.call("EXPIRE", KEYS[1], ARGV[2])
end
local ttl = redis.call("TTL", KEYS[1])
return {count, ttl}
"""

_INCREMENT_LOGIN_SCRIPT = """
local results = {}

for i = 1, 2 do
    local count = redis.call("INCR", KEYS[i])
    if count == 1 then
        redis.call("EXPIRE", KEYS[i], ARGV[3])
    end
    local ttl = redis.call("TTL", KEYS[i])
    results[i] = count
    results[i + 2] = ttl
end

return results
"""


class RateLimitExceeded(Exception):
    """Raised when an authentication rate limit has been exceeded."""

    def __init__(self, retry_after: int) -> None:
        self.retry_after = max(1, retry_after)
        super().__init__("Rate limit exceeded")


def _key(identifier: str, *, secret: str, namespace: str) -> str:
    """Create a non-reversible, keyed Redis identifier."""
    digest = hmac.new(
        secret.encode("utf-8"),
        identifier.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"caas:rate-limit:{namespace}:{digest}"


def _increment(
    redis: Redis,
    key: str,
    *,
    limit: int,
    window_seconds: int,
) -> None:
    """Atomically increment a fixed-window counter and enforce its limit."""
    result = redis.eval(
        _INCREMENT_ONE_SCRIPT,
        1,
        key,
        limit,
        window_seconds,
    )
    count, ttl = int(result[0]), int(result[1])

    if count > limit:
        raise RateLimitExceeded(ttl)



def check_login_rate_limit(
    *,
    redis: Redis | None = None,
    client_ip: str,
    email: str,
    secret: str,
) -> None:
    """Atomically enforce IP and email-plus-IP login limits."""
    connection = redis if redis is not None else get_redis_connection()

    normalized_email = email.strip().lower()

    ip_key = _key(client_ip, secret=secret, namespace="login-ip")
    email_ip_key = _key(
        f"{client_ip}\0{normalized_email}",
        secret=secret,
        namespace="login-email-ip",
    )

    result = connection.eval(
        _INCREMENT_LOGIN_SCRIPT,
        2,
        ip_key,
        email_ip_key,
        LOGIN_IP_LIMIT,
        LOGIN_EMAIL_LIMIT,
        LOGIN_WINDOW_SECONDS,
    )

    ip_count, email_ip_count, ip_ttl, email_ip_ttl = map(int, result)

    retry_after = 0

    if ip_count > LOGIN_IP_LIMIT:
        retry_after = max(retry_after, ip_ttl)

    if email_ip_count > LOGIN_EMAIL_LIMIT:
        retry_after = max(retry_after, email_ip_ttl)

    if retry_after:
        raise RateLimitExceeded(retry_after)



def clear_login_email_attempts(
    *,
    redis: Redis | None = None,
    client_ip: str,
    email: str,
    secret: str,
) -> None:
    """Clear the matching email-plus-IP counter after successful authentication."""
    connection = redis if redis is not None else get_redis_connection()

    normalized_email = email.strip().lower()

    email_ip_key = _key(
        f"{client_ip}\0{normalized_email}",
        secret=secret,
        namespace="login-email-ip",
    )

    connection.delete(email_ip_key)



def check_registration_rate_limit(
    *,
    redis: Redis | None = None,
    client_ip: str,
    secret: str,
) -> None:
    """Enforce the registration limit for a client IP."""
    connection = redis if redis is not None else get_redis_connection()
    ip_key = _key(client_ip, secret=secret, namespace="register-ip")

    _increment(
        connection,
        ip_key,
        limit=REGISTER_IP_LIMIT,
        window_seconds=REGISTER_WINDOW_SECONDS,
    )
