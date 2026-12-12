
"""Unit tests for dataset router CSV and path helpers."""

import csv
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import Dataset, User
from backend.routers.datasets import (
    DatasetPreviewResponse,
    _inspect_csv,
    _preview_csv,
    _profile_column,
    _safe_dataset_path,
    get_dataset,
    list_datasets,
    preview_dataset,
    upload_dataset,
)
from configuration.settings import Settings


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        max_dataset_columns=3,
        max_dataset_rows=5,
    )


@pytest.mark.parametrize(
    ("values", "expected_type", "expected_min", "expected_max", "expected_mean"),
    [
        (["1", "2", "3"], "integer", 1.0, 3.0, 2.0),
        (["1.5", "2.5"], "float", 1.5, 2.5, 2.0),
        (["Alice", "Bob"], "text", None, None, None),
        (["", "  "], "empty", None, None, None),
        (["1", "invalid"], "text", None, None, None),
        (["1e999", "2"], "text", None, None, None),
    ],
)
def test_profile_column_infers_type_and_statistics(
    values,
    expected_type,
    expected_min,
    expected_max,
    expected_mean,
):
    result = _profile_column("value", values)

    assert result.inferred_type == expected_type
    assert result.minimum == expected_min
    assert result.maximum == expected_max
    assert result.mean == expected_mean


def test_profile_column_counts_missing_and_distinct_values():
    result = _profile_column("age", ["10", "", "  ", "20", "10"])

    assert result.non_missing_count == 3
    assert result.missing_count == 2
    assert result.distinct_count == 2


def test_profile_column_handles_signed_integer_values():
    result = _profile_column("value", ["-2", "+4"])

    assert result.inferred_type == "integer"
    assert result.minimum == -2
    assert result.maximum == 4
    assert result.mean == 1


def test_inspect_csv_accepts_valid_file(tmp_path, settings):
    path = tmp_path / "valid.csv"
    path.write_text(
        "age,income\n20,1000\n30,2000\n",
        encoding="utf-8",
    )

    row_count, columns = _inspect_csv(path, settings)

    assert row_count == 2
    assert columns == ["age", "income"]


def test_inspect_csv_accepts_utf8_bom(tmp_path, settings):
    path = tmp_path / "bom.csv"
    path.write_text(
        "\ufeffage,income\n20,1000\n30,2000\n",
        encoding="utf-8",
    )

    row_count, columns = _inspect_csv(path, settings)

    assert row_count == 2
    assert columns == ["age", "income"]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "header row"),
        ("age\n20\n30\n", "2 to 3 columns"),
        ("age,income,score,extra\n1,2,3,4\n5,6,7,8\n", "2 to 3 columns"),
        ("age,,income\n1,2,3\n4,5,6\n", "cannot be blank"),
        ("age, AGE\n1,2\n3,4\n", "must be unique"),
        ("age,income\n20\n30,2000\n", "incorrect column count"),
        ("age,income\n20,1000\n", "at least two data rows"),
        ("age,income\n20,1000\n30,2000\n40,3000\n50,4000\n60,5000\n70,6000\n",
         "exceeds the 5 row limit"),
    ],
)
def test_inspect_csv_rejects_invalid_content(
    tmp_path,
    settings,
    content,
    message,
):
    path = tmp_path / "invalid.csv"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        _inspect_csv(path, settings)


def test_inspect_csv_rejects_invalid_utf8(tmp_path, settings):
    path = tmp_path / "invalid_encoding.csv"
    path.write_bytes(b"age,income\n\xff,100\n20,200\n")

    with pytest.raises(ValueError, match="valid UTF-8 CSV"):
        _inspect_csv(path, settings)


def test_inspect_csv_rejects_malformed_csv(tmp_path, settings):
    path = tmp_path / "malformed.csv"
    path.write_text(
        'age,income\n20,"unterminated\n30,2000\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="valid UTF-8 CSV"):
        _inspect_csv(path, settings)


def test_safe_dataset_path_returns_path_inside_root(tmp_path):
    result = _safe_dataset_path(tmp_path, "user-123/data.csv")

    assert result == (tmp_path / "user-123/data.csv").resolve()


def test_safe_dataset_path_rejects_path_traversal(tmp_path):
    with pytest.raises(HTTPException) as error:
        _safe_dataset_path(tmp_path, "../outside.csv")

    assert error.value.status_code == 500
    assert error.value.detail == "Invalid dataset storage reference"



@pytest.fixture
def upload_db():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    with factory() as session:
        yield session

    engine.dispose()


@pytest.fixture
def upload_user(upload_db):
    user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
        display_name="Upload User",
        is_active=True,
    )
    upload_db.add(user)
    upload_db.commit()
    upload_db.refresh(user)
    return user


@pytest.fixture
def upload_settings(tmp_path):
    from configuration.settings import Settings

    return Settings(
        _env_file=None,
        upload_dir=tmp_path / "uploads",
        max_upload_size_mb=1,
        max_dataset_rows=100,
        max_dataset_columns=10,
    )


def make_upload(content: bytes, filename="customers.csv"):
    return UploadFile(
        filename=filename,
        file=BytesIO(content),
    )


def test_upload_dataset_persists_file_and_metadata(
    upload_db,
    upload_user,
    upload_settings,
):
    content = b"age,income\n20,1000\n30,2000\n"
    upload = make_upload(content)

    result = upload_dataset(
        file=upload,
        current_user=upload_user,
        db=upload_db,
        settings=upload_settings,
    )

    stored = upload_db.scalar(
        select(Dataset).where(Dataset.id == result.id)
    )
    destination = upload_settings.upload_dir / stored.storage_key

    assert stored is not None
    assert stored.owner_id == upload_user.id
    assert stored.original_filename == "customers.csv"
    assert stored.file_size_bytes == len(content)
    assert stored.sha256 == sha256(content).hexdigest()
    assert stored.row_count == 2
    assert stored.column_count == 2
    assert stored.column_names == ["age", "income"]
    assert destination.read_bytes() == content
    assert result.id == stored.id

    # The temporary upload file must not remain.
    assert list(destination.parent.glob(".upload-*.part")) == []


@pytest.mark.parametrize(
    "filename",
    [
        None,
        "",
        "customers.txt",
        ".csv",
        "customers.csv.exe",
        "x" * 256 + ".csv",
        "bad\nname.csv",
    ],
)
def test_upload_dataset_rejects_invalid_filename(
    upload_db,
    upload_user,
    upload_settings,
    filename,
):
    upload = make_upload(b"age,income\n20,1000\n30,2000\n", filename)

    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=upload,
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 415
    assert error.value.detail == "Upload a file with a .csv filename"


def test_upload_dataset_accepts_windows_path_filename(
    upload_db,
    upload_user,
    upload_settings,
):
    upload = make_upload(
        b"age,income\n20,1000\n30,2000\n",
        r"C:\fake\path\customers.csv",
    )

    result = upload_dataset(
        file=upload,
        current_user=upload_user,
        db=upload_db,
        settings=upload_settings,
    )

    assert result.original_filename == "customers.csv"


def test_upload_dataset_rejects_empty_file(
    upload_db,
    upload_user,
    upload_settings,
):
    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=make_upload(b""),
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 422
    assert error.value.detail == "CSV file is empty"
    assert list(upload_settings.upload_dir.rglob(".upload-*.part")) == []


def test_upload_dataset_rejects_nul_bytes(
    upload_db,
    upload_user,
    upload_settings,
):
    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=make_upload(b"age,income\n20,\x00\n30,2000\n"),
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 422
    assert error.value.detail == "CSV must contain UTF-8 text"
    assert list(upload_settings.upload_dir.rglob(".upload-*.part")) == []


def test_upload_dataset_rejects_upload_over_size_limit(
    upload_db,
    upload_user,
    upload_settings,
):
    content = b"a" * (upload_settings.max_upload_size_bytes + 1)

    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=make_upload(content),
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 413
    assert "upload limit" in error.value.detail
    assert list(upload_settings.upload_dir.rglob(".upload-*.part")) == []


def test_upload_dataset_rejects_invalid_csv(
    upload_db,
    upload_user,
    upload_settings,
):
    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=make_upload(b"age,income\n20\n30,2000\n"),
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 422
    assert "incorrect column count" in error.value.detail
    assert list(upload_settings.upload_dir.rglob(".upload-*.part")) == []


def test_upload_dataset_removes_saved_file_when_database_commit_fails(
    upload_db,
    upload_user,
    upload_settings,
    monkeypatch,
):
    def fail_commit():
        raise SQLAlchemyError("simulated database failure")

    monkeypatch.setattr(upload_db, "commit", fail_commit)

    with pytest.raises(HTTPException) as error:
        upload_dataset(
            file=make_upload(b"age,income\n20,1000\n30,2000\n"),
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert error.value.status_code == 500
    assert error.value.detail == "Could not save dataset metadata"
    assert list(upload_settings.upload_dir.rglob("*.csv")) == []
    assert list(upload_settings.upload_dir.rglob(".upload-*.part")) == []



def create_dataset(db, owner, *, filename="data.csv", storage_key=None):
    dataset = Dataset(
        owner_id=owner.id,
        original_filename=filename,
        storage_key=storage_key or f"{owner.id}/{uuid4()}.csv",
        sha256=sha256(filename.encode()).hexdigest(),
        file_size_bytes=100,
        row_count=2,
        column_count=2,
        column_names=["age", "income"],
    )
    db.add(dataset)
    db.commit()
    db.refresh(dataset)
    return dataset


def create_preview_dataset(
    db,
    owner,
    settings,
    *,
    content=(
        "age,income\n"
        "25,50000\n"
        "30,60000\n"
        "35,70000\n"
    ),
):
    storage_key = f"{owner.id}/{uuid4()}.csv"
    file_path = settings.upload_dir / storage_key

    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")

    dataset = Dataset(
        owner_id=owner.id,
        original_filename="preview.csv",
        storage_key=storage_key,
        sha256=sha256(content.encode("utf-8")).hexdigest(),
        file_size_bytes=len(content.encode("utf-8")),
        row_count=len(content.strip().splitlines()) - 1,
        column_count=2,
        column_names=["age", "income"],
    )

    db.add(dataset)
    db.commit()
    db.refresh(dataset)

    return dataset


def test_list_datasets_returns_empty_result(upload_db, upload_user):
    result = list_datasets(
        limit=100,
        offset=0,
        current_user=upload_user,
        db=upload_db,
    )

    assert result.items == []
    assert result.total == 0
    assert result.limit == 100
    assert result.offset == 0


def test_list_datasets_returns_only_owned_datasets(upload_db, upload_user):
    other_user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
        is_active=True,
    )
    upload_db.add(other_user)
    upload_db.commit()
    upload_db.refresh(other_user)

    owned = create_dataset(upload_db, upload_user)
    create_dataset(upload_db, other_user)

    result = list_datasets(
        limit=100,
        offset=0,
        current_user=upload_user,
        db=upload_db,
    )

    assert result.total == 1
    assert len(result.items) == 1
    assert result.items[0].id == owned.id


def test_list_datasets_applies_pagination(upload_db, upload_user):
    datasets = [
        create_dataset(upload_db, upload_user, filename=f"data-{index}.csv")
        for index in range(4)
    ]

    result = list_datasets(
        limit=2,
        offset=1,
        current_user=upload_user,
        db=upload_db,
    )

    assert result.total == 4
    assert len(result.items) == 2
    assert result.limit == 2
    assert result.offset == 1

    ordered = sorted(
        datasets,
        key=lambda item: (item.created_at, item.id),
        reverse=True,
    )
    assert [item.id for item in result.items] == [
        item.id for item in ordered[1:3]
    ]


def test_list_datasets_returns_metadata_without_storage_path(
    upload_db,
    upload_user,
):
    dataset = create_dataset(upload_db, upload_user)

    result = list_datasets(
        limit=100,
        offset=0,
        current_user=upload_user,
        db=upload_db,
    )

    item = result.items[0]
    assert item.id == dataset.id
    assert item.original_filename == dataset.original_filename
    assert item.sha256 == dataset.sha256
    assert item.column_names == ["age", "income"]
    assert not hasattr(item, "storage_key")


def test_get_dataset_returns_owned_dataset(upload_db, upload_user):
    dataset = create_dataset(upload_db, upload_user)

    result = get_dataset(
        dataset_id=dataset.id,
        current_user=upload_user,
        db=upload_db,
    )

    assert result.id == dataset.id
    assert result.owner_id == upload_user.id


def test_get_dataset_rejects_unknown_dataset(upload_db, upload_user):
    with pytest.raises(HTTPException) as error:
        get_dataset(
            dataset_id=uuid4(),
            current_user=upload_user,
            db=upload_db,
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Dataset not found"


def test_get_dataset_rejects_another_users_dataset(
    upload_db,
    upload_user,
):
    other_user = User(
        email=f"{uuid4().hex}@example.test",
        password_hash="test-hash",
        is_active=True,
    )
    upload_db.add(other_user)
    upload_db.commit()
    upload_db.refresh(other_user)

    dataset = create_dataset(upload_db, other_user)

    with pytest.raises(HTTPException) as error:
        get_dataset(
            dataset_id=dataset.id,
            current_user=upload_user,
            db=upload_db,
        )

    assert error.value.status_code == 404
    assert error.value.detail == "Dataset not found"




def test_preview_csv_returns_requested_rows_and_sample_count(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text(
        "age,income\n"
        "25,50000\n"
        "30,60000\n"
        "35,70000\n",
        encoding="utf-8",
    )

    rows, sample_count, columns, quality = _preview_csv(
        path,
        ["age", "income"],
        limit=2,
        total_rows=3,
    )

    assert rows == [
        {"age": "25", "income": "50000"},
        {"age": "30", "income": "60000"},
    ]
    assert sample_count == 3
    assert len(columns) == 2
    assert quality is not None


def test_preview_csv_converts_blank_cells_to_none(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text(
        "age,income\n"
        "25,\n"
        ",60000\n",
        encoding="utf-8",
    )

    rows, sample_count, _, _ = _preview_csv(
        path,
        ["age", "income"],
        limit=5,
        total_rows=2,
    )

    assert sample_count == 2
    assert rows == [
        {"age": "25", "income": None},
        {"age": None, "income": "60000"},
    ]


def test_preview_csv_rejects_mismatched_headers(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text(
        "age,salary\n"
        "25,50000\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Stored dataset columns do not match its metadata",
    ):
        _preview_csv(
            path,
            ["age", "income"],
            limit=5,
            total_rows=1,
        )


def test_preview_csv_rejects_invalid_row_width(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text(
        "age,income\n"
        "25,50000\n"
        "30,60000,extra\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Stored dataset contains an invalid CSV row",
    ):
        _preview_csv(
            path,
            ["age", "income"],
            limit=5,
            total_rows=2,
        )


def test_preview_csv_rejects_invalid_utf8(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_bytes(
        b"age,income\n"
        b"25,50000\n"
        b"\xff\xfe"
    )

    with pytest.raises(UnicodeDecodeError):
        _preview_csv(
            path,
            ["age", "income"],
            limit=5,
            total_rows=1,
        )


def test_preview_csv_truncates_long_cell_values(tmp_path):
    from backend.routers.datasets import PREVIEW_CELL_CHARS

    path = tmp_path / "customers.csv"
    long_value = "x" * (PREVIEW_CELL_CHARS + 50)

    path.write_text(
        f"name\n{long_value}\n",
        encoding="utf-8",
    )

    rows, _, _, _ = _preview_csv(
        path,
        ["name"],
        limit=5,
        total_rows=1,
    )

    assert len(rows[0]["name"]) == PREVIEW_CELL_CHARS


def test_preview_csv_skips_blank_rows(tmp_path):
    path = tmp_path / "customers.csv"
    path.write_text(
        "age,income\n"
        "25,50000\n"
        "\n"
        "30,60000\n",
        encoding="utf-8",
    )

    rows, sample_count, _, _ = _preview_csv(
        path,
        ["age", "income"],
        limit=5,
        total_rows=2,
    )

    assert sample_count == 2
    assert len(rows) == 2



def test_preview_dataset_returns_valid_response(
    upload_db,
    upload_user,
    upload_settings,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
    )

    result = preview_dataset(
        dataset_id=dataset.id,
        limit=5,
        current_user=upload_user,
        db=upload_db,
        settings=upload_settings,
    )

    assert isinstance(result, DatasetPreviewResponse)
    assert result.dataset_id == dataset.id
    assert result.total_rows == 3
    assert result.sampled_rows == 3
    assert result.preview_limit == 5
    assert result.rows == [
        {"age": "25", "income": "50000"},
        {"age": "30", "income": "60000"},
        {"age": "35", "income": "70000"},
    ]
    assert len(result.columns) == 2
    assert result.quality is not None


def test_preview_dataset_respects_preview_limit(
    upload_db,
    upload_user,
    upload_settings,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
    )

    result = preview_dataset(
        dataset_id=dataset.id,
        limit=1,
        current_user=upload_user,
        db=upload_db,
        settings=upload_settings,
    )

    assert result.preview_limit == 1
    assert result.sampled_rows == 3
    assert len(result.rows) == 1
    assert result.rows[0] == {
        "age": "25",
        "income": "50000",
    }



def test_preview_dataset_returns_404_when_file_is_missing(
    upload_db,
    upload_user,
    upload_settings,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
    )

    file_path = upload_settings.upload_dir / dataset.storage_key
    file_path.unlink()

    with pytest.raises(HTTPException) as exc_info:
        preview_dataset(
            dataset_id=dataset.id,
            limit=5,
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Dataset file unavailable"


def test_preview_dataset_returns_409_for_invalid_csv(
    upload_db,
    upload_user,
    upload_settings,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
        content="age,income\n25,50000,extra\n",
    )

    with pytest.raises(HTTPException) as exc_info:
        preview_dataset(
            dataset_id=dataset.id,
            limit=5,
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Stored dataset cannot be previewed"


def test_preview_dataset_returns_409_for_invalid_encoding(
    upload_db,
    upload_user,
    upload_settings,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
    )

    file_path = upload_settings.upload_dir / dataset.storage_key
    file_path.write_bytes(b"age,income\n25,50000\n\xff")

    with pytest.raises(HTTPException) as exc_info:
        preview_dataset(
            dataset_id=dataset.id,
            limit=5,
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Stored dataset cannot be previewed"


def test_preview_dataset_returns_503_for_storage_error(
    upload_db,
    upload_user,
    upload_settings,
    monkeypatch,
):
    dataset = create_preview_dataset(
        upload_db,
        upload_user,
        upload_settings,
    )

    def raise_storage_error(*args, **kwargs):
        raise OSError("Simulated storage failure")

    monkeypatch.setattr(
        "backend.routers.datasets._preview_csv",
        raise_storage_error,
    )

    with pytest.raises(HTTPException) as exc_info:
        preview_dataset(
            dataset_id=dataset.id,
            limit=5,
            current_user=upload_user,
            db=upload_db,
            settings=upload_settings,
        )

    assert exc_info.value.status_code == 503
    assert (
        exc_info.value.detail
        == "Dataset storage temporarily unavailable"
    )




def test_preview_csv_stops_at_profile_sample_limit(tmp_path):
    from backend.routers.datasets import PROFILE_SAMPLE_ROWS

    path = tmp_path / "large.csv"

    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["age", "income"])

        for index in range(PROFILE_SAMPLE_ROWS + 100):
            writer.writerow([20 + index, 50000 + index])

    rows, sample_count, columns, quality = _preview_csv(
        path,
        ["age", "income"],
        limit=5,
        total_rows=PROFILE_SAMPLE_ROWS + 100,
    )

    assert sample_count == PROFILE_SAMPLE_ROWS
    assert len(rows) == 5
    assert len(columns) == 2
    assert quality is not None


def test_inspect_csv_rejects_dataset_exceeding_row_limit(
    tmp_path,
    settings,
):
    path = tmp_path / "too_many_rows.csv"

    path.write_text(
        "age,income\n"
        "20,50000\n"
        "21,51000\n"
        "22,52000\n"
        "23,53000\n"
        "24,54000\n"
        "25,55000\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="CSV exceeds the 5 row limit",
    ):
        _inspect_csv(path, settings)



def test_inspect_csv_skips_blank_rows(tmp_path, settings):
    path = tmp_path / "blank_rows.csv"

    path.write_text(
        "age,income\n"
        "20,50000\n"
        "\n"
        "21,51000\n"
        "22,52000\n",
        encoding="utf-8",
    )

    row_count, columns = _inspect_csv(path, settings)

    assert row_count == 3
    assert columns == ["age", "income"]