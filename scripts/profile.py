import argparse
import csv
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable


EXPECTED_FILES = (
    "patients.csv",
    "conditions.csv",
    "medications.csv",
    "observations.csv",
)


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return [], []
        return list(reader.fieldnames), list(reader)


def exact_duplicate_count(rows: Iterable[dict[str, str]]) -> int:
    row_counts = Counter(tuple(sorted(row.items())) for row in rows)
    return sum(count - 1 for count in row_counts.values() if count > 1)


def blank_counts(columns: Iterable[str], rows: Iterable[dict[str, str]]) -> dict[str, int]:
    return {
        column: sum(not (row.get(column) or "").strip() for row in rows)
        for column in columns
    }


def date_format(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return "YYYY-MM-DD"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.+", value):
        return "ISO timestamp"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ ].+", value):
        return "ISO timestamp"
    if not value:
        return "blank"
    return "other"


def find_column(columns: Iterable[str], candidates: Iterable[str]) -> str | None:
    names = {column.lower(): column for column in columns}
    for candidate in candidates:
        if candidate.lower() in names:
            return names[candidate.lower()]
    return None


def profile_file(path: Path) -> None:
    columns, rows = read_csv(path)
    print(f"{path.name}")
    print(f"  columns: {', '.join(columns) if columns else '(none)'}")
    print(f"  row_count: {len(rows)}")
    print(f"  exact_duplicate_rows: {exact_duplicate_count(rows)}")

    blanks = blank_counts(columns, rows)
    blank_text = ", ".join(f"{column}={blanks[column]}" for column in columns)
    print(f"  blanks: {blank_text if blank_text else '(none)'}")

    date_columns = [
        column
        for column in columns
        if column.lower() in {"date", "birthdate", "deathdate", "start", "stop", "datetime", "timestamp"}
        or column.lower().endswith(("date", "_date", "time", "_time"))
    ]
    if date_columns:
        for column in date_columns:
            formats = Counter(date_format(row.get(column, "")) for row in rows)
            print(
                f"  date_formats[{column}]: "
                + ", ".join(f"{name}={count}" for name, count in sorted(formats.items()))
            )
    else:
        print("  date_formats: (no date-like column found)")


def profile_observations(path: Path) -> None:
    columns, rows = read_csv(path)
    code_column = find_column(columns, ("code", "loinc"))
    unit_column = find_column(columns, ("unit", "units"))
    value_column = find_column(columns, ("value", "result"))

    if not code_column or not unit_column:
        print("  loinc_units: (required code/unit columns not found)")
        return

    units_by_code: dict[str, set[str]] = defaultdict(set)
    values_by_code: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        code = (row.get(code_column) or "").strip()
        unit = (row.get(unit_column) or "").strip()
        if code:
            units_by_code[code].add(unit if unit else "(blank)")
        if code == "4548-4" and value_column:
            raw_value = (row.get(value_column) or "").strip()
            try:
                values_by_code[code].append(float(raw_value))
            except ValueError:
                pass

    print("  units_per_loinc:")
    for code in sorted(units_by_code):
        units = ", ".join(sorted(units_by_code[code]))
        print(f"    {code}: {units}")
    if values_by_code["4548-4"]:
        values = values_by_code["4548-4"]
        print(f"  hba1c_4548-4: min={min(values):g}, max={max(values):g}")
    else:
        print("  hba1c_4548-4: (no numeric values found)")


def profile_metformin(path: Path) -> None:
    columns, rows = read_csv(path)
    description_column = find_column(columns, ("description", "drug", "name"))
    if not description_column:
        print("  metformin_descriptions: (description-like column not found)")
        return

    descriptions = sorted(
        {
            (row.get(description_column) or "").strip()
            for row in rows
            if "metformin" in (row.get(description_column) or "").lower()
        }
    )
    descriptions = [description for description in descriptions if description]
    print("  metformin_descriptions:")
    if descriptions:
        for description in descriptions:
            print(f"    {description}")
    else:
        print("    (none)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile clinical CSV files without printing patient values.")
    parser.add_argument("--data", required=True, type=Path, help="Folder containing the four CSV files")
    args = parser.parse_args()

    missing = [name for name in EXPECTED_FILES if not (args.data / name).is_file()]
    if missing:
        print("Missing expected files:")
        for name in missing:
            print(f"  {name}")
        raise SystemExit(2)

    for name in EXPECTED_FILES:
        profile_file(args.data / name)
        if name == "observations.csv":
            profile_observations(args.data / name)
        if name == "medications.csv":
            profile_metformin(args.data / name)


if __name__ == "__main__":
    main()
