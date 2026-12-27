import csv
from datetime import date

from clinical.normalize import (
    convert_hba1c,
    derive_generic_drug_name,
    normalize_metformin_description,
    strict_date,
)
from clinical.validate import clean_folder


HEADERS = {
    "patients.csv": ["Id", "BIRTHDATE", "DEATHDATE", "GENDER", "SSN"],
    "conditions.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "medications.csv": ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
    "observations.csv": ["DATE", "PATIENT", "CODE", "VALUE", "UNITS"],
}


def write_csv(folder, filename: str, rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS[filename])
        writer.writerows(rows)


def make_valid_folder(folder) -> None:
    write_csv(folder, "patients.csv", [
        ["patient-a", "2000-01-01", "", "M", "000"],
        ["patient-b", "2000-01-01", "", "F", "001"],
    ])
    write_csv(folder, "conditions.csv", [
        ["2020-01-01", "", "patient-a", "44054006", "Diabetes"],
        ["2020-01-01", "", "patient-b", "44054006", "Diabetes"],
    ])
    write_csv(folder, "medications.csv", [
        ["2020-01-02", "", "patient-a", "860975", "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"],
        ["2020-01-02", "", "patient-b", "860975", "Metformin and glipizide"],
    ])
    write_csv(folder, "observations.csv", [
        ["2020-01-03", "patient-a", "4548-4", "53", "mmol/mol"],
        ["2020-01-03", "patient-b", "4548-4", "5.7", "%"],
    ])


def test_hba1c_conversion_and_rejection() -> None:
    assert abs(convert_hba1c("53", "mmol/mol") - 7.0) < 0.01
    assert convert_hba1c("53", "%") is None
    assert convert_hba1c("abc", "mmol/mol") is None


def test_invalid_date_is_rejected_by_strict_parser() -> None:
    assert strict_date("2023-02-30") is None
    assert strict_date("2023-02-28T12:30:00Z").isoformat() == "2023-02-28"


def test_combined_metformin_descriptions_count_as_metformin() -> None:
    assert normalize_metformin_description("Metformin and glipizide")[0] == "metformin"
    assert normalize_metformin_description("Metformin and glipizide")[1] is True


def test_generic_drug_name_removes_dose_form_and_keeps_combination() -> None:
    assert derive_generic_drug_name(
        "24 HR Donepezil hydrochloride 10 MG / Memantine hydrochloride 28 MG "
        "Extended Release Oral Capsule"
    ) == "donepezil hydrochloride / memantine hydrochloride"
    assert derive_generic_drug_name("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet") == "metformin hydrochloride"


def test_clean_folder_rejects_unknown_patient_and_duplicate_row(tmp_path) -> None:
    make_valid_folder(tmp_path)
    write_csv(tmp_path, "patients.csv", [["patient-a", "2000-01-01", "", "M", "000"]])
    write_csv(tmp_path, "conditions.csv", [
        ["2020-01-01", "", "unknown-patient", "44054006", "Diabetes"],
    ])
    write_csv(tmp_path, "medications.csv", [
        ["2020-01-02", "", "patient-a", "860975", "Metformin"],
        ["2020-01-02", "", "patient-a", "860975", "Metformin"],
    ])

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    try:
        assert clean.rules["medications.csv"].removed["exact_duplicate_row"] == 1
        assert clean.rules["conditions.csv"].removed["unknown_patient"] == 1
        assert clean.rows_read["medications.csv"] == clean.kept["medications.csv"] + clean.removed["medications.csv"]
    finally:
        clean.close()


def test_stop_before_start_is_flagged_and_not_removed(tmp_path) -> None:
    make_valid_folder(tmp_path)
    write_csv(tmp_path, "conditions.csv", [
        ["2020-05-01", "2020-01-01", "patient-a", "44054006", "Diabetes"],
    ])

    clean = clean_folder(tmp_path, reference_date=date(2026, 1, 1))
    try:
        assert clean.rules["conditions.csv"].flagged["stop_before_start"] == 1
        assert clean.kept["conditions.csv"] == 1
    finally:
        clean.close()
