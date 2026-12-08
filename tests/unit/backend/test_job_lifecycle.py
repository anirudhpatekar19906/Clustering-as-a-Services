
"""Tests for transactional clustering-job lifecycle helpers."""

from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.job_lifecycle import (
    get_owned_clustering_job,
    stage_clustering_job,
    transition_clustering_job,
)
from backend.models import (
    ClusteringJob,
    Dataset,
    Experiment,
    JobStatus,
    User,
)


@pytest.fixture
def db():
    """Create an isolated in-memory SQLite database for each test."""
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


def create_experiment(db):
    """Create a valid user, dataset, and experiment."""
    user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-password-hash",
    )
    db.add(user)
    db.flush()

    dataset = Dataset(
        owner_id=user.id,
        original_filename="sample.csv",
        storage_key=f"{uuid4().hex}.csv",
        sha256="a" * 64,
        file_size_bytes=100,
        row_count=10,
        column_count=2,
        column_names=["age", "income"],
    )
    db.add(dataset)
    db.flush()

    experiment = Experiment(
        owner_id=user.id,
        dataset_id=dataset.id,
        name="Lifecycle test",
        algorithm="custom_kmeans",
        n_clusters=2,
        model_version="kmeans-v1",
        preprocessing_config={},
        algorithm_config={"n_clusters": 2},
    )
    db.add(experiment)
    db.commit()

    return user, experiment


def test_stage_clustering_job_creates_queued_job(db):
    """A newly staged job must start in the queued state."""
    user, experiment = create_experiment(db)
    rq_job_id = uuid4()

    job = stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    assert isinstance(job, ClusteringJob)
    assert job.experiment_id == experiment.id
    assert job.rq_job_id == str(rq_job_id)
    assert job.status == JobStatus.QUEUED


def test_stage_clustering_job_rejects_unowned_experiment(db):
    """A user must not create a job for another user's experiment."""
    _, experiment = create_experiment(db)

    with pytest.raises(
        ValueError,
        match="Experiment not found or not owned by user",
    ):
        stage_clustering_job(
            db,
            experiment_id=experiment.id,
            owner_id=uuid4(),
            rq_job_id=uuid4(),
        )


def test_stage_clustering_job_is_idempotent_for_same_rq_id(db):
    """Retrying the same staging request must not create another row."""
    user, experiment = create_experiment(db)
    rq_job_id = uuid4()

    first = stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    second = stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    assert first.id == second.id

    jobs = (
        db.query(ClusteringJob)
        .filter_by(experiment_id=experiment.id)
        .all()
    )
    assert len(jobs) == 1


def test_stage_clustering_job_rejects_rq_id_used_by_another_experiment(db):
    """An existing RQ ID cannot be reassigned to another experiment."""
    first_user, first_experiment = create_experiment(db)
    second_user, second_experiment = create_experiment(db)
    rq_job_id = uuid4()

    stage_clustering_job(
        db,
        experiment_id=first_experiment.id,
        owner_id=first_user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    with pytest.raises(
        ValueError,
        match="RQ job ID already belongs to another experiment",
    ):
        stage_clustering_job(
            db,
            experiment_id=second_experiment.id,
            owner_id=second_user.id,
            rq_job_id=rq_job_id,
        )


def test_job_can_transition_from_queued_to_running_to_completed(db):
    """A valid job must reach the completed state through running."""
    user, experiment = create_experiment(db)
    rq_job_id = uuid4()

    stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    running = transition_clustering_job(
        db,
        experiment_id=experiment.id,
        rq_job_id=rq_job_id,
        new_status="running",
    )
    db.commit()

    assert running.status == JobStatus.RUNNING
    assert running.started_at is not None

    completed = transition_clustering_job(
        db,
        experiment_id=experiment.id,
        rq_job_id=rq_job_id,
        new_status="completed",
    )
    db.commit()

    # The database enum uses "succeeded" for the public "completed" state.
    assert completed.status == JobStatus.SUCCEEDED
    assert completed.completed_at is not None


def test_terminal_job_cannot_transition_back_to_running(db):
    """Completed jobs must not return to a nonterminal state."""
    user, experiment = create_experiment(db)
    rq_job_id = uuid4()

    stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    transition_clustering_job(
        db,
        experiment_id=experiment.id,
        rq_job_id=rq_job_id,
        new_status="running",
    )
    db.commit()

    transition_clustering_job(
        db,
        experiment_id=experiment.id,
        rq_job_id=rq_job_id,
        new_status="completed",
    )
    db.commit()

    with pytest.raises(
        ValueError,
        match="Invalid job transition: completed -> running",
    ):
        transition_clustering_job(
            db,
            experiment_id=experiment.id,
            rq_job_id=rq_job_id,
            new_status="running",
        )


def test_get_owned_clustering_job_enforces_experiment_ownership(db):
    """A user can retrieve a job only through their own experiment."""
    user, experiment = create_experiment(db)
    rq_job_id = uuid4()

    stage_clustering_job(
        db,
        experiment_id=experiment.id,
        owner_id=user.id,
        rq_job_id=rq_job_id,
    )
    db.commit()

    owned_job = get_owned_clustering_job(
        db,
        rq_job_id=rq_job_id,
        owner_id=user.id,
    )
    other_users_job = get_owned_clustering_job(
        db,
        rq_job_id=rq_job_id,
        owner_id=uuid4(),
    )

    assert owned_job is not None
    assert owned_job.experiment_id == experiment.id
    assert other_users_job is None
