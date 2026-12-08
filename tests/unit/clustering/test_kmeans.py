import numpy as np
import pytest

from clustering_service.kmeans import KMeansFromScratch


@pytest.fixture
def separated_data():
    return np.array(
        [
            [1.0, 1.0],
            [1.5, 1.5],
            [2.0, 2.0],
            [8.0, 8.0],
            [8.5, 8.5],
            [9.0, 9.0],
        ]
    )


def test_fit_returns_fitted_model(separated_data):
    model = KMeansFromScratch(n_clusters=2, random_state=42)

    returned = model.fit(separated_data)

    assert returned is model
    assert model.centroids_ is not None
    assert model.labels_ is not None
    assert model.inertia_ is not None
    assert model.cluster_sizes_ is not None
    assert model.n_features_in_ == 2
    assert model.iterations_ >= 1


def test_fit_finds_expected_groups(separated_data):
    model = KMeansFromScratch(n_clusters=2, random_state=42)
    model.fit(separated_data)

    labels = model.labels_

    assert labels is not None
    assert len(set(labels[:3])) == 1
    assert len(set(labels[3:])) == 1
    assert labels[0] != labels[3]
    assert sorted(model.cluster_sizes_.tolist()) == [3, 3]


def test_fit_calculates_centroids_and_inertia(separated_data):
    model = KMeansFromScratch(n_clusters=2, random_state=42)
    model.fit(separated_data)

    expected = np.array(
        [
            [1.5, 1.5],
            [8.5, 8.5],
        ]
    )
    actual = model.centroids_[np.argsort(model.centroids_[:, 0])]

    np.testing.assert_allclose(actual, expected, atol=1e-8)
    assert model.inertia_ == pytest.approx(2.0)


def test_fit_is_reproducible(separated_data):
    first = KMeansFromScratch(
        n_clusters=2,
        random_state=42,
        n_init=5,
    )
    second = KMeansFromScratch(
        n_clusters=2,
        random_state=42,
        n_init=5,
    )

    first.fit(separated_data)
    second.fit(separated_data)

    np.testing.assert_array_equal(first.labels_, second.labels_)
    np.testing.assert_allclose(first.centroids_, second.centroids_)
    assert first.inertia_ == pytest.approx(second.inertia_)


@pytest.mark.parametrize("init", ["kmeans++", "random"])
def test_fit_supports_initialization_methods(separated_data, init):
    model = KMeansFromScratch(
        n_clusters=2,
        init=init,
        random_state=42,
    )

    model.fit(separated_data)

    assert model.centroids_.shape == (2, 2)
    assert len(np.unique(model.labels_)) == 2


def test_predict_assigns_nearest_centroid(separated_data):
    model = KMeansFromScratch(n_clusters=2, random_state=42)
    model.fit(separated_data)

    predictions = model.predict(
        np.array(
            [
                [1.2, 1.2],
                [8.8, 8.8],
            ]
        )
    )

    assert predictions.shape == (2,)
    assert predictions[0] == model.labels_[0]
    assert predictions[1] == model.labels_[-1]


def test_fit_predict_returns_training_labels(separated_data):
    model = KMeansFromScratch(n_clusters=2, random_state=42)

    labels = model.fit_predict(separated_data)

    assert labels.shape == (len(separated_data),)
    np.testing.assert_array_equal(labels, model.labels_)

    # The returned array must not expose the model's internal label array.
    labels[0] = 999
    assert model.labels_[0] != 999


def test_predict_before_fit_raises_error():
    model = KMeansFromScratch(n_clusters=2)

    with pytest.raises(RuntimeError, match="fit\\(\\) must be called"):
        model.predict(np.array([[1.0, 2.0]]))


def test_predict_rejects_wrong_feature_count(separated_data):
    model = KMeansFromScratch(n_clusters=2)
    model.fit(separated_data)

    with pytest.raises(ValueError, match="must contain 2 columns"):
        model.predict(np.array([[1.0, 2.0, 3.0]]))


@pytest.mark.parametrize(
    "invalid_value",
    [
        [],
        np.array([]),
        np.array([1.0, 2.0]),
        np.array([[1.0, 2.0], [np.nan, 3.0]]),
        np.array([[1.0, 2.0], [np.inf, 3.0]]),
        np.array([["a", "b"], ["c", "d"]]),
    ],
)
def test_fit_rejects_invalid_feature_matrices(invalid_value):
    model = KMeansFromScratch(n_clusters=1)

    with pytest.raises(ValueError):
        model.fit(invalid_value)


def test_fit_rejects_more_clusters_than_rows():
    model = KMeansFromScratch(n_clusters=3)

    with pytest.raises(
        ValueError,
        match="n_clusters cannot exceed the number of rows",
    ):
        model.fit(np.array([[1.0], [2.0]]))


def test_fit_rejects_more_clusters_than_distinct_rows():
    model = KMeansFromScratch(n_clusters=2)

    with pytest.raises(
        ValueError,
        match="n_clusters cannot exceed the number of distinct rows",
    ):
        model.fit(np.array([[1.0], [1.0], [1.0]]))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_clusters": 0},
        {"n_clusters": -1},
        {"n_clusters": True},
        {"n_clusters": 1.5},
        {"n_clusters": 2, "max_iter": 0},
        {"n_clusters": 2, "max_iter": True},
        {"n_clusters": 2, "n_init": 0},
        {"n_clusters": 2, "n_init": False},
        {"n_clusters": 2, "random_state": -1},
        {"n_clusters": 2, "random_state": True},
        {"n_clusters": 2, "tolerance": -0.1},
        {"n_clusters": 2, "tolerance": np.nan},
        {"n_clusters": 2, "init": "invalid"},
    ],
)
def test_constructor_rejects_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        KMeansFromScratch(**kwargs)


def test_failed_refit_clears_previous_fitted_state(separated_data):
    model = KMeansFromScratch(n_clusters=2)
    model.fit(separated_data)

    with pytest.raises(ValueError):
        model.fit(np.array([[1.0, 1.0], [1.0, 1.0]]))

    assert model.centroids_ is None
    assert model.labels_ is None
    assert model.inertia_ is None
    assert model.cluster_sizes_ is None
    assert model.n_features_in_ is None
    assert model.iterations_ == 0
    assert model.converged_ is False