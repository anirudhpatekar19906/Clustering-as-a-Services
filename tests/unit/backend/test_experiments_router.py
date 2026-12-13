
"""Unit tests for experiment router validation and submission."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError
from rq.exceptions import NoSuchJobError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.routers.experiments as experiments_router
from backend.database import Base
from backend.models import (
    ClusteringJob,
    Dataset,
    Experiment,
    JobStatus,
    User,
)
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


def test_check_experiment_metadata_accepts_categorical_features(db):
    dataset = make_dataset(db)

    experiments_router.check_experiment_metadata(
        make_request(
            features=["feature_a", "feature_b"],
            categorical_features=["feature_b"],
        ),
        dataset,
    )


def test_check_experiment_metadata_rejects_unknown_categorical_features(db):
    dataset = make_dataset(db)

    with pytest.raises(HTTPException) as error:
        experiments_router.check_experiment_metadata(
            make_request(
                features=None,
                categorical_features=["unknown"],
            ),
            dataset,
        )

    assert error.value.status_code == 422
    assert error.value.detail == {
        "unknown_features": ["unknown"]
    }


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



# ---------------------------------------------------------------------
# RQ job ownership and status mapping
# ---------------------------------------------------------------------


def test_get_owned_clustering_job_returns_owned_job(monkeypatch):
    job_id = uuid4()
    user_id = uuid4()
    expected_job = SimpleNamespace(
        get_meta=lambda refresh: {
            "owner_id": str(user_id),
            "type": "clustering",
            "dataset_id": str(uuid4()),
        },
        origin=experiments_router.CLUSTERING_QUEUE_NAME,
        func_name=experiments_router.TASK_FUNCTION,
    )

    captured = {}

    def fake_fetch(received_id, connection):
        captured["job_id"] = received_id
        captured["connection"] = connection
        return expected_job

    connection = object()

    monkeypatch.setattr(
        experiments_router.Job, "fetch", fake_fetch
    )
    monkeypatch.setattr(
        experiments_router,
        "get_redis_connection",
        lambda: connection,
    )

    result = experiments_router.get_owned_clustering_job(
        job_id, user_id
    )

    assert result is expected_job
    assert captured["job_id"] == str(job_id)
    assert captured["connection"] is connection


def test_get_owned_clustering_job_rejects_missing_job(monkeypatch):
    monkeypatch.setattr(
        experiments_router.Job,
        "fetch",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            NoSuchJobError("missing")
        ),
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_owned_clustering_job(
            uuid4(), uuid4()
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Job not found"


def test_get_owned_clustering_job_handles_redis_error(monkeypatch):
    monkeypatch.setattr(
        experiments_router.Job,
        "fetch",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RedisError("connection failed")
        ),
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_owned_clustering_job(
            uuid4(), uuid4()
        )

    assert error.value.status_code == 503
    assert error.value.detail == (
        "Clustering queue is temporarily unavailable"
    )


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        [],
        {},
        {"owner_id": str(uuid4()), "type": "clustering",
         "dataset_id": str(uuid4())},
        {"owner_id": "owner", "type": "other",
         "dataset_id": str(uuid4())},
        {"owner_id": "owner", "type": "clustering",
         "dataset_id": None},
    ],
)
def test_get_owned_clustering_job_rejects_invalid_metadata(
    monkeypatch, metadata
):
    user_id = uuid4()
    job = SimpleNamespace(
        get_meta=lambda refresh: metadata,
        origin=experiments_router.CLUSTERING_QUEUE_NAME,
        func_name=experiments_router.TASK_FUNCTION,
    )

    monkeypatch.setattr(
        experiments_router.Job,
        "fetch",
        lambda *args, **kwargs: job,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_redis_connection",
        lambda: object(),
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_owned_clustering_job(
            uuid4(), user_id
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Job not found"


@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [
        ("created", "queued"),
        ("queued", "queued"),
        ("deferred", "queued"),
        ("scheduled", "queued"),
        ("rate_limited", "queued"),
        ("ready_to_enqueue", "queued"),
        ("started", "running"),
        ("finished", "completed"),
        ("failed", "failed"),
        ("stopped", "failed"),
        ("canceled", "cancelled"),
    ],
)
def test_public_job_status_maps_rq_states(raw_status, expected):
    assert (
        experiments_router._public_job_status(raw_status)
        == expected
    )


def test_public_job_status_accepts_enum_like_value():
    raw_status = SimpleNamespace(value="started")

    assert (
        experiments_router._public_job_status(raw_status)
        == "running"
    )


def test_public_job_status_rejects_unknown_state():
    with pytest.raises(HTTPException) as error:
        experiments_router._public_job_status("unknown-state")

    assert error.value.status_code == 503
    assert error.value.detail == "Job status unavailable"


# ---------------------------------------------------------------------
# Experiment history
# ---------------------------------------------------------------------


def make_experiment(db, owner_id, dataset_id, **overrides):
    values = {
        "owner_id": owner_id,
        "dataset_id": dataset_id,
        "name": "Test experiment",
        "algorithm": "custom_kmeans",
        "n_clusters": 2,
        "model_version": "kmeans-v1",
        "algorithm_config": {"n_clusters": 2},
        "preprocessing_config": {"scaling": "standardize"},
    }
    values.update(overrides)

    experiment = Experiment(**values)
    db.add(experiment)
    db.commit()
    db.refresh(experiment)
    return experiment


def test_list_experiment_history_returns_empty_list(db):
    user, _ = prepare_dataset(db)

    result = experiments_router.list_experiment_history(
        limit=20,
        offset=0,
        current_user=user,
        db=db,
    )

    assert result.items == []
    assert result.total == 0
    assert result.limit == 20
    assert result.offset == 0


def test_list_experiment_history_returns_owned_experiments(db):
    user, dataset = prepare_dataset(db)
    first = make_experiment(db, user.id, dataset.id)
    second = make_experiment(
        db,
        user.id,
        dataset.id,
        name="Second experiment",
    )

    other_user, other_dataset = prepare_dataset(db)
    make_experiment(db, other_user.id, other_dataset.id)

    result = experiments_router.list_experiment_history(
        limit=20,
        offset=0,
        current_user=user,
        db=db,
    )

    assert result.total == 2
    assert len(result.items) == 2
    assert {item.experiment_id for item in result.items} == {
        first.id,
        second.id,
    }
    assert all(item.result_available is False for item in result.items)


def test_list_experiment_history_applies_pagination(db):
    user, dataset = prepare_dataset(db)

    for index in range(3):
        make_experiment(
            db,
            user.id,
            dataset.id,
            name=f"Experiment {index}",
        )

    result = experiments_router.list_experiment_history(
        limit=1,
        offset=1,
        current_user=user,
        db=db,
    )

    assert result.total == 3
    assert len(result.items) == 1
    assert result.limit == 1
    assert result.offset == 1


def test_get_experiment_history_detail_returns_experiment_without_result(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    experiment = make_experiment(db, user.id, dataset.id)

    captured = {}

    def fake_load_result(
        session, experiment_id, include_labels
    ):
        captured["experiment_id"] = experiment_id
        captured["include_labels"] = include_labels

    monkeypatch.setattr(
        experiments_router,
        "load_completed_result",
        fake_load_result,
    )

    result = experiments_router.get_experiment_history_detail(
        experiment.id,
        include_labels=True,
        current_user=user,
        db=db,
    )

    assert result.experiment_id == experiment.id
    assert result.dataset_id == dataset.id
    assert result.name == "Test experiment"
    assert result.algorithm == "custom_kmeans"
    assert result.n_clusters == 2
    assert result.result_available is False
    assert result.result is None
    assert result.algorithm_config == {"n_clusters": 2}
    assert result.preprocessing_config == {
        "scaling": "standardize"
    }
    assert captured == {
        "experiment_id": experiment.id,
        "include_labels": True,
    }


def test_get_experiment_history_detail_rejects_missing_experiment(
    db, monkeypatch
):
    user, _ = prepare_dataset(db)

    monkeypatch.setattr(
        experiments_router,
        "get_owned_experiment",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_experiment_history_detail(
            uuid4(),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Experiment not found"


@pytest.mark.parametrize(
    "invalid_result",
    [
        {"invalid": "result"},
        ["not", "a", "dictionary"],
    ],
)
def test_get_experiment_history_detail_rejects_invalid_saved_result(
    db, monkeypatch, invalid_result
):
    user, dataset = prepare_dataset(db)
    experiment = make_experiment(db, user.id, dataset.id)

    monkeypatch.setattr(
        experiments_router,
        "load_completed_result",
        lambda *args, **kwargs: invalid_result,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_experiment_history_detail(
            experiment.id,
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 502
    assert error.value.detail == (
        "Saved experiment result unavailable"
    )



# ---------------------------------------------------------------------
# Persistent PostgreSQL job status
# ---------------------------------------------------------------------


def make_persisted_job(db, user, dataset, **overrides):
    experiment = make_experiment(db, user.id, dataset.id)
    rq_job_id = uuid4()

    values = {
        "experiment_id": experiment.id,
        "rq_job_id": str(rq_job_id),
        "status": JobStatus.QUEUED,
    }
    values.update(overrides)

    job = ClusteringJob(**values)
    db.add(job)
    db.commit()
    db.refresh(job)

    return experiment, job, rq_job_id


def test_read_persisted_job_status_returns_queued_job(db):
    user, dataset = prepare_dataset(db)
    experiment, _job, rq_job_id = make_persisted_job(
        db, user, dataset
    )

    result = experiments_router._read_persisted_job_status(
        db,
        job_id=rq_job_id,
        user_id=user.id,
        include_labels=False,
    )

    assert result is not None
    assert result.job_id == rq_job_id
    assert result.dataset_id == dataset.id
    assert result.experiment_id == experiment.id
    assert result.status == "queued"
    assert result.status_source == "postgresql"
    assert result.result is None
    assert result.enqueued_at is None


def test_read_persisted_job_status_returns_none_for_unknown_job(db):
    user, _ = prepare_dataset(db)

    result = experiments_router._read_persisted_job_status(
        db,
        job_id=uuid4(),
        user_id=user.id,
        include_labels=False,
    )

    assert result is None


def test_read_persisted_job_status_hides_another_users_job(db):
    user, dataset = prepare_dataset(db)
    _, _, rq_job_id = make_persisted_job(db, user, dataset)

    with pytest.raises(HTTPException) as error:
        experiments_router._read_persisted_job_status(
            db,
            job_id=rq_job_id,
            user_id=uuid4(),
            include_labels=False,
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Job not found"


def test_read_persisted_job_status_loads_completed_result(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    experiment, _, rq_job_id = make_persisted_job(
        db,
        user,
        dataset,
        status=JobStatus.SUCCEEDED,
    )

    captured = {}

    def fake_load_result(session, experiment_id, include_labels):
        captured["experiment_id"] = experiment_id
        captured["include_labels"] = include_labels

    monkeypatch.setattr(
        experiments_router,
        "load_completed_result",
        fake_load_result,
    )

    result = experiments_router._read_persisted_job_status(
        db,
        job_id=rq_job_id,
        user_id=user.id,
        include_labels=True,
    )

    assert result is not None
    assert result.status == "completed"
    assert result.status_source == "postgresql"
    assert result.result is None
    assert result.message == (
        "Clustering succeeded, but its saved result is unavailable."
    )
    assert captured == {
        "experiment_id": experiment.id,
        "include_labels": True,
    }


def test_read_persisted_job_status_rejects_corrupt_completed_result(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    _, _, rq_job_id = make_persisted_job(
        db,
        user,
        dataset,
        status=JobStatus.SUCCEEDED,
    )

    monkeypatch.setattr(
        experiments_router,
        "load_completed_result",
        lambda *args, **kwargs: {"invalid": "result"},
    )

    with pytest.raises(HTTPException) as error:
        experiments_router._read_persisted_job_status(
            db,
            job_id=rq_job_id,
            user_id=user.id,
            include_labels=False,
        )

    assert error.value.status_code == 502
    assert error.value.detail == "Saved job result unavailable"


def test_get_clustering_job_status_prefers_persisted_status(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    _, _, rq_job_id = make_persisted_job(db, user, dataset)

    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: pytest.fail(
            "Redis fallback should not be called"
        ),
    )

    result = experiments_router.get_clustering_job_status(
        rq_job_id,
        current_user=user,
        db=db,
    )

    assert result.status == "queued"
    assert result.status_source == "postgresql"


# ---------------------------------------------------------------------
# Legacy Redis/RQ job-status fallback
# ---------------------------------------------------------------------


def make_legacy_job(
    user,
    dataset_id,
    *,
    status="queued",
    result=None,
    experiment_id=None,
):
    metadata = {
        "dataset_id": str(dataset_id),
    }

    if experiment_id is not None:
        metadata["experiment_id"] = str(experiment_id)

    return SimpleNamespace(
        meta=metadata,
        get_status=lambda refresh: status,
        return_value=lambda: result,
        enqueued_at=None,
        started_at=None,
        ended_at=None,
    )


def test_get_clustering_job_status_uses_legacy_redis_fallback(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    job_id = uuid4()
    experiment_id = uuid4()

    job = make_legacy_job(
        user,
        dataset.id,
        status="started",
        experiment_id=experiment_id,
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    result = experiments_router.get_clustering_job_status(
        job_id,
        current_user=user,
        db=db,
    )

    assert result.job_id == job_id
    assert result.dataset_id == dataset.id
    assert result.experiment_id == experiment_id
    assert result.status == "running"
    assert result.status_source == "redis"


def test_get_clustering_job_status_rejects_invalid_legacy_dataset_id(
    db, monkeypatch
):
    user, _ = prepare_dataset(db)

    job = SimpleNamespace(
        meta={"dataset_id": "not-a-valid-uuid"},
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_clustering_job_status(
            uuid4(),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Job not found"


def test_get_clustering_job_status_handles_legacy_redis_error(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)

    job = SimpleNamespace(
        meta={"dataset_id": str(dataset.id)},
        get_status=lambda refresh: (_ for _ in ()).throw(
            RedisError("Redis unavailable")
        ),
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_clustering_job_status(
            uuid4(),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 503
    assert error.value.detail == (
        "Clustering queue is temporarily unavailable"
    )


def test_get_clustering_job_status_rejects_invalid_result_envelope(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)

    job = make_legacy_job(
        user,
        dataset.id,
        status="finished",
        result={
            "owner_id": str(uuid4()),
            "dataset_id": str(dataset.id),
            "result": {},
        },
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_clustering_job_status(
            uuid4(),
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 502
    assert error.value.detail == "Job result unavailable"



def test_submit_experiment_rolls_back_unexpected_staging_exception(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    queue, _ = make_queue()

    rollback_called = False

    def tracked_rollback():
        nonlocal rollback_called
        rollback_called = True

    def fail_staging(*args, **kwargs):
        raise LookupError("unexpected staging error")

    monkeypatch.setattr(db, "rollback", tracked_rollback)
    monkeypatch.setattr(
        experiments_router, "get_clustering_queue", lambda: queue
    )
    monkeypatch.setattr(
        experiments_router, "stage_experiment", fail_staging
    )

    with pytest.raises(LookupError, match="unexpected staging error"):
        experiments_router.submit_experiment(
            make_request(dataset_id=dataset.id),
            current_user=user,
            db=db,
        )

    assert rollback_called


def test_read_persisted_job_status_rejects_unknown_normalized_state(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    _, job, rq_job_id = make_persisted_job(db, user, dataset)

    def reject_state(_status):
        raise ValueError("unknown persisted state")

    monkeypatch.setattr(
        experiments_router, "_normalize_state", reject_state
    )

    with pytest.raises(HTTPException) as error:
        experiments_router._read_persisted_job_status(
            db,
            job_id=job.rq_job_id if hasattr(job, "rq_job_id") else rq_job_id,
            user_id=user.id,
            include_labels=False,
        )

    assert error.value.status_code == 503
    assert error.value.detail == "Job status unavailable"


def test_get_clustering_job_status_rejects_invalid_legacy_result(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    job_id = uuid4()

    job = make_legacy_job(
        user,
        dataset.id,
        status="finished",
        result={
            "owner_id": str(user.id),
            "dataset_id": str(dataset.id),
            "result": {},
        },
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    with pytest.raises(HTTPException) as error:
        experiments_router.get_clustering_job_status(
            job_id,
            current_user=user,
            db=db,
        )

    assert error.value.status_code == 502
    assert error.value.detail == "Job result unavailable"


def test_get_clustering_job_status_strips_labels_and_ignores_invalid_experiment_id(
    db, monkeypatch
):
    user, dataset = prepare_dataset(db)
    job_id = uuid4()

    valid_result = {
        "algorithm": "custom_kmeans",
        "model_version": "kmeans-v1",
        "n_samples": 4,
        "n_clusters": 2,
        "features": ["age", "income"],
        "centroids": [[25.0, 30000.0], [45.0, 70000.0]],
        "scaled_centroids": [[-1.0, -1.0], [1.0, 1.0]],
        "metrics": {
            "sse": 0.25,
            "cluster_sizes": {0: 2, 1: 2},
            "silhouette_score": 0.75,
            "n_samples": 4,
            "n_clusters": 2,
            "silhouette_sample_size": 4,
            "silhouette_is_approximate": False,
        },
        "preprocessing_config": {
            "features": ["age", "income"],
            "method": "standardize",
            "missing_values": "median",
            "imputation_values": [30.0, 50000.0],
            "offsets": [35.0, 50000.0],
            "scales": [10.0, 20000.0],
            "n_samples_fit": 4,
        },
        "algorithm_config": {
            "n_clusters": 2,
            "init": "kmeans++",
            "max_iter": 300,
            "tolerance": 0.0001,
            "n_init": 3,
            "random_state": 42,
            "include_silhouette": True,
            "silhouette_sample_size": 4,
        },
        "iterations": 5,
        "converged": True,
        "processing_time_ms": 12.5,
        "labels": [0, 0, 1, 1],
    }

    job = make_legacy_job(
        user,
        dataset.id,
        status="finished",
        result={
            "owner_id": str(user.id),
            "dataset_id": str(dataset.id),
            "result": valid_result,
        },
        experiment_id="not-a-valid-uuid",
    )

    monkeypatch.setattr(
        experiments_router,
        "_read_persisted_job_status",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        experiments_router,
        "get_owned_clustering_job",
        lambda *args, **kwargs: job,
    )

    response = experiments_router.get_clustering_job_status(
        job_id,
        current_user=user,
        db=db,
        include_labels=False,
    )

    assert response.status == "completed"
    assert response.status_source == "redis"
    assert response.experiment_id is None
    assert response.result is not None
    assert response.result.labels is None
