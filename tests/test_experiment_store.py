
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.experiment_store import (
    load_completed_result,
    normalize_clustering_result,
    save_completed_result,
)
from backend.models import Dataset, Experiment, User


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    with session_factory() as session:
        yield session

    engine.dispose()


@pytest.fixture
def experiment(db_session):
    user = User(
        email="store-test@example.com",
        password_hash="test-hash",
    )
    db_session.add(user)
    db_session.flush()

    dataset = Dataset(
        owner_id=user.id,
        original_filename="sample.csv",
        storage_key=f"datasets/{uuid4()}.csv",
        sha256="a" * 64,
        file_size_bytes=128,
        row_count=4,
        column_count=2,
        column_names=["age", "income"],
    )
    db_session.add(dataset)
    db_session.flush()

    record = Experiment(
        owner_id=user.id,
        dataset_id=dataset.id,
        name="Store test",
        algorithm="custom_kmeans",
        n_clusters=2,
        model_version="kmeans-v1",
        preprocessing_config={},
        algorithm_config={},
    )
    db_session.add(record)
    db_session.flush()

    return record


@pytest.fixture
def valid_result():
    return {
        "algorithm": "custom_kmeans",
        "model_version": "kmeans-v1",
        "n_samples": 4,
        "n_clusters": 2,
        "features": ["age", "income"],
        "centroids": [
            [25.0, 30000.0],
            [45.0, 70000.0],
        ],
        "scaled_centroids": [
            [-1.0, -1.0],
            [1.0, 1.0],
        ],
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


def test_normalize_clustering_result_returns_json_compatible_data(
    valid_result,
):
    normalized = normalize_clustering_result(valid_result)

    assert normalized["algorithm"] == "custom_kmeans"
    assert normalized["n_samples"] == 4
    assert normalized["metrics"]["cluster_sizes"] == {
        "0": 2,
        "1": 2,
    }
    assert normalized["labels"] == [0, 0, 1, 1]


def test_normalize_rejects_metrics_dimension_mismatch(valid_result):
    valid_result["metrics"]["n_samples"] = 3

    with pytest.raises(
        ValueError,
        match="metrics dimensions do not match",
    ):
        normalize_clustering_result(valid_result)


def test_normalize_rejects_centroid_dimension_mismatch(valid_result):
    valid_result["centroids"][0] = [25.0]

    with pytest.raises(
        ValueError,
        match="centroids must match",
    ):
        normalize_clustering_result(valid_result)


def test_normalize_rejects_cluster_sizes_that_do_not_cover_all_clusters(
    valid_result,
):
    valid_result["metrics"]["cluster_sizes"] = {0: 4}

    with pytest.raises(
        ValueError,
        match="cluster sizes must cover",
    ):
        normalize_clustering_result(valid_result)


def test_normalize_rejects_labels_that_disagree_with_cluster_sizes(
    valid_result,
):
    valid_result["labels"] = [0, 0, 0, 1]

    with pytest.raises(
        ValueError,
        match="labels and reported cluster sizes disagree",
    ):
        normalize_clustering_result(valid_result)


def test_save_completed_result_persists_validated_result(
    db_session,
    experiment,
    valid_result,
):
    saved = save_completed_result(
        db_session,
        experiment.id,
        valid_result,
    )

    db_session.commit()

    assert saved.experiment_id == experiment.id
    assert saved.model_version == "kmeans-v1"
    assert saved.result_json["n_clusters"] == 2


def test_save_completed_result_allows_identical_retry(
    db_session,
    experiment,
    valid_result,
):
    first = save_completed_result(
        db_session,
        experiment.id,
        valid_result,
    )
    db_session.commit()

    second = save_completed_result(
        db_session,
        experiment.id,
        valid_result,
    )

    assert second.experiment_id == first.experiment_id
    assert second.result_json == first.result_json


def test_save_completed_result_rejects_different_retry(
    db_session,
    experiment,
    valid_result,
):
    save_completed_result(
        db_session,
        experiment.id,
        valid_result,
    )
    db_session.commit()

    different_result = {
        **valid_result,
        "processing_time_ms": 99.0,
    }

    with pytest.raises(
        ValueError,
        match="different saved result",
    ):
        save_completed_result(
            db_session,
            experiment.id,
            different_result,
        )


def test_load_completed_result_can_exclude_or_include_labels(
    db_session,
    experiment,
    valid_result,
):
    save_completed_result(
        db_session,
        experiment.id,
        valid_result,
    )
    db_session.commit()

    without_labels = load_completed_result(
        db_session,
        experiment.id,
    )
    with_labels = load_completed_result(
        db_session,
        experiment.id,
        include_labels=True,
    )

    assert without_labels is not None
    assert "labels" not in without_labels

    assert with_labels is not None
    assert with_labels["labels"] == [0, 0, 1, 1]


def test_load_completed_result_returns_none_when_missing(db_session):
    result = load_completed_result(
        db_session,
        uuid4(),
    )

    assert result is None
