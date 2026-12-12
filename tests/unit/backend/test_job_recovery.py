
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from redis.exceptions import RedisError
from rq.exceptions import NoSuchJobError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import job_recovery
from backend.database import Base
from backend.models import (
    ClusteringJob,
    Dataset,
    Experiment,
    JobStatus,
    User,
)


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


def create_queued_job(db, *, options=None, rq_job_id=None):
    owner = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
    )
    db.add(owner)
    db.flush()

    dataset = Dataset(
        owner_id=owner.id,
        original_filename="sample.csv",
        storage_key=f"datasets/{uuid4().hex}.csv",
        sha256="a" * 64,
        file_size_bytes=100,
        row_count=5,
        column_count=2,
        column_names=["feature_a", "feature_b"],
    )
    db.add(dataset)
    db.flush()

    config = options or {
        "n_clusters": 2,
        "random_state": 42,
    }

    experiment = Experiment(
        owner_id=owner.id,
        dataset_id=dataset.id,
        name="Recovery test",
        algorithm="custom_kmeans",
        n_clusters=2,
        algorithm_config=config,
    )
    db.add(experiment)
    db.flush()

    rq_id = str(rq_job_id or uuid4())

    clustering_job = ClusteringJob(
        experiment_id=experiment.id,
        rq_job_id=rq_id,
        status=JobStatus.QUEUED,
    )
    db.add(clustering_job)
    db.commit()
    db.refresh(clustering_job)

    return owner, dataset, experiment, clustering_job


def make_queue():
    captured = []

    queue = SimpleNamespace(
        connection=object(),
        enqueue_call=lambda **kwargs: (
            captured.append(kwargs)
            or SimpleNamespace(id=kwargs["job_id"])
        ),
    )

    return queue, captured


def test_requeues_missing_rq_job_with_original_arguments(
    db,
    monkeypatch,
):
    owner, dataset, experiment, clustering_job = create_queued_job(db)
    queue, captured = make_queue()

    def missing_job(job_id, connection):
        assert job_id == clustering_job.rq_job_id
        assert connection is queue.connection
        raise NoSuchJobError(job_id)

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        missing_job,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
    )

    assert summary.examined == 1
    assert summary.requeued == 1
    assert summary.already_present == 0
    assert summary.conflicts == 0

    assert len(captured) == 1

    submitted = captured[0]

    assert submitted["func"] == job_recovery.TASK_FUNCTION
    assert submitted["args"] == (
        str(dataset.id),
        str(owner.id),
        experiment.algorithm_config,
    )
    assert submitted["job_id"] == clustering_job.rq_job_id
    assert submitted["meta"] == {
        "owner_id": str(owner.id),
        "dataset_id": str(dataset.id),
        "experiment_id": str(experiment.id),
        "type": "clustering",
    }


@pytest.mark.parametrize(
    "state",
    ["queued", "started", "deferred", "scheduled"],
)
def test_does_not_duplicate_existing_active_rq_job(
    db,
    monkeypatch,
    state,
):
    _, _, experiment, clustering_job = create_queued_job(db)
    queue, captured = make_queue()

    existing = SimpleNamespace(
        id=clustering_job.rq_job_id,
        origin=job_recovery.CLUSTERING_QUEUE_NAME,
        func_name=job_recovery.TASK_FUNCTION,
        meta={
            "owner_id": str(experiment.owner_id),
            "dataset_id": str(experiment.dataset_id),
            "experiment_id": str(experiment.id),
            "type": "clustering",
        },
        args=(
            str(experiment.dataset_id),
            str(experiment.owner_id),
            experiment.algorithm_config,
        ),
        get_status=lambda refresh: state,
    )

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        lambda *args, **kwargs: existing,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
    )

    assert summary.examined == 1
    assert summary.requeued == 0
    assert summary.already_present == 1
    assert captured == []


def test_rejects_existing_rq_job_with_mismatched_metadata(
    db,
    monkeypatch,
):
    _, _, experiment, clustering_job = create_queued_job(db)
    queue, captured = make_queue()

    existing = SimpleNamespace(
        id=clustering_job.rq_job_id,
        origin=job_recovery.CLUSTERING_QUEUE_NAME,
        func_name=job_recovery.TASK_FUNCTION,
        meta={
            "owner_id": str(uuid4()),
            "dataset_id": str(experiment.dataset_id),
            "experiment_id": str(experiment.id),
            "type": "clustering",
        },
        args=(
            str(experiment.dataset_id),
            str(experiment.owner_id),
            experiment.algorithm_config,
        ),
        get_status=lambda refresh: "queued",
    )

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        lambda *args, **kwargs: existing,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
    )

    assert summary.examined == 1
    assert summary.requeued == 0
    assert summary.conflicts == 1
    assert captured == []


def test_rejects_existing_terminal_rq_job(
    db,
    monkeypatch,
):
    _, _, experiment, clustering_job = create_queued_job(db)
    queue, captured = make_queue()

    existing = SimpleNamespace(
        id=clustering_job.rq_job_id,
        origin=job_recovery.CLUSTERING_QUEUE_NAME,
        func_name=job_recovery.TASK_FUNCTION,
        meta={
            "owner_id": str(experiment.owner_id),
            "dataset_id": str(experiment.dataset_id),
            "experiment_id": str(experiment.id),
            "type": "clustering",
        },
        args=(
            str(experiment.dataset_id),
            str(experiment.owner_id),
            experiment.algorithm_config,
        ),
        get_status=lambda refresh: "failed",
    )

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        lambda *args, **kwargs: existing,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
    )

    assert summary.conflicts == 1
    assert captured == []


def test_propagates_redis_errors(db, monkeypatch):
    create_queued_job(db)

    queue = SimpleNamespace(
        connection=object(),
        enqueue_call=lambda **kwargs: (
            _raise_redis_error()
        ),
    )

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        lambda *args, **kwargs: (
            _raise_missing_job()
        ),
    )

    with pytest.raises(RedisError):
        job_recovery.reconcile_queued_jobs(
            db,
            queue=queue,
        )


def test_rejects_invalid_batch_size(db):
    queue, _ = make_queue()

    with pytest.raises(ValueError, match="batch_size"):
        job_recovery.reconcile_queued_jobs(
            db,
            queue=queue,
            batch_size=0,
        )


def _raise_missing_job():
    raise NoSuchJobError("missing")


def _raise_redis_error():
    raise RedisError("Redis unavailable")


def test_cursor_advances_past_conflicts_to_later_jobs(db, monkeypatch):
    _, _, _, first_job = create_queued_job(db)
    _, _, _, second_job = create_queued_job(db)

    # Guarantee deterministic ordering for this pagination test.
    first_job.created_at = first_job.created_at - timedelta(seconds=10)
    db.commit()
    db.refresh(first_job)
    db.refresh(second_job)

    queue, captured = make_queue()

    def conflicting_job(job_id, connection):
        existing = SimpleNamespace(
            id=job_id,
            origin=job_recovery.CLUSTERING_QUEUE_NAME,
            func_name="wrong.task",
            meta={},
            args=(),
            get_status=lambda refresh: "queued",
        )
        return existing

    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        conflicting_job,
    )

    first_summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
        batch_size=1,
    )

    assert first_summary.examined == 1
    assert first_summary.conflicts == 1
    assert first_summary.requeued == 0
    assert first_summary.has_more is True
    assert first_summary.next_cursor is not None
    assert first_summary.next_cursor.job_id == first_job.id

    # Continue after the conflict instead of selecting it repeatedly.
    monkeypatch.setattr(
        job_recovery.Job,
        "fetch",
        lambda *args, **kwargs: _raise_missing_job(),
    )

    second_summary = job_recovery.reconcile_queued_jobs(
        db,
        queue=queue,
        batch_size=1,
        after=first_summary.next_cursor,
    )

    assert second_summary.examined == 1
    assert second_summary.requeued == 1
    assert second_summary.conflicts == 0
    assert second_summary.next_cursor is not None
    assert second_summary.next_cursor.job_id == second_job.id
    assert captured[0]["job_id"] == second_job.rq_job_id
