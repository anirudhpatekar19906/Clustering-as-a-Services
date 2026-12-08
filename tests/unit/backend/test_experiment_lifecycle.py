
"""Tests for experiment creation, ownership, and completion lifecycle."""

from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.experiment_lifecycle as lifecycle
from backend.database import Base
from backend.models import Dataset, Experiment, User
from backend.schemas.experiments import ExperimentCreateRequest


@pytest.fixture
def db():
    """Create an isolated in-memory database for each test."""
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(engine)

    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    with session_factory() as session:
        yield session

    engine.dispose()


def create_dataset(db):
    """Create a valid user and dataset."""
    user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-password-hash",
    )
    db.add(user)
    db.flush()

    dataset = Dataset(
        owner_id=user.id,
        original_filename="customers.csv",
        storage_key=f"{uuid4().hex}.csv",
        sha256="a" * 64,
        file_size_bytes=100,
        row_count=10,
        column_count=2,
        column_names=["age", "income"],
    )
    db.add(dataset)
    db.commit()

    return user, dataset


def create_request(dataset_id):
    """Build a valid experiment request."""
    return ExperimentCreateRequest(
        dataset_id=dataset_id,
        n_clusters=2,
        features=["age", "income"],
        scaling="standardize",
        missing_values="median",
        init="kmeans++",
        max_iter=300,
        tolerance=0.0001,
        n_init=3,
        random_state=42,
        include_silhouette=True,
        silhouette_sample_size=10,
    )


def test_stage_experiment_persists_configuration(db):
    """Experiment creation must preserve submitted settings."""
    user, dataset = create_dataset(db)
    request = create_request(dataset.id)

    experiment = lifecycle.stage_experiment(
        db,
        owner_id=user.id,
        request=request,
    )
    db.commit()

    assert isinstance(experiment, Experiment)
    assert experiment.owner_id == user.id
    assert experiment.dataset_id == dataset.id
    assert experiment.algorithm == lifecycle.ALGORITHM
    assert experiment.model_version == lifecycle.MODEL_VERSION
    assert experiment.n_clusters == 2

    assert experiment.algorithm_config["n_clusters"] == 2
    assert experiment.algorithm_config["init"] == "kmeans++"
    assert experiment.algorithm_config["random_state"] == 42

    assert experiment.preprocessing_config == {
        "features": ["age", "income"],
        "method": "standardize",
        "missing_values": "median",
    }


def test_get_owned_experiment_returns_experiment_to_owner(db):
    """An owner must be able to retrieve their experiment."""
    user, dataset = create_dataset(db)

    experiment = lifecycle.stage_experiment(
        db,
        owner_id=user.id,
        request=create_request(dataset.id),
    )
    db.commit()

    result = lifecycle.get_owned_experiment(
        db,
        experiment.id,
        user.id,
    )

    assert result is not None
    assert result.id == experiment.id
    assert result.owner_id == user.id


def test_get_owned_experiment_hides_another_users_experiment(db):
    """A different user must not retrieve the experiment."""
    user, dataset = create_dataset(db)

    experiment = lifecycle.stage_experiment(
        db,
        owner_id=user.id,
        request=create_request(dataset.id),
    )
    db.commit()

    result = lifecycle.get_owned_experiment(
        db,
        experiment.id,
        uuid4(),
    )

    assert result is None


def test_complete_experiment_rejects_missing_experiment(db):
    """Completion must reject an unknown experiment ID."""
    with pytest.raises(
        ValueError,
        match="Experiment not found",
    ):
        lifecycle.complete_experiment(
            db,
            uuid4(),
            {"n_clusters": 2},
        )


def test_complete_experiment_rejects_cluster_count_mismatch(
    db,
    monkeypatch,
):
    """A result cannot change the experiment's configured cluster count."""
    user, dataset = create_dataset(db)

    experiment = lifecycle.stage_experiment(
        db,
        owner_id=user.id,
        request=create_request(dataset.id),
    )
    db.commit()

    def unexpected_save(*args, **kwargs):
        raise AssertionError(
            "Invalid results must not be persisted"
        )

    monkeypatch.setattr(
        lifecycle,
        "save_completed_result",
        unexpected_save,
    )

    with pytest.raises(
        ValueError,
        match="Result cluster count does not match experiment",
    ):
        lifecycle.complete_experiment(
            db,
            experiment.id,
            {"n_clusters": 3},
        )


def test_complete_experiment_delegates_valid_result_persistence(
    db,
    monkeypatch,
):
    """Valid results must be delegated to the result-store helper."""
    user, dataset = create_dataset(db)

    experiment = lifecycle.stage_experiment(
        db,
        owner_id=user.id,
        request=create_request(dataset.id),
    )
    db.commit()

    result_payload = {
        "n_clusters": 2,
        "n_samples": 10,
    }

    captured = {}

    def fake_save(session, experiment_id, payload):
        captured["session"] = session
        captured["experiment_id"] = experiment_id
        captured["payload"] = payload

    monkeypatch.setattr(
        lifecycle,
        "save_completed_result",
        fake_save,
    )

    completed = lifecycle.complete_experiment(
        db,
        experiment.id,
        result_payload,
    )

    assert completed.id == experiment.id
    assert captured["session"] is db
    assert captured["experiment_id"] == experiment.id
    assert captured["payload"] == result_payload
