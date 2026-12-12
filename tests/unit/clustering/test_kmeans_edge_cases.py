
"""Edge-case tests for the custom NumPy K-Means implementation."""

import numpy as np
import pytest

from clustering_service.kmeans import KMeansFromScratch


def test_squared_distances_rejects_overflow() -> None:
    values = np.array([[1e308]])
    centroids = np.array([[-1e308]])

    with pytest.raises(ValueError, match="squared distances overflowed"):
        KMeansFromScratch._squared_distances(values, centroids)


def test_kmeans_plus_plus_rejects_zero_distance_weights() -> None:
    model = KMeansFromScratch(n_clusters=2, init="kmeans++")
    values = np.array([[1.0], [1.0]])

    class FixedRng:
        @staticmethod
        def integers(_size: int) -> int:
            return 0

    with pytest.raises(ValueError, match="cannot initialize distinct centroids"):
        model._initialize(values, FixedRng())


def test_kmeans_plus_plus_rejects_non_finite_weight_sum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(n_clusters=2, init="kmeans++")
    values = np.array([[0.0], [1.0]])

    def fake_assign(
        _values: np.ndarray,
        _centroids: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        return np.array([0, 1]), np.array([np.inf, np.inf])

    monkeypatch.setattr(model, "_assign", fake_assign)

    with pytest.raises(ValueError, match="cannot initialize distinct centroids"):
        model._initialize(values, np.random.default_rng(42))


def test_empty_cluster_repair_moves_farthest_donor_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        init="random",
        max_iter=1,
    )
    values = np.array([[0.0], [10.0], [20.0]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[0.0], [100.0]]),
    )

    calls = 0

    def fake_assign(
        _values: np.ndarray,
        _centroids: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        nonlocal calls
        calls += 1

        if calls == 1:
            return (
                np.array([0, 0, 0]),
                np.array([1.0, 4.0, 9.0]),
            )

        if calls == 2:
            return (
                np.array([0, 0, 1]),
                np.array([1.0, 4.0, 9.0]),
            )

        return (
            np.array([0, 0, 1]),
            np.array([1.0, 4.0, 9.0]),
        )

    monkeypatch.setattr(model, "_assign", fake_assign)

    result = model._run_once(values, np.random.default_rng(42))

    assert result is not None
    centroids, labels, inertia, iterations, converged = result

    np.testing.assert_array_equal(labels, [0, 0, 1])
    np.testing.assert_allclose(centroids, [[5.0], [20.0]])
    assert inertia == pytest.approx(14.0)
    assert iterations == 1
    assert converged is False


def test_empty_cluster_repair_returns_none_without_donor_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=3,
        init="random",
        max_iter=1,
    )
    values = np.array([[0.0], [10.0]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[0.0], [10.0], [20.0]]),
    )
    monkeypatch.setattr(
        model,
        "_assign",
        lambda _values, _centroids: (
            np.array([0, 1]),
            np.array([0.0, 0.0]),
        ),
    )

    result = model._run_once(values, np.random.default_rng(42))

    assert result is None


def test_final_empty_cluster_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        init="random",
        max_iter=1,
    )
    values = np.array([[0.0], [10.0], [20.0]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[0.0], [100.0]]),
    )

    calls = 0

    def fake_assign(
        _values: np.ndarray,
        _centroids: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        nonlocal calls
        calls += 1

        if calls == 1:
            return (
                np.array([0, 0, 0]),
                np.array([1.0, 4.0, 9.0]),
            )

        if calls == 2:
            return (
                np.array([0, 0, 1]),
                np.array([1.0, 4.0, 9.0]),
            )

        return (
            np.array([0, 0, 0]),
            np.array([1.0, 4.0, 9.0]),
        )

    monkeypatch.setattr(model, "_assign", fake_assign)

    assert model._run_once(values, np.random.default_rng(42)) is None


def test_fit_rejects_when_all_initializations_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        n_init=2,
    )
    values = np.array([[0.0], [10.0], [20.0]])

    monkeypatch.setattr(model, "_run_once", lambda _values, _rng: None)

    with pytest.raises(ValueError, match="unable to form nonempty clusters"):
        model.fit(values)


def test_predict_rejects_squared_distance_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(n_clusters=2)
    model.centroids_ = np.array([[-1e308], [1e308]])
    model.n_features_in_ = 1

    with pytest.raises(ValueError, match="squared distances overflowed"):
        model.predict(np.array([[1e308]]))


def test_fit_rejects_centroid_update_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        init="random",
        max_iter=1,
    )
    values = np.array([[1.7e308], [1.7e308], [1.7e308], [1.7e308]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[0.0], [1.0]]),
    )
    monkeypatch.setattr(
        model,
        "_assign",
        lambda _values, _centroids: (
            np.array([0, 0, 1, 1]),
            np.zeros(4),
        ),
    )

    with pytest.raises(ValueError, match="centroid update overflowed"):
        model._run_once(values, np.random.default_rng(42))


def test_fit_rejects_inertia_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        init="random",
        max_iter=1,
    )
    values = np.array([[0.0], [10.0]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[0.0], [10.0]]),
    )

    calls = 0

    def fake_assign(
        _values: np.ndarray,
        _centroids: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        nonlocal calls
        calls += 1

        if calls == 1:
            return (
                np.array([0, 1]),
                np.array([0.0, 0.0]),
            )

        if calls == 2:
            return (
                np.array([0, 1]),
                np.array([0.0, 0.0]),
            )

        return (
            np.array([0, 1]),
            np.array([1e308, 1e308]),
        )

    monkeypatch.setattr(model, "_assign", fake_assign)

    with pytest.raises(ValueError, match="inertia overflowed"):
        model._run_once(values, np.random.default_rng(42))


def test_fit_does_not_mark_overflowing_movement_as_converged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = KMeansFromScratch(
        n_clusters=2,
        init="random",
        max_iter=1,
    )
    values = np.array([[0.0], [10.0]])

    monkeypatch.setattr(
        model,
        "_initialize",
        lambda _values, _rng: np.array([[-1e200], [1e200]]),
    )

    monkeypatch.setattr(
        model,
        "_assign",
        lambda _values, _centroids: (
            np.array([0, 1]),
            np.zeros(2),
        ),
    )

    result = model._run_once(values, np.random.default_rng(42))

    assert result is not None
    _, labels, inertia, iterations, converged = result

    np.testing.assert_array_equal(labels, [0, 1])
    assert inertia == 0.0
    assert iterations == 1
    assert converged is False
    