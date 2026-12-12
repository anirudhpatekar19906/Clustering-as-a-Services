"""Unit tests for authentication endpoints and dependencies."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from backend.database import Base
from backend.models import User
from backend.routers import auth
from backend.schemas.auth import UserLoginRequest, UserRegistrationRequest
from backend.security import InvalidAccessTokenError
from configuration.settings import Settings


@pytest.fixture
def db():
    """Create an isolated in-memory SQLite database."""
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    with factory() as session:
        yield session

    engine.dispose()


@pytest.fixture
def settings():
    """Provide test-only authentication and rate-limit signing keys."""
    return Settings(
        _env_file=None,
        jwt_secret_key="test-secret-key-that-is-long-enough",
        rate_limit_secret_key="test-rate-limit-secret-that-is-long-enough",
    )

@pytest.fixture
def client_request():
    """Provide a simulated client request."""
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "scheme": "http",
        }
    )


@pytest.fixture(autouse=True)
def bypass_rate_limits(monkeypatch):
    """Keep existing endpoint tests independent of Redis."""
    monkeypatch.setattr(
        auth.rate_limiting,
        "check_login_rate_limit",
        lambda **kwargs: None,
    )
    monkeypatch.setattr(
        auth.rate_limiting,
        "check_registration_rate_limit",
        lambda **kwargs: None,
    )
    monkeypatch.setattr(
        auth.rate_limiting,
        "clear_login_email_attempts",
        lambda **kwargs: None,
    )


def create_user(db, *, active=True, email=None):
    """Insert a user into the isolated database."""
    user = User(
        email=email or f"{uuid4().hex}@example.test",
        password_hash="stored-password-hash",
        display_name="Test User",
        is_active=active,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_ensure_token_signing_available_accepts_configured_key(settings):
    auth.ensure_token_signing_available(settings)


def test_ensure_token_signing_available_returns_503_without_key():
    settings = Settings(_env_file=None)

    with pytest.raises(HTTPException) as error:
        auth.ensure_token_signing_available(settings)

    assert error.value.status_code == 503
    assert error.value.detail == "Authentication is temporarily unavailable"


def test_get_current_user_rejects_missing_credentials(db, settings):
    with pytest.raises(HTTPException) as error:
        auth.get_current_user(None, db, settings)

    assert error.value.status_code == 401
    assert error.value.detail == "Authentication required"
    assert error.value.headers["WWW-Authenticate"] == "Bearer"


def test_get_current_user_rejects_invalid_token(db, settings, monkeypatch):
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="invalid-token",
    )

    def reject_token(*args, **kwargs):
        raise InvalidAccessTokenError("invalid")

    monkeypatch.setattr(auth, "decode_access_token", reject_token)

    with pytest.raises(HTTPException) as error:
        auth.get_current_user(credentials, db, settings)

    assert error.value.status_code == 401
    assert error.value.detail == "Invalid or expired access token"


def test_get_current_user_rejects_missing_user(db, settings, monkeypatch):
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="valid-token",
    )
    monkeypatch.setattr(auth, "decode_access_token", lambda *a, **k: uuid4())

    with pytest.raises(HTTPException) as error:
        auth.get_current_user(credentials, db, settings)

    assert error.value.status_code == 401


def test_get_current_user_rejects_inactive_user(db, settings, monkeypatch):
    user = create_user(db, active=False)
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="valid-token",
    )
    monkeypatch.setattr(
        auth,
        "decode_access_token",
        lambda *a, **k: user.id,
    )

    with pytest.raises(HTTPException) as error:
        auth.get_current_user(credentials, db, settings)

    assert error.value.status_code == 401


def test_get_current_user_returns_active_user(db, settings, monkeypatch):
    user = create_user(db)
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="valid-token",
    )
    monkeypatch.setattr(
        auth,
        "decode_access_token",
        lambda *a, **k: user.id,
    )

    result = auth.get_current_user(credentials, db, settings)

    assert result.id == user.id
    assert result.email == user.email


def test_register_creates_user(db, client_request, settings, monkeypatch):
    monkeypatch.setattr(
        auth,
        "hash_password",
        lambda password: f"hashed:{password}",
    )
    payload = UserRegistrationRequest(
        email="  NEW@EXAMPLE.TEST ",
        password="a-long-test-password",
        display_name="  New User  ",
    )

    user = auth.register(payload, client_request, db, settings)

    assert user.email == "new@example.test"
    assert user.password_hash == "hashed:a-long-test-password"
    assert user.display_name == "New User"
    assert user.is_active is True



def test_register_returns_429_when_rate_limit_exceeded(
    db,
    settings,
    client_request,
    monkeypatch,
):
    def reject_rate_limit(**kwargs):
        raise auth.rate_limiting.RateLimitExceeded(1800)

    monkeypatch.setattr(
        auth.rate_limiting,
        "check_registration_rate_limit",
        reject_rate_limit,
    )

    payload = UserRegistrationRequest(
        email="new@example.test",
        password="a-long-test-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.register(payload, client_request, db, settings)

    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "1800"
    assert error.value.detail == (
        "Too many authentication attempts. Please try again later."
    )



def test_register_rejects_existing_email(db, client_request, settings):
    user = create_user(db, email="existing@example.test")
    payload = UserRegistrationRequest(
        email=user.email,
        password="a-long-test-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.register(payload, client_request, db, settings)

    assert error.value.status_code == 409
    assert error.value.detail == "Email already registered"


def test_register_handles_database_integrity_conflict(
    db,
    client_request,
    settings,
    monkeypatch,
):
    def raise_integrity_error():
        raise IntegrityError("INSERT", {}, Exception("duplicate"))

    monkeypatch.setattr(db, "commit", raise_integrity_error)
    monkeypatch.setattr(auth, "hash_password", lambda password: "hashed")

    payload = UserRegistrationRequest(
        email="race@example.test",
        password="a-long-test-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.register(payload, client_request, db, settings)

    assert error.value.status_code == 409
    assert error.value.detail == "Email already registered"


def test_login_returns_access_token_for_valid_credentials(
    db,
    settings,
    client_request,
    monkeypatch,
):
    user = create_user(db, email="login@example.test")
    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda password, stored_hash: (
            password == "correct-password"
            and stored_hash == user.password_hash
        ),
    )
    monkeypatch.setattr(
        auth,
        "create_access_token",
        lambda user_id, settings: "test-access-token",
    )

    payload = UserLoginRequest(
        email=user.email,
        password="correct-password",
    )

    result = auth.login(payload, client_request, db, settings)

    assert result.access_token == "test-access-token"
    assert result.token_type == "bearer"
    assert result.expires_in == settings.access_token_expire_minutes * 60



def test_successful_login_clears_matching_email_ip_counter(
    db,
    settings,
    client_request,
    monkeypatch,
):
    user = create_user(db, email="login@example.test")

    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda password, stored_hash: password == "correct-password",
    )
    monkeypatch.setattr(
        auth,
        "create_access_token",
        lambda user_id, settings: "test-access-token",
    )

    cleared_counters = []

    def record_clear(**kwargs):
        cleared_counters.append(kwargs)

    monkeypatch.setattr(
        auth.rate_limiting,
        "clear_login_email_attempts",
        record_clear,
    )

    payload = UserLoginRequest(
        email=user.email,
        password="correct-password",
    )

    result = auth.login(payload, client_request, db, settings)

    assert result.access_token == "test-access-token"
    assert len(cleared_counters) == 1
    assert cleared_counters[0]["client_ip"] == "127.0.0.1"
    assert cleared_counters[0]["email"] == user.email
    assert cleared_counters[0]["secret"] == (
        settings.require_rate_limit_secret_key()
    )



def test_login_returns_503_when_counter_clearing_fails(
    db,
    settings,
    client_request,
    monkeypatch,
):
    from redis.exceptions import RedisError

    user = create_user(db, email="login@example.test")

    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda password, stored_hash: True,
    )

    def fail_to_clear(**kwargs):
        raise RedisError("Redis connection failed")

    monkeypatch.setattr(
        auth.rate_limiting,
        "clear_login_email_attempts",
        fail_to_clear,
    )

    payload = UserLoginRequest(
        email=user.email,
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 503
    assert error.value.detail == "Authentication is temporarily unavailable"



@pytest.mark.parametrize(
    ("email", "password", "active"),
    [
        ("missing@example.test", "correct-password", True),
        ("wrong@example.test", "wrong-password", True),
        ("inactive@example.test", "correct-password", False),
    ],
)
def test_login_rejects_invalid_credentials(
    db,
    settings,
    client_request,
    monkeypatch,
    email,
    password,
    active,
):
    if email != "missing@example.test":
        create_user(db, email=email, active=active)

    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda supplied, stored: supplied == "correct-password",
    )

    payload = UserLoginRequest(
        email=email,
        password=password,
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 401
    assert error.value.detail == "Invalid email or password"
    assert error.value.headers["WWW-Authenticate"] == "Bearer"



def test_login_returns_429_when_rate_limit_exceeded(
    db,
    settings,
    client_request,
    monkeypatch,
):
    def reject_rate_limit(**kwargs):
        raise auth.rate_limiting.RateLimitExceeded(300)

    monkeypatch.setattr(
        auth.rate_limiting,
        "check_login_rate_limit",
        reject_rate_limit,
    )

    payload = UserLoginRequest(
        email="user@example.test",
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "300"
    assert error.value.detail == (
        "Too many authentication attempts. Please try again later."
    )


def test_login_returns_503_when_redis_is_unavailable(
    db,
    settings,
    client_request,
    monkeypatch,
):
    def raise_redis_error(**kwargs):
        from redis.exceptions import RedisError

        raise RedisError("Redis connection failed")

    monkeypatch.setattr(
        auth.rate_limiting,
        "check_login_rate_limit",
        raise_redis_error,
    )

    payload = UserLoginRequest(
        email="user@example.test",
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 503
    assert error.value.detail == "Authentication is temporarily unavailable"



def test_login_returns_503_without_rate_limit_secret(
    db,
    client_request,
    monkeypatch,
):
    settings = Settings(
        _env_file=None,
        jwt_secret_key="test-secret-key-that-is-long-enough",
    )

    payload = UserLoginRequest(
        email="user@example.test",
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 503
    assert error.value.detail == "Authentication is temporarily unavailable"



def test_login_returns_503_without_signing_key(db, client_request):
    settings = Settings(_env_file=None)
    payload = UserLoginRequest(
        email="user@example.test",
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, client_request, db, settings)

    assert error.value.status_code == 503


def test_read_my_profile_returns_current_user(db):
    user = create_user(db)

    result = auth.read_my_profile(user)

    assert result is user
