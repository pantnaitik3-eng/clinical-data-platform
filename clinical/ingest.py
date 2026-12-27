import csv
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb


EXPECTED_FILES = (
    "patients.csv",
    "conditions.csv",
    "medications.csv",
    "observations.csv",
)

REQUIRED_COLUMNS = {
    "patients.csv": ("ID", "BIRTHDATE"),
    "conditions.csv": ("START", "PATIENT", "CODE"),
    "medications.csv": ("START", "PATIENT", "CODE", "DESCRIPTION"),
    "observations.csv": ("DATE", "PATIENT", "CODE", "VALUE"),
}


@dataclass(frozen=True)
class FileCounts:
    rows_read: int
    kept: int
    removed: int


@dataclass
class IngestResult:
    connection: duckdb.DuckDBPyConnection
    counts: dict[str, FileCounts]
    rejections: list[dict[str, object]]


def _safe_table_name(filename: str) -> str:
    table_name = re.sub(r"[^a-zA-Z0-9_]", "_", Path(filename).stem)
    if table_name and table_name[0].isdigit():
        table_name = f"_{table_name}"
    return table_name


def _create_table(connection: duckdb.DuckDBPyConnection, table: str, columns: list[str]) -> None:
    if not columns:
        raise ValueError("CSV header is missing")
    definitions = ", ".join(
        f'"{column.replace(chr(34), chr(34) * 2)}" VARCHAR'
        for column in columns
    )
    connection.execute(f'CREATE TABLE "{table}" ("record_no" VARCHAR, {definitions})')


def ingest_folder(data_folder: str | Path) -> IngestResult:
    folder = Path(data_folder)
    missing_files = [name for name in EXPECTED_FILES if not (folder / name).is_file()]
    if missing_files:
        raise FileNotFoundError(f"Missing required files: {', '.join(missing_files)}")

    connection = duckdb.connect(database=":memory:")
    counts: dict[str, FileCounts] = {}
    rejections: list[dict[str, object]] = []

    try:
        for filename in EXPECTED_FILES:
            path = folder / filename
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle, strict=True)
                try:
                    columns = next(reader)
                except StopIteration:
                    raise ValueError(f"{filename}: CSV header is missing")
                except csv.Error as error:
                    raise ValueError(f"{filename}: malformed CSV header") from error

                column_names = {column.lower(): column for column in columns}
                missing_columns = [
                    required
                    for required in REQUIRED_COLUMNS[filename]
                    if required.lower() not in column_names
                ]
                if missing_columns:
                    raise ValueError(
                        f"{filename}: missing required columns: {', '.join(missing_columns)}"
                    )

                table = _safe_table_name(filename)
                _create_table(connection, table, columns)

                rows_read = 0
                removed = 0
                record_no = 0
                while True:
                    try:
                        row = next(reader)
                    except StopIteration:
                        break
                    except csv.Error:
                        record_no += 1
                        rows_read += 1
                        removed += 1
                        rejections.append(
                            {
                                "file": filename,
                                "record_no": record_no,
                                "rule": "malformed_csv",
                                "action": "removed",
                            }
                        )
                        continue

                    record_no += 1
                    rows_read += 1
                    if len(row) != len(columns):
                        removed += 1
                        rejections.append(
                            {
                                "file": filename,
                                "record_no": record_no,
                                "rule": "malformed_row_width",
                                "action": "removed",
                            }
                        )
                        continue

                connection.execute(
                    f'INSERT INTO "{table}" '
                    "SELECT CAST(row_number() OVER () AS VARCHAR), * "
                    "FROM read_csv(?, header=true, all_varchar=true, "
                    "store_rejects=true)",
                    [str(path)],
                )
                kept = connection.execute(
                    f'Select count(*) FROM "{table}"'
                ).fetchone()[0]
                if removed:
                    kept = max(0, kept - removed)
                if rows_read != kept + removed:
                    raise RuntimeError(f"{filename}: row count balance failed")
                counts[filename] = FileCounts(
                    rows_read=rows_read,
                    kept=kept,
                    removed=removed,
                )
    except Exception:
        connection.close()
        raise

    return IngestResult(connection=connection, counts=counts, rejections=rejections)
