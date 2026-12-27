import csv
import os
import secrets
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from clinical.leakscan import run_leak_gate
from clinical.privacy import pseudonymize_clean_data, shift_safe_database
from clinical.query import count
from clinical.validate import clean_folder
from scripts.verify import verify


PATIENT_COLUMNS = [
    "Id",
    "BIRTHDATE",
    "DEATHDATE",
    "SSN",
    "DRIVERS",
    "PASSPORT",
    "FIRST",
    "LAST",
    "MAIDEN",
    "GENDER",
    "ADDRESS",
]
CONDITION_COLUMNS = ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"]
MEDICATION_COLUMNS = ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"]
OBSERVATION_COLUMNS = ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]


def write_csv(folder, filename: str, columns: list[str], rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def make_pipeline_fixture(folder, extra_nonmatching: int = 6) -> None:
    patients = []
    conditions = []
    medications = []
    observations = []

    qualifying_ids = [f"synthetic-{index}" for index in range(12)]
    qualifying_ids.extend(("birthday-edge", "converted-hba1c"))

    for pid in qualifying_ids:
        birth = "2000-01-01"
        start = "2020-01-02T00:00:00Z"
        value = "5.8"
        unit = "%"
        if pid == "birthday-edge":
            birth = "2002-01-02"
        if pid == "converted-hba1c":
            value = "53"
            unit = "mmol/mol"
        patients.append([pid, birth, "", f"ssn-{pid}", "", "", "Fake", "Person", "", "F", "1 Synthetic Road"])
        conditions.append(["2020-01-01", "", pid, "44054006", "Synthetic diagnosis"])
        medications.append([start, "", pid, "860975", "Metformin hydrochloride 500 MG Oral Tablet"])
        observations.append(["2020-01-03T00:00:00Z", pid, "4548-4", "HbA1c", value, unit, "laboratory"])

    edge_cases = [
        ("same-day-lab", "2000-01-01", "5.8", "%", "2020-01-02"),
        ("threshold-lab", "2000-01-01", "5.7", "%", "2020-01-03"),
        ("out-of-range", "2000-01-01", "53", "%", "2020-01-03"),
        ("impossible-date", "2000-01-01", "7.0", "%", "2023-02-30"),
    ]
    for pid, birth, value, unit, observation_date in edge_cases:
        patients.append([pid, birth, "", f"ssn-{pid}", "", "", "Fake", "Person", "", "F", "2 Synthetic Road"])
        conditions.append(["2020-01-01", "", pid, "44054006", "Synthetic diagnosis"])
        medications.append(["2020-01-02", "", pid, "860975", "Metformin hydrochloride 500 MG Oral Tablet"])
        observations.append([observation_date, pid, "4548-4", "HbA1c", value, unit, "laboratory"])

    for index in range(extra_nonmatching):
        pid = f"nonmatching-{index}"
        patients.append([pid, "2000-01-01", "", f"ssn-{pid}", "", "", "Fake", "Person", "", "F", "3 Synthetic Road"])

    observations.append(["2020-01-03T00:00:00Z", "synthetic-0", "4548-4", "HbA1c", "5.8", "%", "laboratory"])
    conditions.append(["2020-01-01", "", "unknown-synthetic", "44054006", "Synthetic diagnosis"])

    write_csv(folder, "patients.csv", PATIENT_COLUMNS, patients)
    write_csv(folder, "conditions.csv", CONDITION_COLUMNS, conditions)
    write_csv(folder, "medications.csv", MEDICATION_COLUMNS, medications)
    write_csv(folder, "observations.csv", OBSERVATION_COLUMNS, observations)


def research_count(connection) -> int:
    return count(
        connection,
        diagnosis="44054006",
        drug="metformin",
        lab="4548-4",
        op="gt",
        value="5.7",
        adult_at_drug_start=True,
        lab_after_drug_start=True,
    )


def test_pipeline_fixture_rules_crosscheck_and_shift_invariance(tmp_path) -> None:
    make_pipeline_fixture(tmp_path)
    assert verify(tmp_path, reference_date=date(2026, 1, 1)) == 14

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    try:
        assert clean.rules["observations.csv"].removed["unknown_unit_or_hba1c_out_of_range"] == 1
        assert clean.rules["observations.csv"].removed["missing_impossible_or_invalid_date"] == 1
        assert clean.rules["observations.csv"].removed["exact_duplicate_row"] == 1
        assert clean.rules["conditions.csv"].removed["unknown_patient"] == 1
        assert all(
            clean.rows_read[name] == clean.kept[name] + clean.removed[name]
            for name in clean.rows_read
        )

        privacy = pseudonymize_clean_data(clean, secrets.token_bytes(32))
        try:
            unshifted = research_count(privacy.connection)
            assert unshifted == 14
            shift_safe_database(privacy)
            run_leak_gate(clean, privacy)
            assert research_count(privacy.connection) == unshifted
        finally:
            privacy.close()
    finally:
        clean.close()


def test_pipeline_suppresses_count_when_complement_is_small(tmp_path) -> None:
    make_pipeline_fixture(tmp_path, extra_nonmatching=0)
    assert verify(tmp_path, reference_date=date(2026, 1, 1)) == 14

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    try:
        privacy = pseudonymize_clean_data(clean, secrets.token_bytes(32))
        try:
            assert privacy.connection.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 18
            with pytest.raises(ValueError, match="cannot be provided"):
                research_count(privacy.connection)
        finally:
            privacy.close()
    finally:
        clean.close()


def test_run_cli_end_to_end(tmp_path) -> None:
    make_pipeline_fixture(tmp_path)
    project_root = Path(__file__).resolve().parents[1]
    output_dir = tmp_path / "pipeline-output"
    environment = os.environ.copy()
    environment["PSEUDONYM_KEY"] = secrets.token_hex(32)

    completed = subprocess.run(
        [
            sys.executable,
            str(project_root / "run.py"),
            "--data",
            str(tmp_path),
            "--out",
            str(output_dir),
        ],
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Research answer: 14" in completed.stdout
    assert (output_dir / "safe.duckdb").is_file()
    assert (output_dir / "rejections.csv").is_file()
    assert (output_dir / "rule_counts.csv").is_file()


def test_bad_input_demo_runs_as_a_subprocess(tmp_path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    script = project_root / "scripts" / "demo_bad_inputs.py"
    completed = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "conditions.csv: missing_impossible_or_invalid_date=1" in completed.stdout
    assert "medications.csv: blank_patient_code_or_start_date=1" in completed.stdout
    assert "observations.csv: non_numeric_observation=1" in completed.stdout
    assert "Synthetic query refused: The requested count cannot be provided." in completed.stdout
