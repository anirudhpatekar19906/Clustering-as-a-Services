
import hashlib
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest

from backend import tasks
from backend.schemas.experiments import ExperimentCreateRequest


def make_request(dataset_id, **overrides):
    payload = {
        "dataset_id": dataset_id,
        "n_clusters": 2,
        "features": ["age", "income"],
        "scaling": "standardize",
        "missing_values": "median",
        "init": "kmeans++",
        "max_iter": 100,
        "tolerance": 0.0001,
        "n_init": 2,
        "random_state": 42,
        "include_silhouette": True,
        "silhouette_sample_size": 4,
    }
    payload.update(overrides)
    return ExperimentCreateRequest.model_validate(payload)


@pytest.fixture
def csv_file(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_text(
        "age,income\n"
        "20,20000\n"
        "22,22000\n"
        "40,60000\n"
        "42,62000\n",
        encoding="utf-8",
    )
    content = path.read_bytes()
    return path, len(content), hashlib.sha256(content).hexdigest()


def test_owned_storage_path_resolves_file_inside_upload_directory(
    tmp_path,
):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    stored_file = upload_dir / "sample.csv"
    stored_file.write_text("a,b\n1,2\n", encoding="utf-8")

    result = tasks._owned_storage_path(upload_dir, "sample.csv")

    assert result == stored_file.resolve()


def test_owned_storage_path_rejects_path_traversal(tmp_path):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    outside_file = tmp_path / "outside.csv"
    outside_file.write_text("a,b\n1,2\n", encoding="utf-8")

    with pytest.raises(
        ValueError,
        match="Invalid dataset storage location",
    ):
        tasks._owned_storage_path(upload_dir, "../outside.csv")


def test_owned_storage_path_rejects_missing_file(tmp_path):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    with pytest.raises(
        FileNotFoundError,
        match="Dataset file is unavailable",
    ):
        tasks._owned_storage_path(upload_dir, "missing.csv")


def test_file_digest_returns_size_and_sha256(csv_file):
    path, expected_size, expected_hash = csv_file

    size, digest = tasks._file_digest(path)

    assert size == expected_size
    assert digest == expected_hash


def test_process_dataset_file_rejects_changed_file(csv_file):
    path, expected_size, expected_hash = csv_file
    dataset_id = uuid4()
    request = make_request(dataset_id)

    path.write_text(
        "age,income\n"
        "20,20000\n"
        "22,22000\n"
        "40,60000\n"
        "42,62000\n"
        "44,64000\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Stored CSV differs from its registered upload",
    ):
        tasks.process_dataset_file(
            path,
            request,
            expected_columns=["age", "income"],
            expected_rows=4,
            expected_size=expected_size,
            expected_sha256=expected_hash,
        )


def test_process_dataset_file_rejects_invalid_cluster_count(csv_file):
    path, size, digest = csv_file
    request = make_request(
        uuid4(),
        n_clusters=5,
        silhouette_sample_size=5,
    )

    with pytest.raises(
        ValueError,
        match="Invalid cluster count for this dataset",
    ):
        tasks.process_dataset_file(
            path,
            request,
            expected_columns=["age", "income"],
            expected_rows=4,
            expected_size=size,
            expected_sha256=digest,
        )


def test_process_dataset_file_rejects_column_metadata_mismatch(csv_file):
    path, size, digest = csv_file
    request = make_request(uuid4())

    with pytest.raises(
        ValueError,
        match="Stored CSV columns differ from its metadata",
    ):
        tasks.process_dataset_file(
            path,
            request,
            expected_columns=["income", "age"],
            expected_rows=4,
            expected_size=size,
            expected_sha256=digest,
        )


def test_process_dataset_file_rejects_row_count_mismatch(csv_file):
    path, size, digest = csv_file
    request = make_request(uuid4())

    with pytest.raises(
        ValueError,
        match="Stored CSV row count differs from its metadata",
    ):
        tasks.process_dataset_file(
            path,
            request,
            expected_columns=["age", "income"],
            expected_rows=5,
            expected_size=size,
            expected_sha256=digest,
        )


def test_process_dataset_file_returns_validated_clustering_result(
    csv_file,
    monkeypatch,
):
    path, size, digest = csv_file
    dataset_id = uuid4()
    request = make_request(dataset_id)

    expected_result = {
        "algorithm": "custom_kmeans",
        "model_version": "kmeans-v1",
        "n_samples": 4,
        "n_clusters": 2,
        "features": ["age", "income"],
        "centroids": [[21.0, 21000.0], [41.0, 61000.0]],
        "scaled_centroids": [[-1.0, -1.0], [1.0, 1.0]],
        "metrics": {
            "sse": 0.1,
            "cluster_sizes": {0: 2, 1: 2},
            "silhouette_score": 0.8,
            "n_samples": 4,
            "n_clusters": 2,
            "silhouette_sample_size": 4,
            "silhouette_is_approximate": False,
        },
        "preprocessing_config": {
            "features": ["age", "income"],
            "method": "standardize",
            "missing_values": "median",
            "imputation_values": [21.0, 21000.0],
            "offsets": [31.0, 41000.0],
            "scales": [10.0, 20000.0],
            "n_samples_fit": 4,
        },
        "algorithm_config": {
            "n_clusters": 2,
            "init": "kmeans++",
            "max_iter": 100,
            "tolerance": 0.0001,
            "n_init": 2,
            "random_state": 42,
            "include_silhouette": True,
            "silhouette_sample_size": 4,
        },
        "iterations": 5,
        "converged": True,
        "processing_time_ms": 12.0,
        "labels": [0, 0, 1, 1],
    }

    class FakeClusteringResult:
        def to_dict(self, *, include_labels=False):
            assert include_labels is True
            return expected_result

    def fake_run_clustering(frame, config):
        assert isinstance(frame, pd.DataFrame)
        assert config.n_clusters == 2
        assert list(frame.columns) == ["age", "income"]
        return FakeClusteringResult()

    monkeypatch.setattr(
        tasks,
        "run_clustering",
        fake_run_clustering,
    )

    result = tasks.process_dataset_file(
        path,
        request,
        expected_columns=["age", "income"],
        expected_rows=4,
        expected_size=size,
        expected_sha256=digest,
    )

    assert result["algorithm"] == "custom_kmeans"
    assert result["labels"] == [0, 0, 1, 1]


def test_current_job_link_accepts_legacy_job_without_experiment_link(
    monkeypatch,
):
    monkeypatch.setattr(
        tasks,
        "get_current_job",
        lambda: SimpleNamespace(
            id="legacy-rq-job",
            meta={},
        ),
    )

    experiment_id, rq_job_id = tasks._current_job_link(
        uuid4(),
        uuid4(),
    )

    assert experiment_id is None
    assert rq_job_id is None


def test_current_job_link_rejects_mismatched_metadata(monkeypatch):
    dataset_id = uuid4()
    owner_id = uuid4()

    fake_job = SimpleNamespace(
        id=str(uuid4()),
        meta={
            "type": "clustering",
            "experiment_id": str(uuid4()),
            "dataset_id": str(uuid4()),
            "owner_id": str(owner_id),
        },
        origin=tasks.CLUSTERING_QUEUE_NAME,
        func_name=tasks.TASK_FUNCTION,
    )

    monkeypatch.setattr(
        tasks,
        "get_current_job",
        lambda: fake_job,
    )

    with pytest.raises(
        ValueError,
        match="RQ job metadata does not match",
    ):
        tasks._current_job_link(dataset_id, owner_id)


def test_current_job_link_returns_validated_identifiers(monkeypatch):
    dataset_id = uuid4()
    owner_id = uuid4()
    experiment_id = uuid4()
    rq_job_id = uuid4()

    fake_job = SimpleNamespace(
        id=str(rq_job_id),
        meta={
            "type": "clustering",
            "experiment_id": str(experiment_id),
            "dataset_id": str(dataset_id),
            "owner_id": str(owner_id),
        },
        origin=tasks.CLUSTERING_QUEUE_NAME,
        func_name=tasks.TASK_FUNCTION,
    )

    monkeypatch.setattr(
        tasks,
        "get_current_job",
        lambda: fake_job,
    )

    actual_experiment_id, actual_rq_job_id = (
        tasks._current_job_link(dataset_id, owner_id)
    )

    assert actual_experiment_id == experiment_id
    assert actual_rq_job_id == rq_job_id


def test_job_result_preserves_expected_response_shape():
    dataset_id = uuid4()
    owner_id = uuid4()
    result = {"n_clusters": 2}

    payload = tasks._job_result(
        dataset_id,
        owner_id,
        result,
    )

    assert payload == {
        "dataset_id": str(dataset_id),
        "owner_id": str(owner_id),
        "result": result,
    }
