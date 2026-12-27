import argparse
import time
from pathlib import Path

from clinical.ingest import ingest_folder
from clinical.leakscan import delete_pipeline_outputs, run_leak_gate
from clinical.privacy import (
    load_or_create_key,
    pseudonymize_clean_data,
    shift_safe_database,
    write_safe_database,
)
from clinical.query import count
from clinical.report import write_rejections_report, write_rule_counts_report
from clinical.validate import CleanData, clean_folder


def run_pipeline(
    data_folder: str | Path,
    output_dir: str | Path = "out",
    no_shift: bool = False,
) -> int:
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    safe_database = output_path / "safe.duckdb"
    rejections_report = output_path / "rejections.csv"
    rule_counts_report = output_path / "rule_counts.csv"
    outputs = [safe_database, rejections_report, rule_counts_report]
    for path in outputs:
        if path.exists():
            if not path.is_file():
                raise IsADirectoryError(path)
            path.unlink()

    ingested = None
    clean: CleanData | None = None
    privacy = None
    gate_passed = False
    timings: list[tuple[str, float]] = []
    started = time.perf_counter()
    try:
        stage = time.perf_counter()
        ingested = ingest_folder(data_folder)
        timings.append(("ingest", time.perf_counter() - stage))

        stage = time.perf_counter()
        clean = clean_folder(data_folder, ingested=ingested)
        timings.append(("validate_and_normalize", time.perf_counter() - stage))

        stage = time.perf_counter()
        key = load_or_create_key(Path(__file__).resolve().parent)
        privacy = pseudonymize_clean_data(clean, key)
        timings.append(("pseudonymize", time.perf_counter() - stage))

        stage = time.perf_counter()
        shift_safe_database(privacy, no_shift=no_shift)
        timings.append(("date_shift", time.perf_counter() - stage))

        stage = time.perf_counter()
        write_safe_database(privacy, safe_database)
        write_rejections_report(clean, rejections_report)
        write_rule_counts_report(clean, rule_counts_report)
        timings.append(("export_and_reports", time.perf_counter() - stage))

        stage = time.perf_counter()
        run_leak_gate(
            clean,
            privacy,
            output_dir=output_path,
            text_paths=[rejections_report, rule_counts_report],
            database_paths=[safe_database],
            output_paths=outputs,
        )
        gate_passed = True
        timings.append(("leak_gate", time.perf_counter() - stage))

        stage = time.perf_counter()
        result = count(
            privacy.connection,
            diagnosis="44054006",
            drug="metformin",
            lab="4548-4",
            op="gt",
            value="5.7",
            adult_at_drug_start=True,
            lab_after_drug_start=True,
        )
        timings.append(("query", time.perf_counter() - stage))
    except Exception:
        if not gate_passed:
            delete_pipeline_outputs(output_path, outputs)
        raise
    finally:
        if privacy is not None:
            privacy.close()
        if clean is not None:
            clean.close()
        elif ingested is not None:
            ingested.connection.close()

    timings.append(("total", time.perf_counter() - started))
    for stage_name, duration in timings:
        print(f"{stage_name}: {duration:.2f}s")
    print(f"Research answer: {result}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and query the safe clinical data store.")
    parser.add_argument("--data", required=True, type=Path, help="Folder containing the four source CSV files.")
    parser.add_argument("--out", default=Path("out"), type=Path, help="Output folder (default: out).")
    parser.add_argument("--no-shift", action="store_true", help="Disable date shifting for testing.")
    args = parser.parse_args()
    run_pipeline(args.data, args.out, no_shift=args.no_shift)


if __name__ == "__main__":
    main()
