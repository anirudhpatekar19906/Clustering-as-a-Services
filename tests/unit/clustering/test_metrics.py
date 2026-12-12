
"""Unit tests for custom clustering evaluation metrics."""

import json

import numpy as np
import pytest

from clustering_service.metrics import (
    ClusteringMetrics,
    _silhouette_for_sample,
    _stratified_indices,
    calculate_silhouette_score,
    calculate_sse,
    evaluate_clustering,
)


@pytest.fixture
def separated_data() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    features = np.array(
        [[0.0, 0.0], [0.0, 1.0], [10.0, 10.0], [10.0, 11.0]]
    )
    labels = np.array([0, 0, 1, 1])
    centroids = np.array([[0.0, 0.5], [10.0, 10.5]])
    return features, labels, centroids


# ---------------------------------------------------------------------------
# ClusteringMetrics
# ---------------------------------------------------------------------------

def test_metrics_to_dict_returns_all_fields() -> None:
    metrics = ClusteringMetrics(
        sse=2.5,
        cluster_sizes={0: 3, 1: 2},
        silhouette_score=0.75,
        n_samples=5,
        n_clusters=2,
        silhouette_sample_size=5,
        silhouette_is_approximate=False,
    )

    result = metrics.to_dict()

    assert result == {
        "sse": 2.5,
        "cluster_sizes": {0: 3, 1: 2},
        "silhouette_score": 0.75,
        "n_samples": 5,
        "n_clusters": 2,
        "silhouette_sample_size": 5,
        "silhouette_is_approximate": False,
    }


def test_metrics_to_dict_is_json_serializable() -> None:
    metrics = ClusteringMetrics(
        sse=1.25,
        cluster_sizes={0: 2, 1: 2},
        silhouette_score=None,
        n_samples=4,
        n_clusters=2,
        silhouette_sample_size=0,
        silhouette_is_approximate=False,
    )

    serialized = json.dumps(metrics.to_dict())

    assert json.loads(serialized)["silhouette_score"] is None


# ---------------------------------------------------------------------------
# Feature validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "features",
    [
        np.array([1.0, 2.0]),
        np.empty((0, 2)),
        np.empty((2, 0)),
        np.empty((0, 0)),
    ],
)
def test_rejects_invalid_feature_dimensions(features: np.ndarray) -> None:
    with pytest.raises(ValueError, match="nonempty 2D"):
        calculate_sse(features, [0, 0], [[1.0, 2.0]])


def test_rejects_non_numeric_features() -> None:
    features = np.array([["one"], ["two"]])

    with pytest.raises(ValueError, match="numeric"):
        calculate_sse(features, [0, 0], [[1.0]])


@pytest.mark.parametrize("value", [np.inf, -np.inf, np.nan])
def test_rejects_non_finite_features(value: float) -> None:
    features = np.array([[1.0], [value]])

    with pytest.raises(ValueError, match="finite"):
        calculate_sse(features, [0, 0], [[1.0]])


def test_rejects_centroid_with_different_feature_count() -> None:
    with pytest.raises(ValueError, match="same column count"):
        calculate_sse(
            [[1.0, 2.0], [3.0, 4.0]],
            [0, 0],
            [[1.0]],
        )


# ---------------------------------------------------------------------------
# Label validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "labels",
    [
        np.array([[0], [1]]),
        np.array([0]),
        np.array([0, 1, 0]),
    ],
)
def test_rejects_labels_with_invalid_shape_or_length(
    labels: np.ndarray,
) -> None:
    with pytest.raises(ValueError, match="1D array"):
        calculate_sse(
            [[1.0], [2.0]],
            labels,
            [[1.0], [2.0]],
        )


@pytest.mark.parametrize(
    "labels",
    [
        np.array([0.0, 1.0]),
        np.array([0, 1], dtype=object),
        np.array(["0", "1"]),
        np.array([True, False]),
    ],
)
def test_rejects_non_integer_labels(labels: np.ndarray) -> None:
    with pytest.raises(ValueError, match="integer cluster"):
        calculate_sse(
            [[1.0], [2.0]],
            labels,
            [[1.0], [2.0]],
        )


def test_rejects_negative_labels() -> None:
    with pytest.raises(ValueError, match="nonnegative integers"):
        calculate_sse(
            [[1.0], [2.0]],
            [-1, 0],
            [[1.0], [2.0]],
        )


def test_rejects_labels_above_int64_range() -> None:
    labels = np.array(
        [0, np.iinfo(np.uint64).max],
        dtype=np.uint64,
    )

    with pytest.raises(ValueError, match="int64 range"):
        calculate_sse(
            [[1.0], [2.0]],
            labels,
            [[1.0], [2.0]],
        )


def test_rejects_labels_that_reference_missing_centroids() -> None:
    with pytest.raises(ValueError, match="every centroid"):
        calculate_sse(
            [[1.0], [2.0]],
            [0, 0],
            [[1.0], [2.0]],
        )


def test_rejects_labels_outside_centroid_range() -> None:
    with pytest.raises(ValueError, match="every centroid"):
        calculate_sse(
            [[1.0], [2.0]],
            [0, 2],
            [[1.0], [2.0]],
        )


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------

def test_calculate_sse_for_separated_data(
    separated_data: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> None:
    features, labels, centroids = separated_data

    result = calculate_sse(features, labels, centroids)

    assert result == pytest.approx(1.0)


def test_calculate_sse_for_exact_centroids() -> None:
    features = np.array([[0.0], [10.0]])
    labels = np.array([0, 1])
    centroids = np.array([[0.0], [10.0]])

    assert calculate_sse(features, labels, centroids) == 0.0


def test_calculate_sse_uses_correct_centroid_per_label() -> None:
    features = np.array([[1.0], [9.0], [2.0], [8.0]])
    labels = np.array([0, 1, 0, 1])
    centroids = np.array([[1.5], [8.5]])

    result = calculate_sse(features, labels, centroids)

    assert result == pytest.approx(1.0)


def test_calculate_sse_rejects_overflow() -> None:
    features = np.array([[1e308], [-1e308]])
    labels = np.array([0, 1])
    centroids = np.array([[-1e308], [1e308]])

    with pytest.raises(ValueError, match="SSE overflowed"):
        calculate_sse(features, labels, centroids)


# ---------------------------------------------------------------------------
# Stratified sampling
# ---------------------------------------------------------------------------

def test_stratified_indices_returns_every_row_when_sample_is_large() -> None:
    labels = np.array([0, 0, 1, 1])

    result = _stratified_indices(labels, sample_size=4, seed=42)

    np.testing.assert_array_equal(result, [0, 1, 2, 3])


def test_stratified_indices_rejects_sample_smaller_than_cluster_count() -> None:
    labels = np.array([0, 0, 1, 1, 2, 2])

    with pytest.raises(ValueError, match="at least the number of clusters"):
        _stratified_indices(labels, sample_size=2, seed=42)


def test_stratified_indices_is_deterministic() -> None:
    labels = np.array([0] * 10 + [1] * 10 + [2] * 10)

    first = _stratified_indices(labels, sample_size=9, seed=42)
    second = _stratified_indices(labels, sample_size=9, seed=42)

    np.testing.assert_array_equal(first, second)


def test_stratified_indices_returns_sorted_unique_indices() -> None:
    labels = np.array([0] * 10 + [1] * 10 + [2] * 10)

    result = _stratified_indices(labels, sample_size=12, seed=7)

    assert len(result) == 12
    assert len(np.unique(result)) == 12
    assert np.all(result[:-1] < result[1:])
    assert np.all(result >= 0)
    assert np.all(result < len(labels))


def test_stratified_indices_preserves_cluster_representatives() -> None:
    labels = np.array([0] * 10 + [1] * 10 + [2] * 10)

    result = _stratified_indices(labels, sample_size=6, seed=42)

    assert set(labels[result]) == {0, 1, 2}
    assert all(np.count_nonzero(labels[result] == cluster) >= 2
               for cluster in (0, 1, 2))


def test_stratified_indices_handles_singleton_clusters() -> None:
    labels = np.array([0, 1, 1, 2, 2, 2])

    result = _stratified_indices(labels, sample_size=3, seed=42)

    assert len(result) == 3
    assert set(labels[result]) == {0, 1, 2}


def test_stratified_indices_distributes_remaining_quota() -> None:
    labels = np.array([0] * 10 + [1] * 5 + [2] * 3)

    result = _stratified_indices(labels, sample_size=12, seed=42)

    assert len(result) == 12
    assert set(labels[result]) == {0, 1, 2}


# ---------------------------------------------------------------------------
# Silhouette calculation
# ---------------------------------------------------------------------------

def test_silhouette_score_for_well_separated_clusters(
    separated_data: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> None:
    features, labels, _ = separated_data

    score = calculate_silhouette_score(features, labels)

    assert score == pytest.approx(0.929, abs=0.002)


def test_silhouette_score_is_deterministic_when_sampling() -> None:
    features = np.array(
        [[float(i), 0.0] for i in range(10)]
        + [[float(i), 10.0] for i in range(10)]
    )
    labels = np.array([0] * 10 + [1] * 10)

    first = calculate_silhouette_score(
        features, labels, sample_size=8, random_state=123
    )
    second = calculate_silhouette_score(
        features, labels, sample_size=8, random_state=123
    )

    assert first == second


def test_silhouette_score_uses_exact_data_when_sample_is_large() -> None:
    features = np.array([[0.0], [1.0], [10.0], [11.0]])
    labels = np.array([0, 0, 1, 1])

    exact = calculate_silhouette_score(
        features, labels, sample_size=100
    )
    default = calculate_silhouette_score(features, labels)

    assert exact == default


def test_silhouette_score_rejects_single_cluster() -> None:
    with pytest.raises(ValueError, match="at least two clusters"):
        calculate_silhouette_score(
            [[0.0], [1.0], [2.0]],
            [0, 0, 0],
        )


@pytest.mark.parametrize("sample_size", [1, 0, -1, 2.5, True, "5"])
def test_silhouette_score_rejects_invalid_sample_size(
    sample_size: object,
) -> None:
    with pytest.raises(ValueError, match="sample_size"):
        calculate_silhouette_score(
            [[0.0], [1.0], [10.0], [11.0]],
            [0, 0, 1, 1],
            sample_size=sample_size,
        )


@pytest.mark.parametrize("random_state", [-1, 1.5, True, "42"])
def test_silhouette_score_rejects_invalid_random_state(
    random_state: object,
) -> None:
    with pytest.raises(ValueError, match="random_state"):
        calculate_silhouette_score(
            [[0.0], [1.0], [10.0], [11.0]],
            [0, 0, 1, 1],
            random_state=random_state,
        )


def test_silhouette_score_rejects_sample_smaller_than_cluster_count() -> None:
    features = np.array(
        [[0.0], [1.0], [10.0], [11.0], [20.0], [21.0]]
    )
    labels = np.array([0, 0, 1, 1, 2, 2])

    with pytest.raises(ValueError, match="at least the number of clusters"):
        calculate_silhouette_score(
            features, labels, sample_size=2
        )


def test_silhouette_score_handles_singleton_cluster() -> None:
    features = np.array([[0.0], [1.0], [10.0]])
    labels = np.array([0, 0, 1])

    score = calculate_silhouette_score(features, labels)

    assert np.isfinite(score)
    assert -1.0 <= score <= 1.0


def test_silhouette_score_returns_zero_for_identical_points() -> None:
    features = np.zeros((4, 2))
    labels = np.array([0, 0, 1, 1])

    score = calculate_silhouette_score(features, labels)

    assert score == 0.0


def test_silhouette_score_rejects_distance_overflow() -> None:
    features = np.array([[-1e308], [1e308]])
    labels = np.array([0, 1])

    with pytest.raises(ValueError, match="silhouette distances overflowed"):
        calculate_silhouette_score(features, labels)


def test_silhouette_for_sample_handles_singleton_cluster() -> None:
    features = np.array([[0.0], [1.0], [10.0]])
    labels = np.array([0, 0, 1])

    score = _silhouette_for_sample(features, labels)

    assert np.isfinite(score)
    assert -1.0 <= score <= 1.0


# ---------------------------------------------------------------------------
# Complete evaluation
# ---------------------------------------------------------------------------

def test_evaluate_clustering_returns_expected_metrics(
    separated_data: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> None:
    features, labels, centroids = separated_data

    result = evaluate_clustering(features, labels, centroids)

    assert result.sse == pytest.approx(1.0)
    assert result.cluster_sizes == {0: 2, 1: 2}
    assert result.n_samples == 4
    assert result.n_clusters == 2
    assert result.silhouette_score is not None
    assert result.silhouette_sample_size == 4
    assert result.silhouette_is_approximate is False


def test_evaluate_clustering_without_silhouette(
    separated_data: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> None:
    features, labels, centroids = separated_data

    result = evaluate_clustering(
        features,
        labels,
        centroids,
        include_silhouette=False,
    )

    assert result.silhouette_score is None
    assert result.silhouette_sample_size == 0
    assert result.silhouette_is_approximate is False
    assert result.sse == pytest.approx(1.0)


def test_evaluate_clustering_with_one_centroid_skips_silhouette() -> None:
    features = np.array([[0.0], [1.0], [2.0]])
    labels = np.array([0, 0, 0])
    centroids = np.array([[1.0]])

    result = evaluate_clustering(features, labels, centroids)

    assert result.n_clusters == 1
    assert result.cluster_sizes == {0: 3}
    assert result.silhouette_score is None
    assert result.silhouette_sample_size == 0


def test_evaluate_clustering_reports_approximate_silhouette() -> None:
    features = np.array(
        [[float(i), 0.0] for i in range(10)]
        + [[float(i), 10.0] for i in range(10)]
    )
    labels = np.array([0] * 10 + [1] * 10)
    centroids = np.array([[4.5, 0.0], [4.5, 10.0]])

    result = evaluate_clustering(
        features,
        labels,
        centroids,
        silhouette_sample_size=8,
        random_state=42,
    )

    assert result.silhouette_score is not None
    assert result.silhouette_sample_size == 8
    assert result.silhouette_is_approximate is True


def test_evaluate_clustering_caps_sample_size_at_dataset_size() -> None:
    features = np.array([[0.0], [1.0], [10.0], [11.0]])
    labels = np.array([0, 0, 1, 1])
    centroids = np.array([[0.5], [10.5]])

    result = evaluate_clustering(
        features,
        labels,
        centroids,
        silhouette_sample_size=100,
    )

    assert result.silhouette_sample_size == 4
    assert result.silhouette_is_approximate is False


def test_evaluate_clustering_returns_zero_sample_when_silhouette_disabled() -> None:
    features = np.array([[0.0], [1.0], [10.0], [11.0]])
    labels = np.array([0, 0, 1, 1])
    centroids = np.array([[0.5], [10.5]])

    result = evaluate_clustering(
        features,
        labels,
        centroids,
        include_silhouette=False,
    )

    assert result.silhouette_sample_size == 0
    assert result.silhouette_score is None
