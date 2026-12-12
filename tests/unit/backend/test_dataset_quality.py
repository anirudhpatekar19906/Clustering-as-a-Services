import pytest

from backend.dataset_quality import (
    _finite_float,
    _percentile,
    analyze_sample_quality,
)


def test_rejects_missing_or_duplicate_headers():
    with pytest.raises(ValueError, match="unique column names"):
        analyze_sample_quality([["1"]], [], total_rows=1)

    with pytest.raises(ValueError, match="unique column names"):
        analyze_sample_quality([["1", "2"]], ["age", "age"], total_rows=1)


def test_rejects_rows_with_wrong_number_of_columns():
    with pytest.raises(ValueError, match="rectangular rows"):
        analyze_sample_quality([["1"]], ["age", "income"], total_rows=1)


def test_rejects_total_rows_smaller_than_sample():
    with pytest.raises(ValueError, match="smaller than the sample"):
        analyze_sample_quality([["1"], ["2"]], ["age"], total_rows=1)


def test_percentile_interpolates_between_values():
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.25) == pytest.approx(1.75)
    assert _percentile([1.0, 2.0, 3.0, 4.0], 1.0) == 4.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12.5", 12.5),
        ("invalid", None),
        ("1e999", None),
        ("nan", None),
        ("inf", None),
        ("-inf", None),
    ],
)
def test_finite_float_conversion(value, expected):
    assert _finite_float(value) == expected


def test_detects_missing_cells_and_duplicate_rows():
    result = analyze_sample_quality(
        [
            ["Alice", "20"],
            ["Alice", "20"],
            ["Bob", ""],
        ],
        ["name", "age"],
        total_rows=5,
    )

    assert result["missing_cells"] == 1
    assert result["rows_with_missing"] == 1
    assert result["duplicate_rows"] == 1
    assert result["sampled_rows"] == 3
    assert result["sample_is_partial"] is True
    assert result["sample_scope"] == "first_rows"


def test_detects_numeric_text_mixed_and_empty_columns():
    result = analyze_sample_quality(
        [
            ["10", "Alice", "10", ""],
            ["20", "Bob", "unknown", ""],
            ["30", "Carol", "30", ""],
        ],
        ["numeric", "text", "mixed", "empty"],
        total_rows=None,
    )

    profiles = {column["name"]: column for column in result["columns"]}

    assert profiles["numeric"]["inferred_type"] == "numeric"
    assert profiles["text"]["inferred_type"] == "text"
    assert profiles["mixed"]["inferred_type"] == "mixed"
    assert profiles["mixed"]["invalid_numeric_count"] == 1
    assert profiles["empty"]["inferred_type"] == "empty"
    assert profiles["empty"]["missing_count"] == 3
    assert result["nonnumeric_columns"] == 2
    assert result["mixed_columns"] == 1
    assert result["sample_is_partial"] is False


def test_detects_constant_columns():
    result = analyze_sample_quality(
        [["A"], ["A"], ["A"]],
        ["category"],
        total_rows=3,
    )

    assert result["columns"][0]["is_constant"] is True
    assert result["constant_columns"] == 1


def test_detects_numeric_outliers_using_iqr():
    result = analyze_sample_quality(
        [["1"], ["2"], ["3"], ["100"]],
        ["score"],
        total_rows=4,
    )

    assert result["columns"][0]["potential_outlier_count"] == 1
    assert result["potential_outlier_cells"] == 1


def test_skips_outlier_detection_when_iqr_is_zero():
    result = analyze_sample_quality(
        [["1"], ["1"], ["1"], ["1"]],
        ["score"],
        total_rows=4,
    )

    assert result["columns"][0]["potential_outlier_count"] == 0


def test_skips_outlier_detection_for_fewer_than_four_values():
    result = analyze_sample_quality(
        [["1"], ["2"], ["100"]],
        ["score"],
        total_rows=3,
    )

    assert result["columns"][0]["potential_outlier_count"] == 0


def test_invalid_numeric_values_are_not_classified_as_numeric():
    result = analyze_sample_quality(
        [["nan"], ["inf"], ["invalid"]],
        ["score"],
        total_rows=3,
    )

    assert result["columns"][0]["inferred_type"] == "text"
    assert result["columns"][0]["invalid_numeric_count"] == 0


def test_generates_recommendations_for_detected_quality_issues():
    result = analyze_sample_quality(
        [
            ["1", "A", "same", ""],
            ["2", "B", "same", ""],
            ["3", "C", "same", ""],
            ["2", "B", "same", ""],
            ["100", "E", "same", ""],
        ],
        ["score", "category", "constant", "empty"],
        total_rows=5,
    )

    recommendations = " ".join(result["recommendations"])

    assert "missing values" in recommendations
    assert "duplicate records" in recommendations
    assert "numeric features" in recommendations
    assert "empty columns" in recommendations
    assert "constant columns" in recommendations
    assert "outliers" in recommendations


def test_recommends_reviewing_mixed_columns():
    result = analyze_sample_quality(
        [["1"], ["invalid"], ["3"]],
        ["score"],
        total_rows=3,
    )

    recommendations = " ".join(result["recommendations"])

    assert result["mixed_columns"] == 1
    assert "both numeric and text values" in recommendations


def test_recommends_when_no_fully_numeric_columns_exist():
    result = analyze_sample_quality(
        [["Alice"], ["Bob"]],
        ["name"],
        total_rows=2,
    )

    recommendations = " ".join(result["recommendations"])

    assert result["nonnumeric_columns"] == 1
    assert "No fully numeric columns" in recommendations


def test_returns_default_recommendation_when_no_issues_are_detected():
    result = analyze_sample_quality(
        [["10"], ["20"], ["30"], ["40"]],
        ["score"],
        total_rows=4,
    )

    assert result["recommendations"] == [
        (
            "No issues detected by these checks. "
            "Review feature relevance before clustering."
        )
    ]
