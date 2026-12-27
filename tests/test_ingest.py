import csv

import pytest

from clinical.ingest import ingest_folder


HEADERS = {
    "patients.csv": ["ID", "BIRTHDATE"],
    "conditions.csv": ["START", "PATIENT", "CODE"],
    "medications.csv": ["START", "PATIENT", "CODE", "DESCRIPTION"],
    "observations.csv": ["DATE", "PATIENT", "CODE", "VALUE"],
}


def write_csv(folder, filename: str, rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS[filename])
        writer.writerows(rows)


def make_valid_folder(folder) -> None:
    write_csv(folder, "patients.csv", [["patient-a", "1990-01-01"]])
    write_csv(folder, "conditions.csv", [["2020-01-01", "patient-a", "44054006"]])
    write_csv(folder, "medications.csv", [["2020-01-02", "patient-a", "860975", "Metformin"]])
    write_csv(folder, "observations.csv", [["2020-01-03", "patient-a", "4548-4", "5.7"]])


def test_ingests_all_files_as_text_and_balances_counts(tmp_path) -> None:
    make_valid_folder(tmp_path)
    result = ingest_folder(tmp_path)
    try:
        assert all(
            counts.rows_read == counts.kept + counts.removed
            for counts in result.counts.values()
        )
        assert all(counts.rows_read == 1 for counts in result.counts.values())
        assert result.rejections == []
        value = result.connection.execute(
            'SELECT typeof("VALUE") FROM observations'
        ).fetchone()
        assert value == ("VARCHAR",)
    finally:
        result.connection.close()


def test_malformed_row_is_removed_without_storing_values(tmp_path) -> None:
    make_valid_folder(tmp_path)
    (tmp_path / "observations.csv").write_text(
        "DATE,PATIENT,CODE,VALUE\n2020-01-03,patient-a,4548-4\n",
        encoding="utf-8",
    )

    result = ingest_folder(tmp_path)
    try:
        counts = result.counts["observations.csv"]
        assert counts.rows_read == 1
        assert counts.kept == 0
        assert counts.removed == 1
        rejection = result.rejections[0]
        assert rejection["file"] == "observations.csv"
        assert rejection["record_no"] == 1
        assert rejection["rule"] == "malformed_row_width"
        assert rejection["action"] == "removed"
        assert "patient-a" not in repr(result.rejections)
    finally:
        result.connection.close()


def test_missing_required_column_stops_clearly(tmp_path) -> None:
    make_valid_folder(tmp_path)
    (tmp_path / "observations.csv").write_text(
        "DATE,PATIENT,CODE\n2020-01-03,patient-a,4548-4\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"observations\.csv: missing required columns: VALUE"):
        ingest_folder(tmp_path)


def test_required_column_names_are_case_insensitive(tmp_path) -> None:
    make_valid_folder(tmp_path)
    (tmp_path / "patients.csv").write_text(
        "Id,BIRTHDATE\npatient-a,1990-01-01\n",
        encoding="utf-8",
    )

    result = ingest_folder(tmp_path)
    try:
        assert result.counts["patients.csv"].rows_read == 1
    finally:
        result.connection.close()


def test_missing_file_stops_clearly(tmp_path) -> None:
    with pytest.raises(FileNotFoundError, match="Missing required files: patients.csv"):
        ingest_folder(tmp_path)
