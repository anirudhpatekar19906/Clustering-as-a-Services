
"""Unit tests for numeric dataset preprocessing."""

import json

import numpy as np
import pandas as pd
import pytest

from clustering_service.preprocessing import (
    NumericPreprocessor,
    PreprocessingConfig,
    preprocess_dataset,
)


@pytest.fixture
def numeric_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "age": [20.0, 30.0, 40.0],
            "income": [100.0, 200.0, 300.0],
            "category": ["a", "b", "c"],
            "active": [True, False, True],
        }
    )


def test_default_configuration() -> None:
    config = PreprocessingConfig()

    assert config.features is None
    assert config.method == "standardize"
    assert config.missing_values == "median"


@pytest.mark.parametrize("method", ["none", "standardize", "minmax"])
def test_supported_scaling_methods(method: str) -> None:
    processor = NumericPreprocessor(PreprocessingConfig(method=method))

    assert processor.config.method == method


@pytest.mark.parametrize("method", ["invalid", "", None])
def test_invalid_scaling_method(method: str) -> None:
    with pytest.raises(ValueError, match="method"):
        NumericPreprocessor(PreprocessingConfig(method=method))


@pytest.mark.parametrize("method", ["error", "median", "mean", "zero"])
def test_supported_missing_value_methods(method: str) -> None:
    processor = NumericPreprocessor(
        PreprocessingConfig(missing_values=method)
    )

    assert processor.config.missing_values == method


@pytest.mark.parametrize("method", ["invalid", "", None])
def test_invalid_missing_value_method(method: str) -> None:
    with pytest.raises(ValueError, match="missing_values"):
        NumericPreprocessor(PreprocessingConfig(missing_values=method))


def test_fit_rejects_non_dataframe() -> None:
    processor = NumericPreprocessor()

    with pytest.raises(TypeError, match="pandas DataFrame"):
        processor.fit([[1, 2], [3, 4]])


@pytest.mark.parametrize(
    ("frame", "minimum"),
    [
        (pd.DataFrame({"x": [1]}), 2),
        (pd.DataFrame({"x": []}), 2),
    ],
)
def test_fit_requires_at_least_two_rows(
    frame: pd.DataFrame,
    minimum: int,
) -> None:
    processor = NumericPreprocessor()

    with pytest.raises(ValueError, match=f"at least {minimum}"):
        processor.fit(frame)


def test_transform_requires_at_least_one_row() -> None:
    processor = NumericPreprocessor()
    processor.fit(pd.DataFrame({"x": [1.0, 2.0]}))

    with pytest.raises(ValueError, match="at least 1"):
        processor.transform(pd.DataFrame({"x": []}))


def test_rejects_duplicate_dataframe_columns() -> None:
    frame = pd.DataFrame([[1, 2], [3, 4]], columns=["x", "x"])

    with pytest.raises(ValueError, match="column names must be unique"):
        NumericPreprocessor().fit(frame)


@pytest.mark.parametrize(
    "columns",
    [
        [None],
        [""],
        ["   "],
        [1],
    ],
)
def test_rejects_invalid_dataframe_column_names(
    columns: list[object],
) -> None:
    frame = pd.DataFrame([[1], [2]], columns=columns)

    with pytest.raises(ValueError, match="nonempty string"):
        NumericPreprocessor().fit(frame)


def test_automatic_feature_selection_excludes_non_numeric_and_boolean(
    numeric_frame: pd.DataFrame,
) -> None:
    processor = NumericPreprocessor()
    processor.fit(numeric_frame)

    assert processor.feature_names_ == ("age", "income")


def test_explicit_feature_selection_accepts_numeric_strings() -> None:
    frame = pd.DataFrame(
        {
            "measurement": ["1.5", "2.5", "3.5"],
            "description": ["low", "medium", "high"],
        }
    )
    processor = NumericPreprocessor(
        PreprocessingConfig(features=["measurement"], method="none")
    )

    result = processor.fit_transform(frame)

    assert processor.feature_names_ == ("measurement",)
    np.testing.assert_allclose(result[:, 0], [1.5, 2.5, 3.5])


def test_rejects_dataset_without_numeric_features() -> None:
    frame = pd.DataFrame({"name": ["a", "b"], "group": ["x", "y"]})

    with pytest.raises(ValueError, match="at least one valid numeric"):
        NumericPreprocessor().fit(frame)


@pytest.mark.parametrize(
    "features",
    [
        [],
        [""],
        ["   "],
        [None],
        ["x", "x"],
    ],
)
def test_rejects_invalid_feature_selection(
    features: list[object],
) -> None:
    frame = pd.DataFrame({"x": [1, 2], "y": [3, 4]})
    processor = NumericPreprocessor(
        PreprocessingConfig(features=features)
    )

    with pytest.raises(ValueError):
        processor.fit(frame)


def test_rejects_missing_selected_feature() -> None:
    frame = pd.DataFrame({"x": [1, 2]})
    processor = NumericPreprocessor(
        PreprocessingConfig(features=["missing"])
    )

    with pytest.raises(ValueError, match="feature columns not found"):
        processor.fit(frame)


def test_rejects_nonnumeric_text() -> None:
    frame = pd.DataFrame({"x": ["1", "not-a-number", "3"]})
    processor = NumericPreprocessor(
        PreprocessingConfig(features=["x"])
    )

    with pytest.raises(ValueError, match="non-numeric"):
        processor.fit(frame)


def test_whitespace_only_values_are_treated_as_missing() -> None:
    frame = pd.DataFrame({"x": ["1", "   ", "3"]})
    processor = NumericPreprocessor(
        PreprocessingConfig(
            features=["x"],
            method="none",
            missing_values="zero",
        )
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(result[:, 0], [1.0, 0.0, 3.0])


@pytest.mark.parametrize("value", [np.inf, -np.inf])
def test_rejects_infinite_values(value: float) -> None:
    frame = pd.DataFrame({"x": [1.0, value, 3.0]})
    processor = NumericPreprocessor()

    with pytest.raises(ValueError, match="infinity"):
        processor.fit(frame)


def test_rejects_oversized_numeric_values() -> None:
    frame = pd.DataFrame({"x": [1.0, 1e309, 3.0]})
    processor = NumericPreprocessor()

    with pytest.raises(ValueError, match="infinity|oversized"):
        processor.fit(frame)


def test_missing_values_error_strategy_rejects_nan() -> None:
    frame = pd.DataFrame({"x": [1.0, np.nan, 3.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(missing_values="error")
    )

    with pytest.raises(ValueError, match="missing data"):
        processor.fit(frame)


def test_median_imputation() -> None:
    frame = pd.DataFrame({"x": [1.0, np.nan, 9.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="none", missing_values="median")
    )

    result = processor.fit_transform(frame)

    assert processor.imputation_values_ is not None
    np.testing.assert_allclose(processor.imputation_values_, [5.0])
    np.testing.assert_allclose(result[:, 0], [1.0, 5.0, 9.0])


def test_mean_imputation() -> None:
    frame = pd.DataFrame({"x": [1.0, np.nan, 5.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="none", missing_values="mean")
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(processor.imputation_values_, [3.0])
    np.testing.assert_allclose(result[:, 0], [1.0, 3.0, 5.0])


def test_zero_imputation() -> None:
    frame = pd.DataFrame({"x": [1.0, np.nan, 5.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="none", missing_values="zero")
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(processor.imputation_values_, [0.0])
    np.testing.assert_allclose(result[:, 0], [1.0, 0.0, 5.0])


def test_rejects_feature_with_only_missing_values() -> None:
    frame = pd.DataFrame(
        {
            "x": [np.nan, np.nan, np.nan],
            "y": [1.0, 2.0, 3.0],
        }
    )
    processor = NumericPreprocessor()

    with pytest.raises(ValueError, match="only missing values"):
        processor.fit(frame)


def test_standardization_uses_population_standard_deviation() -> None:
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="standardize")
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(result[:, 0], [-np.sqrt(1.5), 0.0, np.sqrt(1.5)])
    assert processor.offsets_ is not None
    assert processor.scales_ is not None
    np.testing.assert_allclose(processor.offsets_, [2.0])
    np.testing.assert_allclose(processor.scales_, [np.sqrt(2.0 / 3.0)])


def test_minmax_scaling() -> None:
    frame = pd.DataFrame({"x": [10.0, 20.0, 30.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="minmax")
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(result[:, 0], [0.0, 0.5, 1.0])
    np.testing.assert_allclose(processor.offsets_, [10.0])
    np.testing.assert_allclose(processor.scales_, [20.0])


def test_no_scaling_preserves_values() -> None:
    frame = pd.DataFrame({"x": [10.0, 20.0, 30.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="none")
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(result[:, 0], [10.0, 20.0, 30.0])
    np.testing.assert_allclose(processor.offsets_, [0.0])
    np.testing.assert_allclose(processor.scales_, [1.0])


@pytest.mark.parametrize("method", ["standardize", "minmax"])
def test_constant_feature_does_not_divide_by_zero(method: str) -> None:
    frame = pd.DataFrame({"x": [5.0, 5.0, 5.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method=method)
    )

    result = processor.fit_transform(frame)

    np.testing.assert_allclose(result[:, 0], [0.0, 0.0, 0.0])
    np.testing.assert_allclose(processor.scales_, [1.0])


def test_transform_reuses_fitted_statistics() -> None:
    training = pd.DataFrame({"x": [0.0, 10.0, 20.0]})
    incoming = pd.DataFrame({"x": [10.0, 30.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="standardize")
    )

    processor.fit(training)
    transformed = processor.transform(incoming)

    expected = (np.array([10.0, 30.0]) - 10.0) / np.std(
        [0.0, 10.0, 20.0]
    )
    np.testing.assert_allclose(transformed[:, 0], expected)


def test_transform_accepts_different_column_order() -> None:
    training = pd.DataFrame(
        {"x": [1.0, 2.0, 3.0], "y": [10.0, 20.0, 30.0]}
    )
    incoming = pd.DataFrame(
        {"y": [20.0], "x": [2.0], "extra": ["ignored"]}
    )
    processor = NumericPreprocessor(
        PreprocessingConfig(features=["x", "y"], method="none")
    )

    processor.fit(training)
    result = processor.transform(incoming)

    np.testing.assert_allclose(result, [[2.0, 20.0]])


def test_transform_rejects_missing_fitted_feature() -> None:
    processor = NumericPreprocessor()
    processor.fit(pd.DataFrame({"x": [1.0, 2.0]}))

    with pytest.raises(ValueError, match="feature columns not found"):
        processor.transform(pd.DataFrame({"y": [3.0]}))


def test_transform_reuses_training_imputation_values() -> None:
    training = pd.DataFrame({"x": [1.0, np.nan, 5.0]})
    incoming = pd.DataFrame({"x": [np.nan]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="none", missing_values="mean")
    )

    processor.fit(training)
    result = processor.transform(incoming)

    np.testing.assert_allclose(result, [[3.0]])


def test_transform_rejects_non_finite_output() -> None:
    training = pd.DataFrame({"x": [1.0, 2.0]})
    incoming = pd.DataFrame({"x": [-1e308]})
    processor = NumericPreprocessor(
        PreprocessingConfig(method="standardize")
    )

    processor.fit(training)

    with pytest.raises(ValueError, match="non-finite"):
        processor.transform(incoming)


def test_transform_before_fit_is_rejected() -> None:
    processor = NumericPreprocessor()

    with pytest.raises(RuntimeError, match="call fit"):
        processor.transform(pd.DataFrame({"x": [1.0]}))


def test_metadata_before_fit_is_rejected() -> None:
    processor = NumericPreprocessor()

    with pytest.raises(RuntimeError, match="call fit"):
        processor.get_metadata()


def test_metadata_is_json_serializable() -> None:
    frame = pd.DataFrame(
        {
            "x": [1.0, np.nan, 3.0],
            "y": [10.0, 20.0, 30.0],
        }
    )
    processor = NumericPreprocessor(
        PreprocessingConfig(
            features=["x", "y"],
            method="standardize",
            missing_values="median",
        )
    )
    processor.fit(frame)

    metadata = processor.get_metadata()
    serialized = json.dumps(metadata)

    assert json.loads(serialized) == metadata
    assert metadata["features"] == ["x", "y"]
    assert metadata["n_samples_fit"] == 3


def test_fit_transform_matches_fit_then_transform() -> None:
    frame = pd.DataFrame(
        {
            "x": [1.0, 2.0, 3.0],
            "y": [10.0, 20.0, 30.0],
        }
    )
    config = PreprocessingConfig(method="standardize")

    combined = NumericPreprocessor(config).fit_transform(frame)

    separate_processor = NumericPreprocessor(config)
    separate_processor.fit(frame)
    separate = separate_processor.transform(frame)

    np.testing.assert_allclose(combined, separate)


def test_preprocess_dataset_returns_expected_metadata() -> None:
    frame = pd.DataFrame(
        {
            "x": [1.0, 2.0, 3.0],
            "y": [10.0, 20.0, 30.0],
        }
    )

    result = preprocess_dataset(
        frame,
        PreprocessingConfig(
            features=["x", "y"],
            method="standardize",
            missing_values="median",
        ),
    )

    assert result.feature_names == ("x", "y")
    assert result.method == "standardize"
    assert result.missing_values == "median"
    assert result.means is not None
    assert result.scales is not None
    assert result.imputation_values is not None
    assert result.minima is None
    assert result.values.shape == (3, 2)


def test_preprocess_dataset_minmax_metadata() -> None:
    frame = pd.DataFrame({"x": [10.0, 20.0, 30.0]})

    result = preprocess_dataset(
        frame,
        PreprocessingConfig(method="minmax"),
    )

    assert result.means is None
    assert result.minima == (10.0,)
    assert result.scales == (20.0,)


def test_preprocess_dataset_none_metadata() -> None:
    frame = pd.DataFrame({"x": [10.0, 20.0, 30.0]})

    result = preprocess_dataset(
        frame,
        PreprocessingConfig(method="none"),
    )

    assert result.means is None
    assert result.minima is None
    assert result.scales is None


def test_preprocess_dataset_error_strategy_has_no_imputation_metadata() -> None:
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0]})

    result = preprocess_dataset(
        frame,
        PreprocessingConfig(
            method="none",
            missing_values="error",
        ),
    )

    assert result.imputation_values is None
