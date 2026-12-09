import csv

import pandas as pd
import pytest

from backend.routers.experiment_exports import (
    _cluster_column,
    _prepare_csv,
    _spreadsheet_safe,
    _stream_file,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (float("nan"), ""),
        ("", ""),
        ("normal text", "normal text"),
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("@formula", "'@formula"),
        ("+formula", "'+formula"),
        ("-formula", "'-formula"),
        ("\tformula", "'\tformula"),
        ("\nformula", "'\nformula"),
        (" -42", " -42"),
        ("+3.5", "+3.5"),
        ("-1e3", "-1e3"),
    ],
)
def test_spreadsheet_safe(value, expected):
    assert _spreadsheet_safe(value) == expected


def test_cluster_column_uses_default_name():
    assert _cluster_column(["age", "income"]) == "cluster"


def test_cluster_column_avoids_existing_cluster_name():
    assert _cluster_column(["age", "cluster"]) == "caas_cluster"


def test_cluster_column_avoids_existing_generated_names():
    assert (
        _cluster_column(
            ["cluster", "caas_cluster", "caas_cluster_2"]
        )
        == "caas_cluster_3"
    )


def test_prepare_csv_preserves_values_and_adds_cluster_labels(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "id,name,score\n001,Alice,10\n002,Bob,20\n",
        encoding="utf-8",
    )

    output = _prepare_csv(
        source,
        columns=["id", "name", "score"],
        expected_rows=2,
        labels=[0, 1],
    )

    try:
        content = output.read()
        assert content.startswith(b"\xef\xbb\xbf")

        import io

        text = content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))

        assert rows[0] == ["id", "name", "score", "cluster"]
        assert rows[1] == ["001", "Alice", "10", "0"]
        assert rows[2] == ["002", "Bob", "20", "1"]
    finally:
        output.close()


def test_prepare_csv_neutralizes_formula_injection(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "name\n=SUM(A1:A2)\nAlice\n",
        encoding="utf-8",
    )

    output = _prepare_csv(
        source,
        columns=["name"],
        expected_rows=2,
        labels=[0, 1],
    )

    try:
        text = output.read().decode("utf-8-sig")
        assert "'=SUM(A1:A2)" in text
    finally:
        output.close()


def test_prepare_csv_uses_safe_cluster_column_name(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "cluster,caas_cluster\nA,B\nC,D\n",
        encoding="utf-8",
    )

    output = _prepare_csv(
        source,
        columns=["cluster", "caas_cluster"],
        expected_rows=2,
        labels=[0, 1],
    )

    try:
        text = output.read().decode("utf-8-sig")
        assert "caas_cluster_2" in text.splitlines()[0]
    finally:
        output.close()


def test_prepare_csv_rejects_column_mismatch(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "wrong_name\nvalue\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="columns differ"):
        _prepare_csv(
            source,
            columns=["expected_name"],
            expected_rows=1,
            labels=[0],
        )


def test_prepare_csv_rejects_more_rows_than_expected(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "name\nAlice\nBob\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="more rows"):
        _prepare_csv(
            source,
            columns=["name"],
            expected_rows=1,
            labels=[0],
        )


def test_prepare_csv_rejects_fewer_rows_than_expected(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        "name\nAlice\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="row count differs"):
        _prepare_csv(
            source,
            columns=["name"],
            expected_rows=2,
            labels=[0, 1],
        )


def test_prepare_csv_rejects_malformed_csv(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text(
        'name,score\n"Alice,10\n',
        encoding="utf-8",
    )

    with pytest.raises((ValueError, pd.errors.ParserError)):
        _prepare_csv(
            source,
            columns=["name", "score"],
            expected_rows=1,
            labels=[0],
        )


def test_stream_file_returns_file_contents_and_closes_stream():
    import io

    stream = io.BytesIO(b"first chunksecond chunk")

    chunks = list(_stream_file(stream))

    assert b"".join(chunks) == b"first chunksecond chunk"
    assert stream.closed


def test_stream_file_closes_stream_when_generator_is_closed():
    import io

    stream = io.BytesIO(b"some content")
    generator = _stream_file(stream)

    next(generator)
    generator.close()

    assert stream.closed
