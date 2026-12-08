
"""Security and integrity tests for background clustering task helpers."""

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from backend.schemas.experiments import ExperimentCreateRequest
from backend.tasks import (
    _file_digest,
    _owned_storage_path,
    process_dataset_file,
)


def test_owned_storage_path_accepts_file_inside_upload_directory(tmp_path):
    """Allow access to an existing file inside the upload directory."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    dataset_file = upload_dir / "dataset.csv"
    dataset_file.write_text("age,income\n25,40000\n30,50000\n", encoding="utf-8")

    resolved = _owned_storage_path(upload_dir, "dataset.csv")

    assert resolved == dataset_file.resolve()
    assert resolved.is_file()


def test_owned_storage_path_rejects_directory_traversal(tmp_path):
    """Prevent storage keys from escaping the upload directory."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    outside_file = tmp_path / "outside.csv"
    outside_file.write_text("secret,data\n1,2\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid dataset storage location"):
        _owned_storage_path(upload_dir, "../outside.csv")


def test_owned_storage_path_rejects_missing_file(tmp_path):
    """Reject storage references that do not point to an existing file."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    with pytest.raises(FileNotFoundError, match="Dataset file is unavailable"):
        _owned_storage_path(upload_dir, "missing.csv")


def test_file_digest_returns_correct_size_and_sha256(tmp_path):
    """Verify file size and SHA-256 are calculated from actual bytes."""
    dataset_file = tmp_path / "dataset.csv"
    content = b"age,income\n25,40000\n30,50000\n"
    dataset_file.write_bytes(content)

    size, digest = _file_digest(dataset_file)

    assert size == len(content)
    assert digest == hashlib.sha256(content).hexdigest()


def test_process_dataset_file_rejects_modified_upload(tmp_path):
    """Reject a CSV whose content no longer matches registered metadata."""
    dataset_file = tmp_path / "dataset.csv"
    dataset_file.write_text(
        "age,income\n25,40000\n30,50000\n",
        encoding="utf-8",
    )

    actual_size, _ = _file_digest(dataset_file)

    request = ExperimentCreateRequest(
        dataset_id=uuid4(),
        n_clusters=2,
    )

    with pytest.raises(
        ValueError,
        match="Stored CSV differs from its registered upload",
    ):
        process_dataset_file(
            dataset_file,
            request,
            expected_columns=["age", "income"],
            expected_rows=2,
            expected_size=actual_size,
            expected_sha256="0" * 64,
        )


def test_process_dataset_file_rejects_more_clusters_than_rows(tmp_path):
    """Reject impossible cluster counts before running the ML pipeline."""
    dataset_file = tmp_path / "dataset.csv"
    content = b"age,income\n25,40000\n30,50000\n"
    dataset_file.write_bytes(content)

    request = ExperimentCreateRequest(
        dataset_id=uuid4(),
        n_clusters=3,
    )

    with pytest.raises(
        ValueError,
        match="Invalid cluster count for this dataset",
    ):
        process_dataset_file(
            dataset_file,
            request,
            expected_columns=["age", "income"],
            expected_rows=2,
            expected_size=len(content),
            expected_sha256=hashlib.sha256(content).hexdigest(),
        )
