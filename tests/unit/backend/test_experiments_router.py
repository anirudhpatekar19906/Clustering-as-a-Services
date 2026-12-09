
"""Unit tests for experiment router validation and submission."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.routers.experiments as experiments_router
from backend.database import Base
from backend.models import Dataset, User
from backend.schemas.experiments import ExperimentCreateRequest


@pytest.fixture
def db():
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


def make_dataset(db, **overrides):
    owner = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
    )
    db.add(owner)
    db.commit()

    values = {
        "owner_id": owner.id,
        "original_filename": "sample.csv",
        "storage_key": f"datasets/{uuid4().hex}.csv",
        "sha256": "a" * 64,
        "file_size_bytes": 100,
        "row_count": 5,
        "column_count": 2,
        "column_names": ["feature_a", "feature_b"],
    }
    values.update(overrides)
    return Dataset(**values)


def make_request(**overrides):
    values = {
        "dataset_id": uuid4(),
        "n_clusters": 2,
        "features": None,
    }
    values.update(overrides)
    return ExperimentCreateRequest(**values)



def prepare_dataset(db):
    user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
    )
    db.add(user)
    db.commit()

    dataset = Dataset(
        owner_id=user.id,
        original_filename="sample.csv",
        storage_key=f"datasets/{uuid4().hex}.csv",
        sha256="a" * 64,
        file_size_bytes=100,
        row_count=5,
        column_count=2,
        column_names=["feature_a", "feature_b"],
    )
    db.add(dataset)
    db.commit()

    return user, dataset



def make_queue(job_id=None):
    connection = SimpleNamespace(ping=lambda: None)

    if job_id is None:
        job_id = uuid4()

    queue = SimpleNamespace(
        connection=connection,
        enqueue_call=lambda **kwargs: SimpleNamespace(
            id=kwargs["job_id"]
        ),
    )
    return queue, job_id


# ---------------------------------------------------------------------
# Dataset ownership
# ---------------------------------------------------------------------


def test_get_owned_dataset_returns_dataset(db):
    dataset = make_dataset(db)
    db.add(dataset)
    db.commit()

    result = experiments_router.get_owned_dataset(
        db, dataset.id, dataset.owner_id
    )

    assert result.id == dataset.id


def test_get_owned_dataset_rejects_another_users_dataset(db):
    dataset = make_dataset(db)
    db.add(dataset)
    db.commit()

    with pytest.raises(HTTPException) as error:
        experiments_router.get_owned_dataset(
            db, dataset.id, uuid4()
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Dataset not found"


def test_get_owned_dataset_rejects_unknown_dataset(db):
    with pytest.raises(HTTPException) as error:
        experiments_router.get_owned_dataset(
            db, uuid4(), uuid4()
        )

    assert error.value.status_code == 404


# ---------------------------------------------------------------------
# Experiment metadata validation
# ---------------------------------------------------------------------


def test_check_experiment_metadata_accepts_valid_request(db):
    dataset = make_dataset(db)

    experiments_router.check_experiment_metadata(
        make_request(), dataset
    )


@pytest.mark.parametrize("row_count", [None, 0, 1])
def test_check_experiment_metadata_rejects_too_few_rows(
    db, row_count
):
    dataset = make_dataset(db, row_count=row_count)

    with pytest.raises(HTTPException) as error:
        experiments_router.check_experiment_metadata(
            make_request(), dataset
        )

    assert error.value.status_code == 422
    assert error.value.detail == (
        "Dataset must contain at least two data rows"
    )


def test_check_experiment_metadata_rejects_too_many_clusters(db):
    dataset = make_dataset(db, row_count=3)

    with pytest.raises(HTTPException) as error:
        experiments_router.check_experiment_metadata(
            make_request(n_clusters=4), dataset
        )

    assert error.value.status_code == 422
    assert error.value.detail == (
        "n_clusters cannot exceed the dataset row count"
    )


@pytest.mark.parametrize("column_names", [None, []])
def test_check_experiment_metadata_rejects_missing_column_metadata(
    db, column_names
):
    dataset = make_dataset(db, column_names=column_names)

    with pytest.raises(HTTPException) as error:
        experiments_router.check_experiment_metadata(
            make_request(), dataset
        )

    assert error.value.status_code == 409
    assert error.value.detail == (
        "Dataset column metadata is unavailable"
    )


def test_check_experiment_metadata_accepts_explicit_features(db):
    dataset = make_dataset(db)

    experiments_router.check_experiment_metadata(
        make_request(features=["feature_a"]), dataset
    )


def test_check_experiment_metadata_rejects_unknown_features(db):
    dataset = make_dataset(db)

    with pytest.raises(HTTPException) as error:
        experiments_router.check_experiment_metadata(
            make_request(features=["feature_a", "unknown"]),
            dataset,
        )

    assert error.value.status_code == 422
    assert error.value.detail == {
        "unknown_features": ["unknown"]
    }


# ---------------------------------------------------------------------
# Preflight endpoint
# ---------------------------------------------------------------------


def test_preflight_returns_automatic_feature_selection(db):
    user, dataset = prepare_dataset(db)

    result = experiments_router.preflight_experiment(
        make_request(dataset_id=dataset.id),
        current_user=user,
        db=db,
    )

    assert result.dataset_id == dataset.id
    assert result.n_clusters == 2
    assert result.dataset_rows == 5
    assert result.available_columns == [
        "feature_a",
        "feature_b",
    ]
    assert result.selected_features is None
    assert result.feature_selection == "automatic"
    assert result.validation_scope == "metadata_only"


def test_preflight_returns_explicit_feature_selection(db):
    user, dataset = prepare_dataset(db)

    result = experiments_router.preflight_experiment(
        make_request(
            dataset_id=dataset.id,
            features=["feature_a"],
        ),
        current_user=user,
        db=db,
    )

    assert result.selected_features == ["feature_a"]
    assert result.feature_selection == "explicit"


def test_preflight_rejects_dataset_owned_by_another_user(db):
    _, dataset = prepare_dataset(db)

    another_user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
    )
    db.add(another_user)
    db.commit()

    with pytest.raises(HTTPException) as error:
        experiments_router.preflight_experiment(
            make_request(dataset_id=dataset.id),
            current_user=another_user,
            db=db,
        )

    assert error.value.status_code == 404


# ---------------------------------------------------------------------
# Experiment submission endpoint
# ---------------------------------------------------------------------



def test_submit_experiment_success(db, monkeypatch):
    user, dataset = prepare_dataset(db)

    experiment_id = uuid4()
    rq_job_id = uuid4()

    queue = SimpleNamespace(
        connection=SimpleNamespace(ping=lambda: None),
        enqueue_call=lambda **kwargs: SimpleNamespace(
            id=kwargs["job_id"]
        ),
    )

    captured = {}

    def fake_stage_experiment(session, owner_id, request):
        captured["owner_id"] = owner_id
        captured["request"] = request
        return SimpleNamespace(id=experiment_id)

    def fake_stage_job(
        session, experiment_id, owner_id, rq_job_id
    ):
        captured["experiment_id"] = experiment_id
        captured["rq_job_id"] = rq_job_id

    monkeypatch.setattr(
        experiments_router,
        "get_clustering_queue",
        lambda: queue,
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_experiment",
        fake_stage_experiment,
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_clustering_job",
        fake_stage_job,
    )
    monkeypatch.setattr(
        experiments_router,
        "uuid4",
        lambda: rq_job_id,
    )

    result = experiments_router.submit_experiment(
        make_request(dataset_id=dataset.id),
        current_user=user,
        db=db,
    )

    assert result.experiment_id == experiment_id
    assert result.job_id == rq_job_id
    assert result.dataset_id == dataset.id
    assert result.status == "submitted"
    assert captured["owner_id"] == user.id
    assert captured["experiment_id"] == experiment_id
    assert captured["rq_job_id"] == rq_job_id



def test_submit_experiment_rejects_unavailable_queue(db, monkeypatch):
    user, dataset = prepare_dataset(db)

    def fail_ping():
        raise RedisError("Redis unavailable")

    queue = SimpleNamespace(
        connection=SimpleNamespace(ping=fail_ping)
    )

    monkeypatch.setattr(
        experiments_router,
        "get_clustering_queue",
        lambda: queue,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.submit_experiment(
            make_request(dataset_id=dataset.id),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 503
    assert error.value.detail == (
        "Clustering queue is temporarily unavailable"
    )


def test_submit_experiment_rolls_back_staging_failure(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    queue, _ = make_queue()

    monkeypatch.setattr(
        experiments_router,
        "get_clustering_queue",
        lambda: queue,
    )

    def fail_staging(*args, **kwargs):
        raise ValueError("staging failed")

    monkeypatch.setattr(
        experiments_router,
        "stage_experiment",
        fail_staging,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.submit_experiment(
            make_request(dataset_id=dataset.id),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 500
    assert error.value.detail == (
        "Could not create experiment and job records"
    )


def test_submit_experiment_preserves_records_when_enqueue_fails(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    experiment_id = uuid4()
    rq_job_id = uuid4()

    queue = SimpleNamespace(
        connection=SimpleNamespace(ping=lambda: None),
        enqueue_call=lambda **kwargs: (
            _raise_redis_error()
        ),
    )

    monkeypatch.setattr(
        experiments_router,
        "get_clustering_queue",
        lambda: queue,
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_experiment",
        lambda *args, **kwargs: SimpleNamespace(
            id=experiment_id
        ),
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_clustering_job",
        lambda *args, **kwargs: None,
    )

    # Keep the expected ID deterministic.
    monkeypatch.setattr(
        experiments_router,
        "uuid4",
        lambda: rq_job_id,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.submit_experiment(
            make_request(dataset_id=dataset.id),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 503
    assert error.value.detail["state"] == "unconfirmed"
    assert error.value.detail["experiment_id"] == str(experiment_id)
    assert error.value.detail["job_id"] == str(rq_job_id)


def test_submit_experiment_rejects_returned_job_id_mismatch(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    experiment_id = uuid4()
    expected_job_id = uuid4()

    queue = SimpleNamespace(
        connection=SimpleNamespace(ping=lambda: None),
        enqueue_call=lambda **kwargs: SimpleNamespace(
            id=str(uuid4())
        ),
    )

    monkeypatch.setattr(
        experiments_router,
        "get_clustering_queue",
        lambda: queue,
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_experiment",
        lambda *args, **kwargs: SimpleNamespace(
            id=experiment_id
        ),
    )
    monkeypatch.setattr(
        experiments_router,
        "stage_clustering_job",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "uuid4",
        lambda: expected_job_id,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.submit_experiment(
            make_request(dataset_id=dataset.id),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 503
    assert error.value.detail == (
        "Job ID mismatch after enqueue; reconciliation is required"
    )


def _raise_redis_error():
    raise RedisError("Redis enqueue failed")
