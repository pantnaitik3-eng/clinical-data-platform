from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd

from clinical.validate import CleanData
from clinical.privacy import PrivacyResult


@dataclass(frozen=True)
class LeakHit:
    table: str
    field: str
    source: str | None = None


def collect_raw_identifiers(clean: CleanData) -> set[str]:
    identifiers: set[str] = set()
    cursor = clean.connection.execute(
        "SELECT * FROM patients"
    )
    names = [item[0] for item in cursor.description]
    indexes = {name.lower(): index for index, name in enumerate(names)}

    for row in cursor.fetchall():
        for column in (
            "ID",
            "SSN",
            "DRIVERS",
            "PASSPORT",
            "FIRST",
            "LAST",
            "MAIDEN",
            "ADDRESS",
        ):
            index = indexes.get(column.lower())
            if index is None or row[index] is None:
                continue
            value = str(row[index]).strip()
            if value:
                identifiers.add(value)
    return identifiers


def scan_safe_database(
    privacy: PrivacyResult,
    raw_identifiers: set[str],
) -> list[LeakHit]:
    return _scan_database(privacy.connection, raw_identifiers)


def scan_safe_database_file(
    path: str | Path,
    raw_identifiers: set[str],
) -> list[LeakHit]:
    connection = duckdb.connect(str(path), read_only=True)
    try:
        return _scan_database(connection, raw_identifiers, source=Path(path).name)
    finally:
        connection.close()


def _scan_database(
    connection: duckdb.DuckDBPyConnection,
    raw_identifiers: set[str],
    source: str | None = None,
) -> list[LeakHit]:
    hits: list[LeakHit] = []
    if not raw_identifiers:
        return hits
    for table in ("patients", "conditions", "medications", "observations"):
        cursor = connection.execute(
            f'SELECT * FROM "{table}" LIMIT 0'
        )
        field_names = [item[0] for item in cursor.description]
        for field_name in field_names:
            values = connection.execute(
                f'SELECT DISTINCT CAST("{field_name}" AS VARCHAR) '
                f'FROM "{table}" '
                f'WHERE "{field_name}" IS NOT NULL'
            ).fetchall()
            distinct_values = {str(row[0]) for row in values}
            if distinct_values & raw_identifiers:
                hits.append(LeakHit(table=table, field=field_name, source=source))
    return hits


def scan_text_files(
    paths: list[Path],
    raw_identifiers: set[str],
) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if any(identifier in text for identifier in raw_identifiers):
            hits.append((path.name, "text"))
    return hits


def delete_pipeline_outputs(
    output_dir: str | Path,
    output_paths: list[str | Path] | None = None,
) -> None:
    if output_paths is not None:
        for output in output_paths:
            path = Path(output)
            if path.is_file():
                path.unlink()
        return

    directory = Path(output_dir)
    if not directory.exists():
        return
    for path in directory.iterdir():
        if path.is_file():
            path.unlink()


class LeakDetectedError(RuntimeError):
    pass


def run_leak_gate(
    clean: CleanData,
    privacy: PrivacyResult,
    output_dir: str | Path | None = None,
    text_paths: list[Path] | None = None,
    database_paths: list[Path] | None = None,
    output_paths: list[Path] | None = None,
) -> list[LeakHit]:
    try:
        identifiers = collect_raw_identifiers(clean)
        hits = scan_safe_database(privacy, identifiers)
        for path in database_paths or []:
            hits.extend(scan_safe_database_file(path, identifiers))
        file_hits = scan_text_files(text_paths or [], identifiers)
        if hits or file_hits:
            locations = [
                f"{hit.source + ':' if hit.source else ''}{hit.table}.{hit.field}"
                for hit in hits
            ] + [
                f"{path}:{field}"
                for path, field in file_hits
            ]
            raise LeakDetectedError("Leak gate failed: " + ", ".join(locations))
        return hits
    except Exception:
        if output_dir is not None:
            delete_pipeline_outputs(output_dir, output_paths)
        raise
