
"""Real PostgreSQL and Redis/RQ integration tests for job recovery.

Run explicitly:
    python -m pytest tests/integration/test_job_recovery_integration.py -v

Safety requirements:
    CAAS_DATABASE_URL must target the dedicated caas_test database.
    CAAS_REDIS_URL must target Redis database 15.

These tests never flush Redis or recreate database tables.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest
from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job
from rq.job import JobStatus as RQJobStatus
from sqlalchemy import delete
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from backend import job_recovery
from backend.database import create_database_engine, create_session_factory
from backend.models import (
    ClusteringJob,
    Dataset,
    Experiment,
    JobStatus,
    User,
)
from backend.queue_config import (
    create_clustering_queue,
    create_redis_connection,
)
from configuration.settings import get_settings


@pytest.fixture(scope="module")
def integration_engine() -> Generator[Engine, None, None]:
    """Connect only to the dedicated PostgreSQL integration database."""
    settings = get_settings()
    database_url = make_url(settings.database_url)

    if database_url.database != "caas_test":
        pytest.fail(
            "Integration tests require PostgreSQL database 'caas_test'; "
            f"configured database is {database_url.database!r}."
        )

    engine = create_database_engine(settings.database_url)

    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")

        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def integration_redis() -> Generator[Redis, None, None]:
    """Connect only to the dedicated integration Redis database."""
    redis_connection = create_redis_connection()

    try:
        redis_database = (
            redis_connection.connection_pool.connection_kwargs.get("db")
        )

        if redis_database != 15:
            pytest.fail(
                "Integration tests require Redis database 15; "
                f"configured database is {redis_database!r}."
            )

        redis_connection.ping()
        yield redis_connection
    finally:
        redis_connection.close()


@pytest.fixture
def integration_queue(integration_redis: Redis) -> Queue:
    """Build the application's configured RQ queue on isolated Redis."""
    return create_clustering_queue(integration_redis)


@pytest.fixture
def db_session(
    integration_engine: Engine,
) -> Generator[Session, None, None]:
    """Provide an independent SQLAlchemy session for each test."""
    session_factory = create_session_factory(integration_engine)

    with session_factory() as session:
        yield session


@pytest.fixture
def recovery_records(
    db_session: Session,
    integration_redis: Redis,
) -> Generator[dict[str, Any], None, None]:
    """Create uniquely identified PostgreSQL records and clean them up."""
    unique = uuid4().hex

    owner = User(
        email=f"recovery-{unique}@example.test",
        password_hash="integration-test-hash",
    )
    db_session.add(owner)
    db_session.flush()

    dataset = Dataset(
        owner_id=owner.id,
        original_filename="recovery-integration.csv",
        storage_key=f"integration/{unique}.csv",
        sha256="a" * 64,
        file_size_bytes=128,
        row_count=5,
        column_count=2,
        column_names=["feature_a", "feature_b"],
    )
    db_session.add(dataset)
    db_session.flush()

    algorithm_config = {
        "n_clusters": 2,
        "random_state": 42,
    }

    experiment = Experiment(
        owner_id=owner.id,
        dataset_id=dataset.id,
        name="Job recovery integration test",
        algorithm="custom_kmeans",
        n_clusters=2,
        algorithm_config=algorithm_config,
        preprocessing_config={},
    )
    db_session.add(experiment)
    db_session.flush()

    rq_job_id = f"caas-integration-{unique}"

    clustering_job = ClusteringJob(
        experiment_id=experiment.id,
        rq_job_id=rq_job_id,
        status=JobStatus.QUEUED,
    )
    db_session.add(clustering_job)

    db_session.commit()
    db_session.refresh(clustering_job)

    clustering_jobs = [clustering_job]
    rq_job_ids = [rq_job_id]

    records = {
        "owner": owner,
        "dataset": dataset,
        "experiment": experiment,
        "clustering_job": clustering_job,
        "clustering_jobs": clustering_jobs,
        "rq_job_id": rq_job_id,
        "rq_job_ids": rq_job_ids,
        "expected_args": (
            str(dataset.id),
            str(owner.id),
            algorithm_config,
        ),
        "expected_meta": {
            "owner_id": str(owner.id),
            "dataset_id": str(dataset.id),
            "experiment_id": str(experiment.id),
            "type": "clustering",
        },
    }

    try:
        yield records
    finally:
        # Release PostgreSQL transactions and row locks first.
        db_session.rollback()

        try:
            # Remove only this fixture's uniquely identified RQ jobs.
            for job_id in rq_job_ids:
                try:
                    rq_job = Job.fetch(
                        job_id,
                        connection=integration_redis,
                    )
                except NoSuchJobError:
                    continue

                rq_job.delete()
        finally:
            # Always attempt database cleanup, even if Redis cleanup fails.
            job_ids = [job.id for job in clustering_jobs]

            db_session.execute(
                delete(ClusteringJob).where(
                    ClusteringJob.id.in_(job_ids)
                )
            )
            db_session.execute(
                delete(Experiment).where(
                    Experiment.id == experiment.id
                )
            )
            db_session.execute(
                delete(Dataset).where(
                    Dataset.id == dataset.id
                )
            )
            db_session.execute(
                delete(User).where(
                    User.id == owner.id
                )
            )
            db_session.commit()


def test_requeues_missing_rq_job_with_original_arguments(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """A missing Redis job is reconstructed from PostgreSQL."""
    rq_job_id = recovery_records["rq_job_id"]

    with pytest.raises(NoSuchJobError):
        Job.fetch(
            rq_job_id,
            connection=integration_queue.connection,
        )

    summary = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )
    db_session.commit()

    assert summary.examined == 1
    assert summary.requeued == 1
    assert summary.already_present == 0
    assert summary.conflicts == 0

    recovered = Job.fetch(
        rq_job_id,
        connection=integration_queue.connection,
    )

    assert recovered.id == rq_job_id
    assert recovered.origin == integration_queue.name
    assert recovered.func_name == job_recovery.TASK_FUNCTION
    assert recovered.args == recovery_records["expected_args"]
    assert recovered.meta == recovery_records["expected_meta"]
    assert recovered.get_status(refresh=True).value == "queued"


def test_does_not_duplicate_existing_active_rq_job(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """An existing matching active Redis job is preserved."""
    rq_job_id = recovery_records["rq_job_id"]

    original = integration_queue.enqueue_call(
        func=job_recovery.TASK_FUNCTION,
        args=recovery_records["expected_args"],
        job_id=rq_job_id,
        meta=recovery_records["expected_meta"],
        result_ttl=job_recovery.RESULT_TTL_SECONDS,
        failure_ttl=job_recovery.FAILURE_TTL_SECONDS,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )
    db_session.commit()

    assert summary.examined == 1
    assert summary.requeued == 0
    assert summary.already_present == 1
    assert summary.conflicts == 0

    fetched = Job.fetch(
        rq_job_id,
        connection=integration_queue.connection,
    )

    assert fetched.id == original.id
    assert fetched.args == recovery_records["expected_args"]
    assert fetched.meta == recovery_records["expected_meta"]


def test_rejects_existing_rq_job_with_mismatched_metadata(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """An existing job belonging to different metadata is not trusted."""
    rq_job_id = recovery_records["rq_job_id"]

    incorrect_metadata = dict(recovery_records["expected_meta"])
    incorrect_metadata["owner_id"] = str(uuid4())

    original = integration_queue.enqueue_call(
        func=job_recovery.TASK_FUNCTION,
        args=recovery_records["expected_args"],
        job_id=rq_job_id,
        meta=incorrect_metadata,
    )

    summary = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )
    db_session.commit()

    assert summary.examined == 1
    assert summary.requeued == 0
    assert summary.already_present == 0
    assert summary.conflicts == 1

    fetched = Job.fetch(
        rq_job_id,
        connection=integration_queue.connection,
    )

    assert fetched.id == original.id
    assert fetched.meta == incorrect_metadata


def test_rejects_existing_finished_rq_job(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """A finished RQ job is a conflict while PostgreSQL says queued."""
    rq_job_id = recovery_records["rq_job_id"]

    original = integration_queue.enqueue_call(
        func=job_recovery.TASK_FUNCTION,
        args=recovery_records["expected_args"],
        job_id=rq_job_id,
        meta=recovery_records["expected_meta"],
    )
    original.set_status(RQJobStatus.FINISHED)
    original.save()

    summary = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )
    db_session.commit()

    assert summary.examined == 1
    assert summary.requeued == 0
    assert summary.already_present == 0
    assert summary.conflicts == 1

    fetched = Job.fetch(
        rq_job_id,
        connection=integration_queue.connection,
    )
    assert fetched.get_status(refresh=True) == RQJobStatus.FINISHED


def test_redis_failure_propagates_without_changing_database_status(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Redis read failure propagates instead of being treated as missing."""
    def raise_redis_error(*args: Any, **kwargs: Any) -> None:
        raise RedisError("Simulated Redis connection failure")

    monkeypatch.setattr(Job, "fetch", raise_redis_error)

    with pytest.raises(RedisError, match="Simulated Redis connection failure"):
        job_recovery.reconcile_queued_jobs(
            db_session,
            queue=integration_queue,
        )
    monkeypatch.undo()
    db_session.rollback()

    persisted_status = db_session.get(
        ClusteringJob,
        recovery_records["clustering_job"].id,
    ).status

    assert persisted_status == JobStatus.QUEUED


def test_recovery_paginates_across_multiple_batches(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """Recovery continues from its cursor without repeating earlier rows."""
    experiment = recovery_records["experiment"]
    additional_jobs: list[ClusteringJob] = []
    additional_ids: list[str] = []

    for _ in range(2):
        rq_job_id = f"caas-integration-{uuid4().hex}"
        clustering_job = ClusteringJob(
            experiment_id=experiment.id,
            rq_job_id=rq_job_id,
            status=JobStatus.QUEUED,
        )
        db_session.add(clustering_job)
        additional_jobs.append(clustering_job)
        additional_ids.append(rq_job_id)

    db_session.flush()

    recovery_records["clustering_jobs"].extend(additional_jobs)
    recovery_records["rq_job_ids"].extend(additional_ids)
    db_session.commit()

    first_page = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
        batch_size=2,
    )
    db_session.commit()

    assert first_page.examined == 2
    assert first_page.requeued == 2
    assert first_page.already_present == 0
    assert first_page.conflicts == 0
    assert first_page.next_cursor is not None
    assert first_page.has_more is True

    second_page = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
        batch_size=2,
        after=first_page.next_cursor,
    )
    db_session.commit()

    assert second_page.examined == 1
    assert second_page.requeued == 1
    assert second_page.already_present == 0
    assert second_page.conflicts == 0
    assert second_page.has_more is False

    for rq_job_id in recovery_records["rq_job_ids"]:
        recovered = Job.fetch(
            rq_job_id,
            connection=integration_queue.connection,
        )
        assert recovered.get_status(refresh=True).value == "queued"


def test_enqueue_survives_database_rollback_without_duplicate(
    db_session: Session,
    integration_queue: Queue,
    recovery_records: dict[str, Any],
) -> None:
    """A retry recognizes the Redis job after the first DB transaction rolls back."""
    rq_job_id = recovery_records["rq_job_id"]

    first_pass = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )

    assert first_pass.examined == 1
    assert first_pass.requeued == 1

    # Simulate a failure after Redis enqueue but before DB commit.
    db_session.rollback()

    second_pass = job_recovery.reconcile_queued_jobs(
        db_session,
        queue=integration_queue,
    )
    db_session.commit()

    assert second_pass.examined == 1
    assert second_pass.requeued == 0
    assert second_pass.already_present == 1
    assert second_pass.conflicts == 0

    recovered = Job.fetch(
        rq_job_id,
        connection=integration_queue.connection,
    )

    assert recovered.id == rq_job_id
    assert recovered.args == recovery_records["expected_args"]
    assert recovered.meta == recovery_records["expected_meta"]
