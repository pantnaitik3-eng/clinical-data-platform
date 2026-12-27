import csv
from pathlib import Path

from clinical.validate import CleanData


def write_rejections_report(
    clean: CleanData,
    output_path: str | Path,
) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=("file", "record_no", "rule", "action"),
        )
        writer.writeheader()
        writer.writerows(clean.rejections)


def write_rule_counts_report(
    clean: CleanData,
    output_path: str | Path,
) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=("file", "rule", "action", "count"),
        )
        writer.writeheader()
        for filename in sorted(clean.rows_read):
            for rule, value in (
                ("rows_read", clean.rows_read[filename]),
                ("kept", clean.kept[filename]),
                ("removed_total", clean.removed[filename]),
            ):
                writer.writerow(
                    {"file": filename, "rule": rule, "action": "summary", "count": value}
                )
            file_rules = clean.rules.get(filename)
            if file_rules is None:
                continue
            for action, counts in (
                ("removed", file_rules.removed),
                ("flagged", file_rules.flagged),
            ):
                for rule, value in sorted(counts.items()):
                    writer.writerow(
                        {"file": filename, "rule": rule, "action": action, "count": value}
                    )
