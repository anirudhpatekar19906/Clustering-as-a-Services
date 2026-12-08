
import numpy as np
import pandas as pd
import pytest

from clustering_service.service import (
    ClusteringConfig,
    ClusteringResult,
    run_clustering,
)


@pytest.fixture
def sample_dataset():
    """Small, deterministic dataset with two clearly separated groups."""
    return pd.DataFrame(
        {
            "age": [20.0, 21.0, 22.0, 60.0, 61.0, 62.0],
            "income": [25.0, 26.0, 24.0, 90.0, 91.0, 89.0],
            "unused": [1, 2, 3, 4, 5, 6],
        }
    )


@pytest.fixture
def sample_config():
    return ClusteringConfig(
        n_clusters=2,
        features=["age", "income"],
        scaling="none",
        missing_values="error",
        init="kmeans++",
        max_iter=100,
        tolerance=1e-4,
        n_init=3,
        random_state=42,
        include_silhouette=True,
        silhouette_sample_size=6,
    )


def test_run_clustering_returns_structured_result(
    sample_dataset, sample_config
):
    result = run_clustering(sample_dataset, sample_config)

    assert isinstance(result, ClusteringResult)
    assert result.labels.shape == (6,)
    assert result.centroids.shape == (2, 2)
    assert result.scaled_centroids.shape == (2, 2)
    assert result.feature_names == ("age", "income")
    assert result.iterations >= 1
    assert isinstance(result.converged, bool)
    assert result.processing_time_ms >= 0


def test_run_clustering_finds_expected_groups(
    sample_dataset, sample_config
):
    result = run_clustering(sample_dataset, sample_config)

    # The first three and last three observations belong to
    # different groups, regardless of the numeric cluster IDs.
    assert len(set(result.labels[:3])) == 1
    assert len(set(result.labels[3:])) == 1
    assert result.labels[0] != result.labels[3]

    assert sorted(np.bincount(result.labels).tolist()) == [3, 3]


def test_run_clustering_returns_centroids_in_original_units(
    sample_dataset, sample_config
):
    result = run_clustering(sample_dataset, sample_config)

    expected_centroids = np.array(
        [
            [21.0, 25.0],
            [61.0, 90.0],
        ]
    )

    actual_centroids = result.centroids[
        np.argsort(result.centroids[:, 0])
    ]

    np.testing.assert_allclose(
        actual_centroids,
        expected_centroids,
        atol=1e-8,
    )


def test_run_clustering_is_reproducible(
    sample_dataset, sample_config
):
    first = run_clustering(sample_dataset, sample_config)
    second = run_clustering(sample_dataset, sample_config)

    np.testing.assert_array_equal(first.labels, second.labels)
    np.testing.assert_allclose(first.centroids, second.centroids)
    np.testing.assert_allclose(
        first.scaled_centroids,
        second.scaled_centroids,
    )
    assert first.metrics.sse == pytest.approx(second.metrics.sse)
    assert (
        first.metrics.silhouette_score
        == pytest.approx(second.metrics.silhouette_score)
    )


def test_run_clustering_does_not_mutate_input_dataframe(
    sample_dataset, sample_config
):
    original = sample_dataset.copy(deep=True)

    run_clustering(sample_dataset, sample_config)

    pd.testing.assert_frame_equal(sample_dataset, original)


def test_run_clustering_to_dict_omits_labels_by_default(
    sample_dataset, sample_config
):
    result = run_clustering(sample_dataset, sample_config)

    payload = result.to_dict()

    assert "labels" not in payload
    assert payload["algorithm"] == "custom_kmeans"
    assert payload["model_version"] == "kmeans-v1"
    assert payload["n_samples"] == 6
    assert payload["n_clusters"] == 2
    assert payload["features"] == ["age", "income"]


def test_run_clustering_to_dict_includes_labels_when_requested(
    sample_dataset, sample_config
):
    result = run_clustering(sample_dataset, sample_config)

    payload = result.to_dict(include_labels=True)

    assert payload["labels"] == result.labels.tolist()
    assert len(payload["labels"]) == 6


def test_run_clustering_rejects_non_config_argument(sample_dataset):
    with pytest.raises(
        TypeError,
        match="config must be a ClusteringConfig instance",
    ):
        run_clustering(sample_dataset, {"n_clusters": 2})


def test_run_clustering_rejects_single_cluster(sample_dataset):
    config = ClusteringConfig(
        n_clusters=1,
        features=["age", "income"],
        scaling="none",
        include_silhouette=False,
    )

    with pytest.raises(
        ValueError,
        match="at least two clusters are required",
    ):
        run_clustering(sample_dataset, config)


def test_run_clustering_can_disable_silhouette(
    sample_dataset, sample_config
):
    config = ClusteringConfig(
        **{
            **sample_config.__dict__,
            "include_silhouette": False,
        }
    )

    result = run_clustering(sample_dataset, config)

    assert result.metrics.silhouette_score is None
    assert result.metrics.silhouette_sample_size == 0
    assert result.metrics.sse >= 0
