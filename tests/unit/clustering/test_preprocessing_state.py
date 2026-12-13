
"""Regression tests for preprocessing fitted-state safety."""

import pandas as pd
import pytest

from clustering_service.preprocessing import (
    NumericPreprocessor,
    PreprocessingConfig,
)


def test_string_feature_argument_is_rejected():
    """A string must not be interpreted as individual feature characters."""
    frame = pd.DataFrame({"income": [100.0, 200.0, 300.0]})
    processor = NumericPreprocessor(
        PreprocessingConfig(features="income")
    )

    with pytest.raises(ValueError, match="sequence of feature names"):
        processor.fit(frame)


def test_failed_refit_clears_previous_fitted_state():
    """A failed refit must not leave parameters from the previous dataset."""
    processor = NumericPreprocessor(
        PreprocessingConfig(features=["income"])
    )
    valid_frame = pd.DataFrame({"income": [100.0, 200.0, 300.0]})
    invalid_frame = pd.DataFrame(
        {"income": ["100", "not-a-number", "300"]}
    )

    processor.fit(valid_frame)

    assert processor.feature_names_ == ("income",)
    assert processor.offsets_ is not None

    with pytest.raises(ValueError, match="non-numeric"):
        processor.fit(invalid_frame)

    assert processor.feature_names_ is None
    assert processor.imputation_values_ is None
    assert processor.offsets_ is None
    assert processor.scales_ is None
    assert processor.n_samples_fit_ is None

    with pytest.raises(RuntimeError, match="call fit"):
        processor.transform(valid_frame)

    with pytest.raises(RuntimeError, match="call fit"):
        processor.get_metadata()
