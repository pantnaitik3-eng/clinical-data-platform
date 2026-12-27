import csv
from datetime import date

import duckdb

from clinical.normalize import adult_date
from clinical.leakscan import LeakDetectedError, run_leak_gate
from clinical.privacy import (
    load_or_create_key,
    pseudonymize,
    pseudonymize_clean_data,
    shift_safe_database,
    write_safe_database,
)
from clinical.validate import clean_folder


HEADERS = {
    "patients.csv": ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN", "GENDER", "ADDRESS"],
    "conditions.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "medications.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "observations.csv": ["DATE", "PATIENT", "CODE", "VALUE", "UNITS"],
}


def write_csv(folder, filename: str, rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS[filename])
        writer.writerows(rows)


def test_hmac_token_is_stable_and_blank_stays_blank() -> None:
    key = b"k" * 32
    assert pseudonymize("name", "Ada", key) == pseudonymize("name", "Ada", key)
    assert pseudonymize("name", "Ada", key) != pseudonymize("name", "Bob", key)
    assert pseudonymize("name", "", key) == ""


def test_safe_database_has_allowlist_and_no_raw_identifiers(tmp_path) -> None:
    write_csv(tmp_path, "patients.csv", [[
        "patient-a", "2000-01-01", "", "123-45-6789",
        "D123", "P456", "Ada", "Lovelace", "", "F", "1 Made Up Way",
    ]])
    write_csv(tmp_path, "conditions.csv", [[
        "2020-01-01", "", "patient-a", "44054006", "Diabetes",
    ]])
    write_csv(tmp_path, "medications.csv", [[
        "2020-01-02", "", "patient-a", "860975", "Metformin",
    ]])
    write_csv(tmp_path, "observations.csv", [[
        "2020-01-03", "patient-a", "4548-4", "5.7", "%",
    ]])

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    key = b"k" * 32
    privacy = pseudonymize_clean_data(clean, key)
    try:
        tables = privacy.connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='main'"
        ).fetchall()
        assert {row[0] for row in tables} == {
            "patients",
            "conditions",
            "medications",
            "observations",
        }
        patient = privacy.connection.execute(
            "SELECT * FROM patients"
        ).fetchone()
        assert patient is not None
        assert patient[0] != "patient-a"
        assert all(token != "123-45-6789" for token in patient[1:6])
        assert "Ada" not in repr(privacy.connection.execute(
            "SELECT * FROM patients"
        ).fetchall())

        safe_path = tmp_path / "safe.duckdb"
        write_safe_database(privacy, safe_path)
        disk = __import__("duckdb").connect(str(safe_path), read_only=True)
        try:
            disk_tables = disk.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='main'"
            ).fetchall()
            assert {row[0] for row in disk_tables} == {
                "patients",
                "conditions",
                "medications",
                "observations",
            }
        finally:
            disk.close()
    finally:
        privacy.close()
        clean.close()


def test_secret_key_created_once(tmp_path) -> None:
    key_one = load_or_create_key(tmp_path)
    key_two = load_or_create_key(tmp_path)
    assert key_one == key_two
    assert (tmp_path / ".secret_key").is_file()


def test_shift_on_vs_no_shift_preserves_adult_threshold(tmp_path) -> None:
    write_csv(tmp_path, "patients.csv", [[
        "patient-a", "2000-01-01", "", "123", "D123", "P456",
        "Ada", "Lovelace", "", "F", "1 Made Up Way",
    ]])
    write_csv(tmp_path, "conditions.csv", [["2020-01-01", "", "patient-a", "44054006", "Diabetes"]])
    write_csv(tmp_path, "medications.csv", [["2020-01-02", "", "patient-a", "860975", "Metformin"]])
    write_csv(tmp_path, "observations.csv", [["2020-01-03", "patient-a", "4548-4", "5.7", "%"]])

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    privacy = pseudonymize_clean_data(clean, b"k" * 32)
    try:
        unshifted_adult = privacy.connection.execute(
            "SELECT adult_date FROM patients"
        ).fetchone()[0]
        shift_safe_database(privacy)
        shifted_adult = privacy.connection.execute(
            "SELECT adult_date FROM patients"
        ).fetchone()[0]
        assert unshifted_adult != shifted_adult

        clean_no_shift = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
        privacy_no_shift = pseudonymize_clean_data(clean_no_shift, b"k" * 32)
        try:
            shift_safe_database(privacy_no_shift, no_shift=True)
            assert privacy_no_shift.connection.execute(
                "SELECT adult_date FROM patients"
            ).fetchone()[0] == unshifted_adult
        finally:
            privacy_no_shift.close()
            clean_no_shift.close()
    finally:
        privacy.close()
        clean.close()


def test_planted_name_triggers_leak_gate_and_removes_output(tmp_path) -> None:
    write_csv(tmp_path, "patients.csv", [[
        "patient-a", "2000-01-01", "", "123", "D123", "P456",
        "Ada", "Lovelace", "", "F", "1 Made Up Way",
    ]])
    write_csv(tmp_path, "conditions.csv", [["2020-01-01", "", "patient-a", "44054006", "Diabetes"]])
    write_csv(tmp_path, "medications.csv", [["2020-01-02", "", "patient-a", "860975", "Metformin"]])
    write_csv(tmp_path, "observations.csv", [["2020-01-03", "patient-a", "4548-4", "5.7", "%"]])

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    privacy = pseudonymize_clean_data(clean, b"k" * 32)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    output_file = out_dir / "report.txt"
    output_file.write_text("Ada", encoding="utf-8")
    safe_path = out_dir / "safe.duckdb"
    write_safe_database(privacy, safe_path)
    try:
        exported = duckdb.connect(str(safe_path))
        try:
            exported.execute("UPDATE observations SET loinc = 'Ada'")
        finally:
            exported.close()
        try:
            run_leak_gate(
                clean,
                privacy,
                output_dir=out_dir,
                text_paths=[output_file],
                database_paths=[safe_path],
                output_paths=[output_file, safe_path],
            )
            raise AssertionError("leak gate did not fail")
        except LeakDetectedError as error:
            message = str(error)
            assert "Ada" not in message
            assert "safe.duckdb:observations.loinc" in message
        assert not output_file.exists()
        assert not safe_path.exists()
    finally:
        privacy.close()
        clean.close()
