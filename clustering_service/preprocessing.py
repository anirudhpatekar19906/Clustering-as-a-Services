"""Numeric and categorical preprocessing for the clustering engine."""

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
CategoricalMissingMethod = Literal["error", "most_frequent", "constant"]
ConstantFeatureMethod = Literal["keep", "drop", "error"]


@dataclass(frozen=True)
class PreprocessingConfig:
    """Configuration saved alongside a clustering experiment."""

    features: Sequence[str] | None = None
    method: ScaleMethod = "standardize"
    missing_values: MissingMethod = "median"
    duplicate_rows: DuplicateMethod = "keep"
    outliers: OutlierMethod = "none"
    outlier_factor: float = 1.5
    categorical_features: Sequence[str] | None = None
    categorical_missing: CategoricalMissingMethod = "most_frequent"
    categorical_missing_token: str = "__MISSING__"
    constant_features: ConstantFeatureMethod = "keep"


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
    """Learn cleaning, categorical encoding, and scaling from training data."""

    def __init__(self, config: PreprocessingConfig | None = None) -> None:
        self.config = config if config is not None else PreprocessingConfig()

        choices = (
            (self.config.method, ("none", "standardize", "minmax"), "method"),
            (
                self.config.missing_values,
                ("error", "median", "mean", "zero"),
                "missing_values",
            ),
            (self.config.duplicate_rows, ("keep", "error"), "duplicate_rows"),
            (self.config.outliers, ("none", "clip", "error"), "outliers"),
            (
                self.config.categorical_missing,
                ("error", "most_frequent", "constant"),
                "categorical_missing",
            ),
            (
                self.config.constant_features,
                ("keep", "drop", "error"),
                "constant_features",
            ),
        )

        for value, allowed, label in choices:
            if value not in allowed:
                raise ValueError(f"invalid {label}: {value!r}")

        factor = self.config.outlier_factor
        if (
            isinstance(factor, bool)
            or not isinstance(factor, (int, float))
            or not np.isfinite(factor)
            or factor <= 0
        ):
            raise ValueError("outlier_factor must be a finite positive number")

        if (
            not isinstance(self.config.categorical_missing_token, str)
            or not self.config.categorical_missing_token
        ):
            raise ValueError("categorical_missing_token must be a nonempty string")

        self._reset_fitted_state()

    def _reset_fitted_state(self) -> None:
        """Clear every learned parameter before a new fit."""
        self.feature_names_: tuple[str, ...] | None = None
        self.input_feature_names_: tuple[str, ...] | None = None
        self.numeric_feature_names_: tuple[str, ...] | None = None
        self.categorical_feature_names_: tuple[str, ...] | None = None

        self.imputation_values_: NDArray[np.float64] | None = None
        self.offsets_: NDArray[np.float64] | None = None
        self.scales_: NDArray[np.float64] | None = None

        self.outlier_lower_bounds_: NDArray[np.float64] | None = None
        self.outlier_upper_bounds_: NDArray[np.float64] | None = None

        self.category_vocabularies_: dict[str, tuple[str, ...]] | None = None
        self.category_display_: dict[str, dict[str, str]] | None = None
        self.categorical_fill_values_: dict[str, str] | None = None

        self.constant_feature_names_: tuple[str, ...] | None = None
        self.dropped_feature_names_: tuple[str, ...] | None = None

        self.n_samples_fit_: int | None = None
        self.n_duplicate_rows_fit_: int | None = None
        self.n_outlier_values_fit_: int | None = None
        self.n_missing_values_fit_: int | None = None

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

    @staticmethod
    def _validate_names(
        names: Sequence[str] | None,
        label: str,
    ) -> tuple[str, ...] | None:
        if names is None:
            return None

        if isinstance(names, str) or not isinstance(names, Sequence):
            raise ValueError(f"{label} must be a sequence of feature names")

        result = tuple(names)

        if any(not isinstance(name, str) or not name.strip() for name in result):
            raise ValueError(f"{label} must contain nonempty string names")

        if len(result) != len(set(result)):
            raise ValueError(f"{label} must contain unique names")

        return result

    def _choose_features(
        self,
        frame: pd.DataFrame,
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        selected = self._validate_names(self.config.features, "features")
        categorical = self._validate_names(
            self.config.categorical_features,
            "categorical_features",
        )

        if selected is None:
            if categorical is None:
                selected = tuple(
                    name
                    for name in frame.columns
                    if pd.api.types.is_numeric_dtype(frame[name])
                    and not pd.api.types.is_bool_dtype(frame[name])
                )
            else:
                numeric = tuple(
                    name
                    for name in frame.columns
                    if pd.api.types.is_numeric_dtype(frame[name])
                    and not pd.api.types.is_bool_dtype(frame[name])
                )
                selected = tuple(dict.fromkeys((*numeric, *categorical)))

        if not selected:
            raise ValueError("at least one valid numeric feature name is required")

        missing = [name for name in selected if name not in frame.columns]
        if missing:
            raise ValueError(f"feature columns not found: {missing}")

        if categorical is not None:
            if not set(categorical).issubset(selected):
                raise ValueError(
                    "categorical_features must be included in features"
                )
        else:
            # Backward compatibility: explicitly selected features are numeric.
            # Categorical encoding requires categorical_features to be specified.
            categorical = ()

        numeric = tuple(name for name in selected if name not in categorical)

        return selected, numeric, categorical

    @staticmethod
    def _numeric_matrix(
        frame: pd.DataFrame,
        names: tuple[str, ...],
    ) -> NDArray[np.float64]:
        if not names:
            return np.empty((len(frame), 0), dtype=np.float64)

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
                raise ValueError(
                    f"feature '{name}' contains non-numeric values"
                )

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

    @staticmethod
    def _category_key(value: object) -> tuple[str, str]:
        if isinstance(value, (bool, np.bool_)):
            normalized = str(bool(value))
            return f"bool:{normalized}", normalized

        if isinstance(value, (int, np.integer)):
            normalized = str(int(value))
            return f"int:{normalized}", normalized

        if isinstance(value, (float, np.floating)):
            if not np.isfinite(value):
                raise ValueError("categorical values must be finite")

            normalized = repr(float(value))
            return f"float:{normalized}", normalized

        if isinstance(value, pd.Timestamp):
            normalized = value.isoformat()
            return f"timestamp:{normalized}", normalized

        if isinstance(value, str):
            normalized = value.strip()

            if not normalized:
                raise ValueError(
                    "empty categorical strings are missing values"
                )

            return f"str:{normalized}", normalized

        raise ValueError(
            f"unsupported categorical value type: {type(value).__name__}"
        )

    def _categorical_values(
        self,
        frame: pd.DataFrame,
        names: tuple[str, ...],
    ) -> dict[str, list[str | None]]:
        result: dict[str, list[str | None]] = {}

        for name in names:
            values: list[str | None] = []

            for raw in frame[name].tolist():
                if pd.isna(raw) or (
                    isinstance(raw, str) and not raw.strip()
                ):
                    values.append(None)
                else:
                    values.append(self._category_key(raw)[0])

            result[name] = values

        return result

    @staticmethod
    def _calculate_imputation_values(
        matrix: NDArray[np.float64],
        method: MissingMethod,
    ) -> NDArray[np.float64]:
        if matrix.shape[1] == 0:
            return np.empty(0, dtype=np.float64)

        if np.isnan(matrix).all(axis=0).any():
            raise ValueError("a selected feature contains only missing values")

        if method == "error":
            if np.isnan(matrix).any():
                raise ValueError("feature values contain missing data")
            fills = np.zeros(matrix.shape[1], dtype=np.float64)
        elif method == "median":
            fills = np.nanmedian(matrix, axis=0)
        elif method == "mean":
            fills = np.nanmean(matrix, axis=0)
        else:
            fills = np.zeros(matrix.shape[1], dtype=np.float64)

        if not np.isfinite(fills).all():
            raise ValueError("imputation values are not finite")

        return fills.astype(np.float64, copy=True)

    @staticmethod
    def _apply_imputation(
        matrix: NDArray[np.float64],
        fills: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        result = matrix.copy()

        if result.size:
            rows, columns = np.where(np.isnan(result))
            result[rows, columns] = fills[columns]

        return result

    def _validate_duplicates(
        self,
        frame: pd.DataFrame,
        names: tuple[str, ...],
    ) -> int:
        count = int(
            frame.loc[:, list(names)].duplicated(keep="first").sum()
        )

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
        with np.errstate(over="ignore", invalid="ignore"):
            q1, q3 = np.percentile(matrix, [25, 75], axis=0)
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
        return int(((matrix < lower) | (matrix > upper)).sum())

    def _encode_categories(
        self,
        values: dict[str, list[str | None]],
        *,
        fit: bool,
        row_count: int,
    ) -> tuple[NDArray[np.float64], tuple[str, ...]]:
        assert self.categorical_feature_names_ is not None
        assert self.category_vocabularies_ is not None
        assert self.categorical_fill_values_ is not None
        assert self.category_display_ is not None

        columns: list[NDArray[np.float64]] = []
        output_names: list[str] = []

        for feature in self.categorical_feature_names_:
            feature_values = values[feature]

            if fit:
                present = [value for value in feature_values if value is not None]

                if (
                    self.config.categorical_missing == "error"
                    and len(present) != len(feature_values)
                ):
                    raise ValueError(
                        f"categorical feature '{feature}' contains missing values"
                    )

                if self.config.categorical_missing == "constant":
                    fill = self._category_key(
                        self.config.categorical_missing_token
                    )[0]
                elif present:
                    counts = pd.Series(present, dtype="object").value_counts()
                    most_frequent = counts[counts == counts.max()].index.tolist()
                    fill = sorted(most_frequent)[0]
                else:
                    raise ValueError(
                        f"categorical feature '{feature}' contains only missing values"
                    )

                self.categorical_fill_values_[feature] = fill
                feature_values = [
                    fill if value is None else value
                    for value in feature_values
                ]

                vocabulary = tuple(sorted(set(feature_values)))
                self.category_vocabularies_[feature] = vocabulary
                self.category_display_[feature] = {
                    value: value.split(":", 1)[-1]
                    for value in vocabulary
                }
            else:
                fill = self.categorical_fill_values_[feature]
                feature_values = [
                    fill if value is None else value
                    for value in feature_values
                ]

            vocabulary = self.category_vocabularies_[feature]

            for category in vocabulary:
                columns.append(
                    np.fromiter(
                        (
                            1.0 if value == category else 0.0
                            for value in feature_values
                        ),
                        dtype=np.float64,
                        count=len(feature_values),
                    )
                )
                output_names.append(
                    f"{feature}={self.category_display_[feature][category]}"
                )

        matrix = (
            np.column_stack(columns)
            if columns
            else np.empty((row_count, 0), dtype=np.float64)
        )

        return matrix, tuple(output_names)

    def fit(self, frame: pd.DataFrame) -> "NumericPreprocessor":
        """Learn duplicate, imputation, outlier, category, and scaling parameters."""
        self._reset_fitted_state()

        self._validate_frame(frame, min_rows=2)

        selected, numeric_names, categorical_names = self._choose_features(
            frame
        )

        self.input_feature_names_ = selected
        self.numeric_feature_names_ = numeric_names
        self.categorical_feature_names_ = categorical_names

        self.category_vocabularies_ = {}
        self.category_display_ = {}
        self.categorical_fill_values_ = {}

        duplicate_count = self._validate_duplicates(frame, selected)

        numeric = self._numeric_matrix(frame, numeric_names)
        missing_count = int(np.isnan(numeric).sum())

        fills = self._calculate_imputation_values(
            numeric,
            self.config.missing_values,
        )
        numeric = self._apply_imputation(numeric, fills)

        lower = None
        upper = None
        outlier_count = 0

        if self.config.outliers != "none" and numeric.shape[1]:
            lower, upper = self._learn_outlier_bounds(numeric)
            outlier_count = self._count_outliers(numeric, lower, upper)

            if outlier_count and self.config.outliers == "error":
                raise ValueError(
                    f"dataset contains {outlier_count} outlier value(s)"
                )

            if self.config.outliers == "clip":
                numeric = np.clip(numeric, lower, upper)

        categorical_values = self._categorical_values(
            frame,
            categorical_names,
        )
        categorical, categorical_names_out = self._encode_categories(
            categorical_values,
            fit=True,
            row_count=len(frame),
        )

        combined = np.column_stack((numeric, categorical))
        output_names = (*numeric_names, *categorical_names_out)

        if combined.shape[1] == 0:
            raise ValueError("no usable features were selected")

        constant_mask = np.ptp(combined, axis=0) == 0
        constant_names = tuple(
            name
            for name, is_constant in zip(output_names, constant_mask)
            if is_constant
        )

        if constant_names and self.config.constant_features == "error":
            raise ValueError(
                f"constant feature(s) detected: {list(constant_names)}"
            )

        if self.config.constant_features == "drop":
            dropped_names = constant_names
            keep_mask = ~constant_mask
        else:
            dropped_names = ()
            keep_mask = np.ones(combined.shape[1], dtype=bool)

        combined = combined[:, keep_mask]
        output_names = tuple(
            name
            for name, keep in zip(output_names, keep_mask)
            if keep
        )

        if combined.shape[1] == 0:
            raise ValueError("constant feature removal left no features")

        with np.errstate(over="ignore", invalid="ignore"):
            if self.config.method == "standardize":
                offsets = combined.mean(axis=0)
                scales = combined.std(axis=0)
            elif self.config.method == "minmax":
                offsets = combined.min(axis=0)
                scales = combined.max(axis=0) - offsets
            else:
                offsets = np.zeros(combined.shape[1])
                scales = np.ones(combined.shape[1])

        if not np.isfinite(offsets).all() or not np.isfinite(scales).all():
            raise ValueError("scaling parameters are not finite")

        scales = np.where(scales == 0, 1.0, scales)

        self.feature_names_ = tuple(output_names)
        self.imputation_values_ = fills
        self.offsets_ = offsets.astype(np.float64)
        self.scales_ = scales.astype(np.float64)

        self.outlier_lower_bounds_ = lower
        self.outlier_upper_bounds_ = upper

        self.constant_feature_names_ = constant_names
        self.dropped_feature_names_ = dropped_names

        self.n_samples_fit_ = len(frame)
        self.n_duplicate_rows_fit_ = duplicate_count
        self.n_outlier_values_fit_ = outlier_count
        self.n_missing_values_fit_ = missing_count

        return self

    def _build_matrix(self, frame: pd.DataFrame) -> NDArray[np.float64]:
        assert self.numeric_feature_names_ is not None
        assert self.categorical_feature_names_ is not None
        assert self.imputation_values_ is not None

        numeric = self._numeric_matrix(frame, self.numeric_feature_names_)
        numeric = self._apply_imputation(numeric, self.imputation_values_)

        if (
            self.outlier_lower_bounds_ is not None
            and self.outlier_upper_bounds_ is not None
        ):
            outlier_count = self._count_outliers(
                numeric,
                self.outlier_lower_bounds_,
                self.outlier_upper_bounds_,
            )

            if outlier_count and self.config.outliers == "error":
                raise ValueError(
                    f"dataset contains {outlier_count} outlier value(s)"
                )

            if self.config.outliers == "clip":
                numeric = np.clip(
                    numeric,
                    self.outlier_lower_bounds_,
                    self.outlier_upper_bounds_,
                )

        categorical_values = self._categorical_values(
            frame,
            self.categorical_feature_names_,
        )
        categorical, _ = self._encode_categories(
            categorical_values,
            fit=False,
            row_count=len(frame),
        )

        combined = np.column_stack((numeric, categorical))

        output_names = list(self.numeric_feature_names_)

        assert self.category_vocabularies_ is not None
        assert self.category_display_ is not None

        for feature in self.categorical_feature_names_:
            for category in self.category_vocabularies_[feature]:
                output_names.append(
                    f"{feature}={self.category_display_[feature][category]}"
                )

        if self.dropped_feature_names_:
            keep_indices = [
                index
                for index, name in enumerate(output_names)
                if name not in self.dropped_feature_names_
            ]
            combined = combined[:, keep_indices]

        return combined

    def transform(self, frame: pd.DataFrame) -> NDArray[np.float64]:
        """Transform rows using only parameters learned during fit()."""
        if (
            self.feature_names_ is None
            or self.input_feature_names_ is None
            or self.offsets_ is None
            or self.scales_ is None
            or self.imputation_values_ is None
        ):
            raise RuntimeError("call fit() before transform()")

        self._validate_frame(frame, min_rows=1)

        missing = [
            name
            for name in self.input_feature_names_
            if name not in frame.columns
        ]
        if missing:
            raise ValueError(f"feature columns not found: {missing}")

        self._validate_duplicates(frame, self.input_feature_names_)

        matrix = self._build_matrix(frame)

        with np.errstate(
            over="ignore",
            invalid="ignore",
            divide="ignore",
        ):
            transformed = (matrix - self.offsets_) / self.scales_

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
            "input_features": list(self.input_feature_names_ or ()),
            "numeric_features": list(self.numeric_feature_names_ or ()),
            "categorical_features": list(
                self.categorical_feature_names_ or ()
            ),
            "categorical_vocabularies": {
                name: list(values)
                for name, values in (self.category_vocabularies_ or {}).items()
            },
            "categorical_fill_values": dict(
                self.categorical_fill_values_ or {}
            ),
            "method": self.config.method,
            "missing_values": self.config.missing_values,
            "categorical_missing": self.config.categorical_missing,
            "constant_features": self.config.constant_features,
            "constant_feature_names": list(
                self.constant_feature_names_ or ()
            ),
            "dropped_feature_names": list(
                self.dropped_feature_names_ or ()
            ),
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
            "n_missing_values_fit": self.n_missing_values_fit_,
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