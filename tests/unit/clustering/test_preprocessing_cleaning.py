
"""Tests for duplicate detection and IQR outlier handling."""

import json

import numpy as np
import pandas as pd
import pytest

from clustering_service.preprocessing import (
    NumericPreprocessor,
    PreprocessingConfig,
)


def test_duplicate_rows_are_kept_by_default():
    frame = pd.DataFrame({"x": [1.0, 2.0, 2.0, 4.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(method="none")
    )
    result = processor.fit_transform(frame)

    assert result.shape == (4, 1)
    assert processor.n_duplicate_rows_fit_ == 1


def test_duplicate_rows_can_be_rejected():
    frame = pd.DataFrame({"x": [1.0, 2.0, 2.0, 4.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            duplicate_rows="error",
        )
    )

    with pytest.raises(ValueError, match="duplicate row"):
        processor.fit(frame)


def test_duplicate_detection_uses_selected_features():
    frame = pd.DataFrame(
        {
            "x": [1.0, 1.0, 2.0],
            "description": ["first", "second", "third"],
        }
    )

    processor = NumericPreprocessor(
        PreprocessingConfig(
            features=["x"],
            method="none",
            duplicate_rows="error",
        )
    )

    with pytest.raises(ValueError, match="duplicate row"):
        processor.fit(frame)


def test_transform_rejects_duplicate_rows_when_configured():
    training = pd.DataFrame({"x": [1.0, 2.0, 3.0]})
    incoming = pd.DataFrame({"x": [4.0, 4.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            duplicate_rows="error",
        )
    )
    processor.fit(training)

    with pytest.raises(ValueError, match="duplicate row"):
        processor.transform(incoming)


def test_outlier_none_preserves_extreme_values():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(method="none", outliers="none")
    )
    result = processor.fit_transform(frame)

    assert result[-1, 0] == 100.0
    assert processor.n_outlier_values_fit_ == 0


def test_outlier_clip_limits_extreme_values():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            outliers="clip",
        )
    )
    result = processor.fit_transform(frame)

    assert result[-1, 0] == pytest.approx(7.0)
    assert processor.n_outlier_values_fit_ == 1


def test_outlier_error_rejects_extreme_values():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            outliers="error",
        )
    )

    with pytest.raises(ValueError, match="outlier"):
        processor.fit(frame)


def test_transform_reuses_training_outlier_bounds():
    training = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0]})
    incoming = pd.DataFrame({"x": [100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            outliers="clip",
        )
    )
    processor.fit(training)

    result = processor.transform(incoming)

    assert result[0, 0] == pytest.approx(7.0)


def test_outlier_clipping_preserves_row_count():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            outliers="clip",
        )
    )
    result = processor.fit_transform(frame)

    assert result.shape == (len(frame), 1)


@pytest.mark.parametrize("factor", [0, -1, np.inf, -np.inf, np.nan])
def test_invalid_outlier_factor_is_rejected(factor):
    with pytest.raises(ValueError, match="outlier_factor"):
        NumericPreprocessor(
            PreprocessingConfig(outlier_factor=factor)
        )


def test_outlier_factor_must_not_be_boolean():
    with pytest.raises(ValueError, match="outlier_factor"):
        NumericPreprocessor(
            PreprocessingConfig(outlier_factor=True)
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("duplicate_rows", "invalid"),
        ("outliers", "invalid"),
    ],
)
def test_invalid_cleaning_method_is_rejected(field, value):
    with pytest.raises(ValueError):
        NumericPreprocessor(
            PreprocessingConfig(**{field: value})
        )


def test_cleaning_metadata_is_json_serializable():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 100.0]})

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            outliers="clip",
            duplicate_rows="keep",
        )
    )
    processor.fit(frame)

    metadata = processor.get_metadata()
    serialized = json.dumps(metadata)

    assert json.loads(serialized) == metadata
    assert metadata["outliers"] == "clip"
    assert metadata["duplicate_rows"] == "keep"
    assert metadata["n_outlier_values_fit"] == 1
    assert metadata["outlier_lower_bounds"] is not None
    assert metadata["outlier_upper_bounds"] is not None


def test_missing_values_are_imputed_before_scaling_with_outlier_clipping():
    frame = pd.DataFrame(
        {"x": [1.0, 2.0, np.nan, 4.0, 100.0]}
    )

    processor = NumericPreprocessor(
        PreprocessingConfig(
            method="none",
            missing_values="median",
            outliers="clip",
        )
    )
    result = processor.fit_transform(frame)

    assert np.isfinite(result).all()
    assert result[2, 0] == pytest.approx(3.0)
    assert result[4, 0] == pytest.approx(7.0)
