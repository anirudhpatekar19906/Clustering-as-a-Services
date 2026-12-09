"""Unit tests for authentication endpoints and dependencies."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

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
    """Provide a test-only JWT signing key."""
    return Settings(
        _env_file=None,
        jwt_secret_key="test-secret-key-that-is-long-enough",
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


def test_register_creates_user(db, monkeypatch):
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

    user = auth.register(payload, db)

    assert user.email == "new@example.test"
    assert user.password_hash == "hashed:a-long-test-password"
    assert user.display_name == "New User"
    assert user.is_active is True


def test_register_rejects_existing_email(db):
    user = create_user(db, email="existing@example.test")
    payload = UserRegistrationRequest(
        email=user.email,
        password="a-long-test-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.register(payload, db)

    assert error.value.status_code == 409
    assert error.value.detail == "Email already registered"


def test_register_handles_database_integrity_conflict(db, monkeypatch):
    def raise_integrity_error():
        raise IntegrityError("INSERT", {}, Exception("duplicate"))

    monkeypatch.setattr(db, "commit", raise_integrity_error)
    monkeypatch.setattr(auth, "hash_password", lambda password: "hashed")

    payload = UserRegistrationRequest(
        email="race@example.test",
        password="a-long-test-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.register(payload, db)

    assert error.value.status_code == 409
    assert error.value.detail == "Email already registered"


def test_login_returns_access_token_for_valid_credentials(
    db,
    settings,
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

    result = auth.login(payload, db, settings)

    assert result.access_token == "test-access-token"
    assert result.token_type == "bearer"
    assert result.expires_in == settings.access_token_expire_minutes * 60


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
        auth.login(payload, db, settings)

    assert error.value.status_code == 401
    assert error.value.detail == "Invalid email or password"
    assert error.value.headers["WWW-Authenticate"] == "Bearer"


def test_login_returns_503_without_signing_key(db):
    settings = Settings(_env_file=None)
    payload = UserLoginRequest(
        email="user@example.test",
        password="correct-password",
    )

    with pytest.raises(HTTPException) as error:
        auth.login(payload, db, settings)

    assert error.value.status_code == 503


def test_read_my_profile_returns_current_user(db):
    user = create_user(db)

    result = auth.read_my_profile(user)

    assert result is user