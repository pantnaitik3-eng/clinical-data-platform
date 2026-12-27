import csv
import secrets
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clinical.privacy import pseudonymize_clean_data
from clinical.query import REFUSAL_MESSAGE, count
from clinical.validate import clean_folder


PATIENT_COLUMNS = (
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
)


def write_csv(folder: Path, filename: str, columns: tuple[str, ...], rows: list[list[str]]) -> None:
    with (folder / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        write_csv(
            folder,
            "patients.csv",
            PATIENT_COLUMNS,
            [["synthetic-demo", "2000-01-01", "", "fake", "", "", "Demo", "Person", "", "F", "1 Example Road"]],
        )
        write_csv(
            folder,
            "conditions.csv",
            ("START", "STOP", "PATIENT", "CODE", "DESCRIPTION"),
            [
                ["2020-01-01", "", "synthetic-demo", "44054006", "Synthetic condition"],
                ["2023-02-30", "", "synthetic-demo", "44054006", "Synthetic condition"],
            ],
        )
        write_csv(
            folder,
            "medications.csv",
            ("START", "STOP", "PATIENT", "CODE", "DESCRIPTION"),
            [
                ["2020-01-02", "", "synthetic-demo", "860975", "Metformin 500 MG Oral Tablet"],
                ["", "", "synthetic-demo", "860975", "Metformin 500 MG Oral Tablet"],
            ],
        )
        write_csv(
            folder,
            "observations.csv",
            ("DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"),
            [["2020-01-03", "synthetic-demo", "4548-4", "HbA1c", "not-a-number", "%", "laboratory"]],
        )

        clean = clean_folder(folder)
        try:
            for filename, rules in sorted(clean.rules.items()):
                for rule, affected in sorted(rules.removed.items()):
                    print(f"{filename}: {rule}={affected}")
            privacy = pseudonymize_clean_data(clean, secrets.token_bytes(32))
            try:
                try:
                    count(
                        privacy.connection,
                        lab="4548-4",
                        op="gt",
                        value="5.7",
                    )
                except ValueError as error:
                    if str(error) != REFUSAL_MESSAGE:
                        raise
                    print(f"Synthetic query refused: {REFUSAL_MESSAGE}")
            finally:
                privacy.close()
        finally:
            clean.close()


if __name__ == "__main__":
    main()
