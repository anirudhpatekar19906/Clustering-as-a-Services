"""Reconcile PostgreSQL queued jobs with their Redis/RQ records.

PostgreSQL is the durable source of truth for experiment ownership,
configuration, and job identity. RQ is the execution transport.

This module only recovers jobs that are still queued in PostgreSQL.
Running jobs require a separate worker-lease/heartbeat mechanism and
must never be blindly re-enqueued.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.models import ClusteringJob, Experiment, JobStatus
from backend.queue_config import (
    CLUSTERING_QUEUE_NAME,
    get_clustering_queue,
)

logger = logging.getLogger("caas.job_recovery")

TASK_FUNCTION = "backend.tasks.run_clustering_task"
RESULT_TTL_SECONDS = 86_400
FAILURE_TTL_SECONDS = 604_800
DEFAULT_BATCH_SIZE = 100

ACTIVE_RQ_STATES = {
    "created",
    "queued",
    "deferred",
    "scheduled",
    "started",
    "ready_to_enqueue",
    "rate_limited",
}


class RecoveryConflictError(RuntimeError):
    """Raised when an existing RQ job conflicts with its database record."""


@dataclass(frozen=True)
class RecoveryCursor:
    """Position immediately after a previously examined database record."""

    created_at: datetime
    job_id: UUID


@dataclass(frozen=True)
class RecoverySummary:
    """Counts and pagination information from one reconciliation pass."""

    examined: int = 0
    requeued: int = 0
    already_present: int = 0
    conflicts: int = 0
    next_cursor: RecoveryCursor | None = None
    has_more: bool = False


def _rq_status(job: Job) -> str:
    """Return the normalized RQ status string."""
    raw_status = job.get_status(refresh=True)
    value = getattr(raw_status, "value", raw_status)
    return str(value).lower()


def _expected_job_arguments(
    experiment: Experiment,
) -> tuple[str, str, dict[str, Any]]:
    """Reconstruct the original three-argument task payload."""
    options = experiment.algorithm_config

    if not isinstance(options, dict):
        raise RecoveryConflictError(
            f"Experiment {experiment.id} has invalid algorithm configuration"
        )

    return (
        str(experiment.dataset_id),
        str(experiment.owner_id),
        dict(options),
    )


def _validate_existing_job(
    job: Job,
    *,
    rq_job_id: str,
    experiment: Experiment,
    expected_args: tuple[str, str, dict[str, Any]],
) -> str:
    """Verify that an existing RQ job belongs to this exact experiment."""
    metadata = job.meta if isinstance(job.meta, dict) else {}

    expected_metadata = {
        "owner_id": str(experiment.owner_id),
        "dataset_id": str(experiment.dataset_id),
        "experiment_id": str(experiment.id),
        "type": "clustering",
    }

    if (
        str(job.id) != rq_job_id
        or job.origin != CLUSTERING_QUEUE_NAME
        or job.func_name != TASK_FUNCTION
        or metadata != expected_metadata
        or tuple(job.args or ()) != expected_args
    ):
        raise RecoveryConflictError(
            f"Existing RQ job {rq_job_id} does not match its database record"
        )

    state = _rq_status(job)

    if state not in ACTIVE_RQ_STATES:
        raise RecoveryConflictError(
            f"RQ job {rq_job_id} has terminal or unsupported state {state!r} "
            "while PostgreSQL still reports queued"
        )

    return state


def reconcile_queued_jobs(
    db: Session,
    *,
    queue: Queue | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    after: RecoveryCursor | None = None,
) -> RecoverySummary:
    """Re-enqueue queued database jobs whose RQ job records are missing.

    Pass the returned ``next_cursor`` as ``after`` to continue scanning
    without repeatedly examining earlier conflicts.

    When ``has_more`` is false, the caller has reached the end of the
    current result set and should reset the cursor to None on the next
    complete recovery cycle.

    The caller owns the SQLAlchemy transaction and must commit or roll back
    after this function returns.

    PostgreSQL row locks with SKIP LOCKED prevent concurrent reconciliation
    processes from handling the same queued record simultaneously.

    Redis enqueueing and PostgreSQL cannot share an atomic transaction.
    If enqueueing succeeds but the caller's database transaction later
    rolls back, the next pass will find and validate the existing RQ job
    rather than submitting another one.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    active_queue = queue if queue is not None else get_clustering_queue()

    statement = (
        select(ClusteringJob, Experiment)
        .join(
            Experiment,
            ClusteringJob.experiment_id == Experiment.id,
        )
        .where(
            ClusteringJob.status == JobStatus.QUEUED,
            ClusteringJob.rq_job_id.is_not(None),
        )
    )

    if after is not None:
        statement = statement.where(
            or_(
                ClusteringJob.created_at > after.created_at,
                and_(
                    ClusteringJob.created_at == after.created_at,
                    ClusteringJob.id > after.job_id,
                ),
            )
        )

    statement = (
        statement
        .order_by(ClusteringJob.created_at, ClusteringJob.id)
        .limit(batch_size)
        .with_for_update(
            skip_locked=True,
            of=ClusteringJob,
        )
    )

    rows = db.execute(statement).all()

    examined = 0
    requeued = 0
    already_present = 0
    conflicts = 0
    next_cursor = after

    for clustering_job, experiment in rows:
        examined += 1
        next_cursor = RecoveryCursor(
            created_at=clustering_job.created_at,
            job_id=clustering_job.id,
        )
        rq_job_id = str(clustering_job.rq_job_id)

        try:
            expected_args = _expected_job_arguments(experiment)

            try:
                existing_job = Job.fetch(
                    rq_job_id,
                    connection=active_queue.connection,
                )
            except NoSuchJobError:
                existing_job = None

            if existing_job is not None:
                _validate_existing_job(
                    existing_job,
                    rq_job_id=rq_job_id,
                    experiment=experiment,
                    expected_args=expected_args,
                )
                already_present += 1
                continue

            dataset_id, owner_id, options = expected_args

            active_queue.enqueue_call(
                func=TASK_FUNCTION,
                args=(dataset_id, owner_id, options),
                job_id=rq_job_id,
                result_ttl=RESULT_TTL_SECONDS,
                failure_ttl=FAILURE_TTL_SECONDS,
                meta={
                    "owner_id": owner_id,
                    "dataset_id": dataset_id,
                    "experiment_id": str(experiment.id),
                    "type": "clustering",
                },
                description=f"Cluster dataset {dataset_id}",
            )

            requeued += 1

            logger.info(
                "Re-enqueued missing clustering job %s for experiment %s",
                rq_job_id,
                experiment.id,
            )

        except RecoveryConflictError:
            conflicts += 1
            logger.exception(
                "Recovery conflict for clustering job %s",
                rq_job_id,
            )

    return RecoverySummary(
        examined=examined,
        requeued=requeued,
        already_present=already_present,
        conflicts=conflicts,
        next_cursor=next_cursor,
        has_more=(len(rows) == batch_size),
    )
