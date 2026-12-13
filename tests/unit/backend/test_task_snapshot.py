
"""Tests for verified dataset snapshots used by clustering workers."""

import hashlib
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest

from backend import tasks
from backend.schemas.experiments import ExperimentCreateRequest

CSV_CONTENT = (
    b"age,income\n"
    b"20,20000\n"
    b"22,22000\n"
    b"40,60000\n"
    b"42,62000\n"
)


def make_request():
    return ExperimentCreateRequest.model_validate(
        {
            "dataset_id": uuid4(),
            "n_clusters": 2,
            "features": ["age", "income"],
            "scaling": "standardize",
            "missing_values": "median",
            "init": "kmeans++",
            "max_iter": 100,
            "tolerance": 0.0001,
            "n_init": 2,
            "random_state": 42,
            "include_silhouette": True,
            "silhouette_sample_size": 4,
        }
    )


def make_result():
    class FakeResult:
        def to_dict(self, *, include_labels=False):
            assert include_labels is True
            return {
                "algorithm": "custom_kmeans",
                "model_version": "kmeans-v1",
                "n_samples": 4,
                "n_clusters": 2,
                "features": ["age", "income"],
                "centroids": [[21.0, 21000.0], [41.0, 61000.0]],
                "scaled_centroids": [[-1.0, -1.0], [1.0, 1.0]],
                "metrics": {
                    "sse": 0.1,
                    "cluster_sizes": {0: 2, 1: 2},
                    "silhouette_score": 0.8,
                    "n_samples": 4,
                    "n_clusters": 2,
                    "silhouette_sample_size": 4,
                    "silhouette_is_approximate": False,
                },
                "preprocessing_config": {
                    "features": ["age", "income"],
                    "method": "standardize",
                    "missing_values": "median",
                    "imputation_values": [21.0, 21000.0],
                    "offsets": [31.0, 41000.0],
                    "scales": [10.0, 20000.0],
                    "n_samples_fit": 4,
                },
                "algorithm_config": {
                    "n_clusters": 2,
                    "init": "kmeans++",
                    "max_iter": 100,
                    "tolerance": 0.0001,
                    "n_init": 2,
                    "random_state": 42,
                    "include_silhouette": True,
                    "silhouette_sample_size": 4,
                },
                "iterations": 5,
                "converged": True,
                "processing_time_ms": 12.0,
                "labels": [0, 0, 1, 1],
            }

    return FakeResult()


def test_parser_uses_verified_snapshot_if_source_changes(
    tmp_path,
    monkeypatch,
):
    """A source mutation after snapshot creation must not affect parsing."""
    path = tmp_path / "dataset.csv"
    path.write_bytes(CSV_CONTENT)

    original_read_csv = pd.read_csv
    observed = {}

    def mutate_source_then_parse(source, *args, **kwargs):
        # This runs after the worker has copied and verified the source.
        path.write_text(
            "age,income\n"
            "100,100000\n"
            "200,200000\n"
            "300,300000\n"
            "400,400000\n",
            encoding="utf-8",
        )
        frame = original_read_csv(source, *args, **kwargs)
        observed["frame"] = frame.copy()
        return frame

    def fake_run_clustering(frame, config):
        assert config.n_clusters == 2
        assert frame["age"].tolist() == [20, 22, 40, 42]
        assert frame["income"].tolist() == [
            20000,
            22000,
            60000,
            62000,
        ]
        return make_result()

    monkeypatch.setattr(tasks.pd, "read_csv", mutate_source_then_parse)
    monkeypatch.setattr(tasks, "run_clustering", fake_run_clustering)

    result = tasks.process_dataset_file(
        path,
        make_request(),
        expected_columns=["age", "income"],
        expected_rows=4,
        expected_size=len(CSV_CONTENT),
        expected_sha256=hashlib.sha256(CSV_CONTENT).hexdigest(),
    )

    assert result["algorithm"] == "custom_kmeans"
    assert observed["frame"]["age"].tolist() == [20, 22, 40, 42]
    assert path.read_bytes() != CSV_CONTENT


def test_process_dataset_file_rejects_registered_size_over_limit(
    tmp_path,
    monkeypatch,
):
    """Reject registered files larger than the configured upload limit."""
    path = tmp_path / "dataset.csv"
    path.write_bytes(CSV_CONTENT)

    class FakeSettings:
        max_upload_size_bytes = len(CSV_CONTENT) - 1

    monkeypatch.setattr(tasks, "get_settings", lambda: FakeSettings())

    with pytest.raises(
        ValueError,
        match="Stored CSV exceeds the configured upload limit",
    ):
        tasks.process_dataset_file(
            path,
            make_request(),
            expected_columns=["age", "income"],
            expected_rows=4,
            expected_size=len(CSV_CONTENT),
            expected_sha256=hashlib.sha256(CSV_CONTENT).hexdigest(),
        )


def test_process_dataset_file_rejects_file_growth_beyond_registered_size(
    tmp_path,
    monkeypatch,
):
    """Reject a file that grows beyond its registered size while being read."""
    path = tmp_path / "dataset.csv"
    path.write_bytes(CSV_CONTENT)

    class GrowingReader:
        def __init__(self, stream):
            self.stream = stream
            self.first_read = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def read(self, size=-1):
            chunk = self.stream.read(size)
            if self.first_read:
                self.first_read = False
                path.write_bytes(CSV_CONTENT + b"extra,data\n")
            return chunk

    original_open = Path.open

    def patched_open(self, *args, **kwargs):
        stream = original_open(self, *args, **kwargs)
        if self == path and args and args[0] == "rb":
            return GrowingReader(stream)
        return stream


    monkeypatch.setattr(Path, "open", patched_open)

    with pytest.raises(
        ValueError,
        match="Stored CSV differs from its registered upload",
    ):
        tasks.process_dataset_file(
            path,
            make_request(),
            expected_columns=["age", "income"],
            expected_rows=4,
            expected_size=len(CSV_CONTENT),
            expected_sha256=hashlib.sha256(CSV_CONTENT).hexdigest(),
        )
