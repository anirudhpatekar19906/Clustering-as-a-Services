
"""From-scratch numeric preprocessing for the clustering engine."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from numpy.typing import NDArray

ScaleMethod = Literal["none", "standardize", "minmax"]
MissingMethod = Literal["error", "median", "mean", "zero"]
DuplicateMethod = Literal["keep", "error"]
OutlierMethod = Literal["none", "clip", "error"]


@dataclass(frozen=True)
class PreprocessingConfig:
    """Configuration saved alongside a clustering experiment."""

    features: Sequence[str] | None = None
    method: ScaleMethod = "standardize"
    missing_values: MissingMethod = "median"
    duplicate_rows: DuplicateMethod = "keep"
    outliers: OutlierMethod = "none"
    outlier_factor: float = 1.5


@dataclass(frozen=True)
class PreprocessingResult:
    """Clustering-ready matrix plus reproducibility metadata."""

    values: NDArray[np.float64]
    feature_names: tuple[str, ...]
    means: tuple[float, ...] | None
    scales: tuple[float, ...] | None
    imputation_values: tuple[float, ...] | None
    minima: tuple[float, ...] | None
    method: ScaleMethod
    missing_values: MissingMethod


class NumericPreprocessor:
    """Learn numeric cleaning and scaling parameters from training data."""

    def __init__(self, config: PreprocessingConfig | None = None) -> None:
        self.config = config if config is not None else PreprocessingConfig()

        if self.config.method not in ("none", "standardize", "minmax"):
            raise ValueError("method must be 'none', 'standardize', or 'minmax'")
        if self.config.missing_values not in ("error", "median", "mean", "zero"):
            raise ValueError(
                "missing_values must be 'error', 'median', 'mean', or 'zero'"
            )
        if self.config.duplicate_rows not in ("keep", "error"):
            raise ValueError("duplicate_rows must be 'keep' or 'error'")
        if self.config.outliers not in ("none", "clip", "error"):
            raise ValueError("outliers must be 'none', 'clip', or 'error'")
        if (
            isinstance(self.config.outlier_factor, bool)
            or not isinstance(self.config.outlier_factor, (int, float))
            or not np.isfinite(self.config.outlier_factor)
            or self.config.outlier_factor <= 0
        ):
            raise ValueError("outlier_factor must be a finite positive number")

        self.feature_names_: tuple[str, ...] | None = None
        self.imputation_values_: NDArray[np.float64] | None = None
        self.offsets_: NDArray[np.float64] | None = None
        self.scales_: NDArray[np.float64] | None = None
        self.outlier_lower_bounds_: NDArray[np.float64] | None = None
        self.outlier_upper_bounds_: NDArray[np.float64] | None = None
        self.n_samples_fit_: int | None = None
        self.n_duplicate_rows_fit_: int | None = None
        self.n_outlier_values_fit_: int | None = None

    def _reset_fitted_state(self) -> None:
        """Clear all learned parameters before attempting a new fit."""
        self.feature_names_ = None
        self.imputation_values_ = None
        self.offsets_ = None
        self.scales_ = None
        self.outlier_lower_bounds_ = None
        self.outlier_upper_bounds_ = None
        self.n_samples_fit_ = None
        self.n_duplicate_rows_fit_ = None
        self.n_outlier_values_fit_ = None

    @staticmethod
    def _validate_frame(frame: pd.DataFrame, *, min_rows: int) -> None:
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("dataset must be a pandas DataFrame")
        if len(frame) < min_rows:
            raise ValueError(f"dataset must contain at least {min_rows} row(s)")
        if not frame.columns.is_unique:
            raise ValueError("dataset column names must be unique")
        if any(
            not isinstance(column, str) or not column.strip()
            for column in frame.columns
        ):
            raise ValueError("dataset columns must have nonempty string names")

    def _choose_features(self, frame: pd.DataFrame) -> tuple[str, ...]:
        if self.config.features is None:
            names = tuple(
                name
                for name in frame.columns
                if pd.api.types.is_numeric_dtype(frame[name])
                and not pd.api.types.is_bool_dtype(frame[name])
            )
        else:
            if isinstance(self.config.features, str):
                raise ValueError(
                    "features must be a sequence of feature names, not a string"
                )
            names = tuple(self.config.features)

        if not names or any(
            not isinstance(name, str) or not name.strip() for name in names
        ):
            raise ValueError("at least one valid numeric feature name is required")
        if len(names) != len(set(names)):
            raise ValueError("selected feature names must be unique")

        self._require_features(frame, names)
        return names

    @staticmethod
    def _require_features(frame: pd.DataFrame, names: tuple[str, ...]) -> None:
        missing = [name for name in names if name not in frame.columns]
        if missing:
            raise ValueError(f"feature columns not found: {missing}")

    @staticmethod
    def _numeric_matrix(
        frame: pd.DataFrame,
        names: tuple[str, ...],
    ) -> NDArray[np.float64]:
        columns = []

        for name in names:
            source = frame[name]

            if (
                pd.api.types.is_object_dtype(source)
                or pd.api.types.is_string_dtype(source)
            ):
                source = source.map(
                    lambda value: (value.strip() or np.nan)
                    if isinstance(value, str)
                    else value
                )

            converted = pd.to_numeric(source, errors="coerce")
            invalid = source.notna() & converted.isna()

            if bool(invalid.any()):
                raise ValueError(f"feature '{name}' contains non-numeric values")

            try:
                numeric = converted.to_numpy(
                    dtype=np.float64,
                    na_value=np.nan,
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"feature '{name}' cannot be converted to float"
                ) from exc

            if np.isinf(numeric).any():
                raise ValueError(
                    f"feature '{name}' contains infinity or an oversized value"
                )

            columns.append(numeric)

        return np.column_stack(columns)

    def _validate_duplicates(
        self,
        frame: pd.DataFrame,
        names: tuple[str, ...],
    ) -> int:
        """Detect duplicate selected-feature rows without silently dropping them."""
        duplicate_mask = frame.loc[:, list(names)].duplicated(keep="first")
        count = int(duplicate_mask.sum())

        if count and self.config.duplicate_rows == "error":
            raise ValueError(
                f"dataset contains {count} duplicate row(s) "
                "across the selected features"
            )

        return count

    def _learn_outlier_bounds(
        self,
        matrix: NDArray[np.float64],
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Learn per-feature Tukey IQR bounds from imputed values."""
        with np.errstate(over="ignore", invalid="ignore"):
            q1 = np.percentile(matrix, 25, axis=0)
            q3 = np.percentile(matrix, 75, axis=0)
            iqr = q3 - q1
            lower = q1 - self.config.outlier_factor * iqr
            upper = q3 + self.config.outlier_factor * iqr

        if not np.isfinite(lower).all() or not np.isfinite(upper).all():
            raise ValueError("outlier thresholds are not finite")

        return lower.astype(np.float64), upper.astype(np.float64)

    @staticmethod
    def _count_outliers(
        matrix: NDArray[np.float64],
        lower: NDArray[np.float64],
        upper: NDArray[np.float64],
    ) -> int:
        mask = (matrix < lower) | (matrix > upper)
        return int(mask.sum())

    def _handle_outliers(
        self,
        matrix: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        """Apply learned IQR bounds without changing the number of rows."""
        if (
            self.config.outliers == "none"
            or self.outlier_lower_bounds_ is None
            or self.outlier_upper_bounds_ is None
        ):
            return matrix.copy()

        count = self._count_outliers(
            matrix,
            self.outlier_lower_bounds_,
            self.outlier_upper_bounds_,
        )

        if count and self.config.outliers == "error":
            raise ValueError(f"dataset contains {count} outlier value(s)")

        if self.config.outliers == "clip":
            return np.clip(
                matrix,
                self.outlier_lower_bounds_,
                self.outlier_upper_bounds_,
            )

        return matrix.copy()

    def _calculate_imputation_values(
        self,
        matrix: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        """Calculate per-feature missing-value replacements."""
        if self.config.missing_values == "median":
            fills = np.nanmedian(matrix, axis=0)
        elif self.config.missing_values == "mean":
            fills = np.nanmean(matrix, axis=0)
        elif self.config.missing_values == "zero":
            fills = np.zeros(matrix.shape[1], dtype=np.float64)
        else:
            if np.isnan(matrix).any():
                raise ValueError("feature values contain missing data")
            fills = np.zeros(matrix.shape[1], dtype=np.float64)

        if not np.isfinite(fills).all():
            raise ValueError("imputation values are not finite")

        return fills.astype(np.float64, copy=True)

    @staticmethod
    def _apply_imputation(
        matrix: NDArray[np.float64],
        fills: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        """Replace missing values using learned per-feature values."""
        result = matrix.copy()
        rows, cols = np.where(np.isnan(result))
        result[rows, cols] = fills[cols]
        return result

    def fit(self, frame: pd.DataFrame) -> "NumericPreprocessor":
        """Learn duplicate, imputation, outlier, and scaling parameters."""
        self._reset_fitted_state()

        self._validate_frame(frame, min_rows=2)
        names = self._choose_features(frame)
        matrix = self._numeric_matrix(frame, names)

        duplicate_count = self._validate_duplicates(frame, names)

        if np.isnan(matrix).all(axis=0).any():
            raise ValueError("a selected feature contains only missing values")

        # 1. Learn and apply imputation before calculating outlier thresholds.
        fills = self._calculate_imputation_values(matrix)
        filled = self._apply_imputation(matrix, fills)

        # 2. Learn outlier thresholds from the imputed training matrix.
        lower: NDArray[np.float64] | None = None
        upper: NDArray[np.float64] | None = None
        outlier_count = 0

        if self.config.outliers != "none":
            lower, upper = self._learn_outlier_bounds(filled)
            outlier_count = self._count_outliers(filled, lower, upper)

            if outlier_count and self.config.outliers == "error":
                raise ValueError(
                    f"dataset contains {outlier_count} outlier value(s)"
                )

            if self.config.outliers == "clip":
                filled = np.clip(filled, lower, upper)

        # 3. Calculate scaling parameters after cleaning.
        with np.errstate(over="ignore", invalid="ignore"):
            if self.config.method == "standardize":
                offsets = filled.mean(axis=0)
                scales = filled.std(axis=0, ddof=0)
            elif self.config.method == "minmax":
                offsets = filled.min(axis=0)
                scales = filled.max(axis=0) - offsets
            else:
                offsets = np.zeros(filled.shape[1], dtype=np.float64)
                scales = np.ones(filled.shape[1], dtype=np.float64)

        if not np.isfinite(offsets).all() or not np.isfinite(scales).all():
            raise ValueError("scaling parameters are not finite")

        scales = np.where(scales == 0.0, 1.0, scales)

        self.feature_names_ = names
        self.imputation_values_ = fills
        self.offsets_ = offsets.astype(np.float64, copy=True)
        self.scales_ = scales.astype(np.float64, copy=True)
        self.outlier_lower_bounds_ = (
            None if lower is None else lower.copy()
        )
        self.outlier_upper_bounds_ = (
            None if upper is None else upper.copy()
        )
        self.n_samples_fit_ = len(frame)
        self.n_duplicate_rows_fit_ = duplicate_count
        self.n_outlier_values_fit_ = outlier_count

        return self

    def transform(self, frame: pd.DataFrame) -> NDArray[np.float64]:
        """Transform rows using only parameters learned during fit()."""
        if (
            self.feature_names_ is None
            or self.offsets_ is None
            or self.scales_ is None
            or self.imputation_values_ is None
        ):
            raise RuntimeError("call fit() before transform()")

        self._validate_frame(frame, min_rows=1)
        self._require_features(frame, self.feature_names_)

        duplicate_mask = frame.loc[:, list(self.feature_names_)].duplicated(
            keep="first"
        )
        duplicate_count = int(duplicate_mask.sum())

        if duplicate_count and self.config.duplicate_rows == "error":
            raise ValueError(
                f"dataset contains {duplicate_count} duplicate row(s) "
                "across the selected features"
            )

        matrix = self._numeric_matrix(frame, self.feature_names_)

        # Apply the same order used during fit: imputation, outliers, scaling.
        filled = self._apply_imputation(matrix, self.imputation_values_)
        cleaned = self._handle_outliers(filled)

        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            transformed = (cleaned - self.offsets_) / self.scales_

        if not np.isfinite(transformed).all():
            raise ValueError("preprocessing produced non-finite values")

        return transformed

    def fit_transform(self, frame: pd.DataFrame) -> NDArray[np.float64]:
        """Fit and transform training observations."""
        return self.fit(frame).transform(frame)

    def get_metadata(self) -> dict[str, object]:
        """Return JSON-serializable preprocessing metadata."""
        if (
            self.feature_names_ is None
            or self.imputation_values_ is None
            or self.offsets_ is None
            or self.scales_ is None
        ):
            raise RuntimeError("call fit() before get_metadata()")

        return {
            "features": list(self.feature_names_),
            "method": self.config.method,
            "missing_values": self.config.missing_values,
            "duplicate_rows": self.config.duplicate_rows,
            "outliers": self.config.outliers,
            "outlier_factor": float(self.config.outlier_factor),
            "imputation_values": self.imputation_values_.tolist(),
            "offsets": self.offsets_.tolist(),
            "scales": self.scales_.tolist(),
            "outlier_lower_bounds": (
                None
                if self.outlier_lower_bounds_ is None
                else self.outlier_lower_bounds_.tolist()
            ),
            "outlier_upper_bounds": (
                None
                if self.outlier_upper_bounds_ is None
                else self.outlier_upper_bounds_.tolist()
            ),
            "n_samples_fit": self.n_samples_fit_,
            "n_duplicate_rows_fit": self.n_duplicate_rows_fit_,
            "n_outlier_values_fit": self.n_outlier_values_fit_,
        }


def preprocess_dataset(
    dataset: pd.DataFrame,
    options: PreprocessingConfig | None = None,
) -> PreprocessingResult:
    """One-shot API compatible with the original project service layer."""
    processor = NumericPreprocessor(options)
    values = processor.fit_transform(dataset)

    assert processor.feature_names_ is not None
    assert processor.offsets_ is not None
    assert processor.scales_ is not None
    assert processor.imputation_values_ is not None

    method = processor.config.method

    return PreprocessingResult(
        values=values,
        feature_names=processor.feature_names_,
        means=(
            tuple(processor.offsets_.tolist())
            if method == "standardize"
            else None
        ),
        scales=(
            tuple(processor.scales_.tolist())
            if method != "none"
            else None
        ),
        imputation_values=(
            tuple(processor.imputation_values_.tolist())
            if processor.config.missing_values != "error"
            else None
        ),
        minima=(
            tuple(processor.offsets_.tolist())
            if method == "minmax"
            else None
        ),
        method=method,
        missing_values=processor.config.missing_values,
    )
