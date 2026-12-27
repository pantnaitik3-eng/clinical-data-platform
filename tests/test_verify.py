import csv

from scripts.verify import verify


def write_csv(folder, filename: str, headers: list[str], rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def test_independent_pandas_verifier_counts_matching_fixture(tmp_path) -> None:
    patients = []
    conditions = []
    medications = []
    observations = []
    for index in range(12):
        pid = f"synthetic-{index}"
        patients.append([pid, "2000-01-01", ""])
        conditions.append(["2020-01-01", "", pid, "44054006"])
        medications.append(["2020-01-02", "", pid, "rx", "Metformin and another ingredient"])
        observations.append(["2020-01-03", pid, "4548-4", "5.8", "%"])

    write_csv(tmp_path, "patients.csv", ["Id", "BIRTHDATE", "DEATHDATE"], patients)
    write_csv(tmp_path, "conditions.csv", ["START", "STOP", "PATIENT", "CODE"], conditions)
    write_csv(
        tmp_path,
        "medications.csv",
        ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
        medications,
    )
    write_csv(
        tmp_path,
        "observations.csv",
        ["DATE", "PATIENT", "CODE", "VALUE", "UNITS"],
        observations,
    )

    assert verify(tmp_path) == 12
