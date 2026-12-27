from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterator

import duckdb
import pandas as pd

from clinical.ingest import ingest_folder
from clinical.normalize import (
    adult_date,
    convert_hba1c,
    convert_lab,
    normalize_metformin_description,
    strict_date,
)


@dataclass
class RuleCounts:
    removed: dict[str, int] = field(default_factory=dict)
    flagged: dict[str, int] = field(default_factory=dict)


@dataclass
class CleanData:
    connection: duckdb.DuckDBPyConnection
    rows_read: dict[str, int]
    kept: dict[str, int]
    removed: dict[str, int]
    rules: dict[str, RuleCounts]
    rejections: list[dict[str, object]]

    def close(self) -> None:
        self.connection.close()


def _headers(connection: duckdb.DuckDBPyConnection, table: str) -> tuple[list[str], list[int]]:
    description = connection.execute(f'SELECT * FROM "{table}" LIMIT 0').description
    names = [item[0] for item in description]
    indexes = {name.lower(): index for index, name in enumerate(names)}
    return names, indexes


def _column(indexes: dict[str, int], candidates: tuple[str, ...]) -> int:
    for candidate in candidates:
        if candidate.lower() in indexes:
            return indexes[candidate.lower()]
    raise ValueError("required column not found")


def _rows(connection: duckdb.DuckDBPyConnection, table: str) -> Iterator[tuple]:
    cursor = connection.cursor()
    cursor.execute(f'SELECT * FROM "{table}"')
    while True:
        batch = cursor.fetchmany(20_000)
        if not batch:
            return
        yield from batch


def _add_removed(rules: dict[str, RuleCounts], filename: str, rule: str, count: int = 1) -> None:
    file_rules = rules.setdefault(filename, RuleCounts())
    file_rules.removed[rule] = file_rules.removed.get(rule, 0) + count


def _add_flagged(rules: dict[str, RuleCounts], filename: str, rule: str, count: int = 1) -> None:
    file_rules = rules.setdefault(filename, RuleCounts())
    file_rules.flagged[rule] = file_rules.flagged.get(rule, 0) + count


def _reject(
    rejections: list[dict[str, object]],
    filename: str,
    record_no: object,
    rule: str,
) -> None:
    rejections.append(
        {
            "file": filename,
            "record_no": record_no,
            "rule": rule,
            "action": "removed",
        }
    )


def clean_folder(data_folder: str | Path, reference_date: date | None = None) -> CleanData:
    folder = Path(data_folder)
    ingested = ingest_folder(folder)
    connection = ingested.connection
    today = reference_date or date.today()
    rejections = list(ingested.rejections)
    rules: dict[str, RuleCounts] = {}
    rows_read = {name: counts.rows_read for name, counts in ingested.counts.items()}
    removed = {name: 0 for name in ingested.counts}
    kept = {name: 0 for name in ingested.counts}

    connection.execute(
        "CREATE TABLE cleaned_patients "
        "(pid VARCHAR, birth_date VARCHAR, death_date VARCHAR, sex VARCHAR, adult_date VARCHAR)"
    )
    connection.execute(
        "CREATE TABLE cleaned_conditions "
        "(pid VARCHAR, code VARCHAR, date VARCHAR)"
    )
    connection.execute(
        "CREATE TABLE cleaned_medications "
        "(pid VARCHAR, rxnorm VARCHAR, drug VARCHAR, start_date VARCHAR, stop_date VARCHAR)"
    )
    connection.execute(
        "CREATE TABLE cleaned_observations "
        "(pid VARCHAR, loinc VARCHAR, value VARCHAR, unit VARCHAR, date VARCHAR)"
    )

    _, patient_indexes = _headers(connection, "patients")
    pid_index = _column(patient_indexes, ("ID", "Id"))
    birth_index = _column(patient_indexes, ("BIRTHDATE",))
    death_index = next(
        (patient_indexes[name.lower()] for name in ("DEATHDATE",) if name.lower() in patient_indexes),
        None,
    )
    sex_index = next(
        (patient_indexes[name.lower()] for name in ("GENDER",) if name.lower() in patient_indexes),
        None,
    )

    patient_rows: dict[str, list[tuple]] = defaultdict(list)
    for row in _rows(connection, "patients"):
        pid = str(row[pid_index]).strip() if row[pid_index] is not None else ""
        if pid:
            patient_rows[pid].append(row)

    valid_patients: dict[str, dict[str, str | None]] = {}
    rejected_patient_ids: set[str] = set()
    cleaned_patient_rows: list[tuple] = []
    cleaned_condition_rows: list[tuple] = []
    cleaned_medication_rows: list[tuple] = []
    cleaned_observation_rows: list[tuple] = []

    for pid, rows in patient_rows.items():
        signatures = {
            tuple(str(value) if value is not None else "" for value in row[1:])
            for row in rows
        }
        if len(signatures) > 1:
            rejected_patient_ids.add(pid)
            for row in rows:
                record_no = row[0]
                _add_removed(rules, "patients.csv", "duplicate_patient_id_with_different_data")
                _reject(rejections, "patients.csv", record_no, "duplicate_patient_id_with_different_data")
            removed["patients.csv"] += len(rows)
            continue

        row = rows[0]
        birth_text = str(row[birth_index]).strip() if row[birth_index] is not None else ""
        birth = strict_date(birth_text)
        if not birth:
            rejected_patient_ids.add(pid)
            for duplicate_row in rows:
                _add_removed(rules, "patients.csv", "missing_or_invalid_birth_date")
                _reject(rejections, "patients.csv", duplicate_row[0], "missing_or_invalid_birth_date")
            removed["patients.csv"] += len(rows)
            continue

        death_text = ""
        if death_index is not None and row[death_index] is not None:
            death_text = str(row[death_index]).strip()
        death = strict_date(death_text) if death_text else None
        sex = ""
        if sex_index is not None and row[sex_index] is not None:
            sex = str(row[sex_index]).strip()

        for duplicate_row in rows[1:]:
            _add_removed(rules, "patients.csv", "exact_duplicate_row")
            _reject(rejections, "patients.csv", duplicate_row[0], "exact_duplicate_row")
        removed["patients.csv"] += len(rows) - 1

        threshold = adult_date(birth)
        valid_patients[pid] = {
            "birth": birth.isoformat(),
            "death": death.isoformat() if death else "",
            "sex": sex,
            "adult": threshold.isoformat(),
        }
        cleaned_patient_rows.append(
            (pid, birth.isoformat(), death.isoformat() if death else "", sex, threshold.isoformat())
        )
        kept["patients.csv"] += 1

    _, condition_indexes = _headers(connection, "conditions")
    condition_pid = _column(condition_indexes, ("PATIENT",))
    condition_code = _column(condition_indexes, ("CODE",))
    condition_start = _column(condition_indexes, ("START",))
    condition_stop = next(
        (condition_indexes[name.lower()] for name in ("STOP",) if name.lower() in condition_indexes),
        None,
    )

    seen_condition_rows: set[tuple[str, ...]] = set()
    condition_removed = 0
    for row in _rows(connection, "conditions"):
        if len(row) <= max(condition_pid, condition_code, condition_start):
            raise RuntimeError("conditions.csv: ingested row is missing expected columns")
        signature = tuple(str(value) if value is not None else "" for value in row[1:])
        if signature in seen_condition_rows:
            _add_removed(rules, "conditions.csv", "exact_duplicate_row")
            _reject(rejections, "conditions.csv", row[0], "exact_duplicate_row")
            condition_removed += 1
            continue
        seen_condition_rows.add(signature)

        pid = str(row[condition_pid]).strip() if row[condition_pid] is not None else ""
        code = str(row[condition_code]).strip() if row[condition_code] is not None else ""
        start_text = str(row[condition_start]).strip() if row[condition_start] is not None else ""
        stop_text = ""
        if condition_stop is not None and row[condition_stop] is not None:
            stop_text = str(row[condition_stop]).strip()

        reason = None
        if not pid or not code or not start_text:
            reason = "blank_patient_code_or_start_date"
        elif pid not in valid_patients:
            reason = "unknown_patient"
        else:
            start = strict_date(start_text)
            stop = strict_date(stop_text) if stop_text else None
            if not start or (stop_text and not stop):
                reason = "missing_impossible_or_invalid_date"
            elif start.isoformat() < valid_patients[pid]["birth"]:
                reason = "date_before_birth"
            elif start > today:
                reason = "start_in_future"
            elif stop and stop < start:
                if stop_text:
                    _add_flagged(rules, "conditions.csv", "stop_before_start")
                stop = None
                stop_text = ""
            elif stop and stop.isoformat() < valid_patients[pid]["birth"]:
                reason = "date_before_birth"

        if reason:
            _add_removed(rules, "conditions.csv", reason)
            _reject(rejections, "conditions.csv", row[0], reason)
            condition_removed += 1
            continue

        if stop_text and stop_text and valid_patients[pid]["death"] and start.isoformat() > valid_patients[pid]["death"]:
            _add_flagged(rules, "conditions.csv", "record_after_death")
        elif valid_patients[pid]["death"] and start.isoformat() > valid_patients[pid]["death"]:
            _add_flagged(rules, "conditions.csv", "record_after_death")

        cleaned_condition_rows.append((pid, code, start.isoformat()))
        kept["conditions.csv"] += 1

    removed["conditions.csv"] = condition_removed

    _, medication_indexes = _headers(connection, "medications")
    med_pid = _column(medication_indexes, ("PATIENT",))
    med_code = _column(medication_indexes, ("CODE",))
    med_description = _column(medication_indexes, ("DESCRIPTION",))
    med_start = _column(medication_indexes, ("START",))
    med_stop = next(
        (medication_indexes[name.lower()] for name in ("STOP",) if name.lower() in medication_indexes),
        None,
    )

    seen_medication_rows: set[tuple[str, ...]] = set()
    medication_removed = 0
    for row in _rows(connection, "medications"):
        signature = tuple(str(value) if value is not None else "" for value in row[1:])
        if signature in seen_medication_rows:
            _add_removed(rules, "medications.csv", "exact_duplicate_row")
            _reject(rejections, "medications.csv", row[0], "exact_duplicate_row")
            medication_removed += 1
            continue
        seen_medication_rows.add(signature)

        pid = str(row[med_pid]).strip() if row[med_pid] is not None else ""
        code = str(row[med_code]).strip() if row[med_code] is not None else ""
        description = str(row[med_description]).strip() if row[med_description] is not None else ""
        start_text = str(row[med_start]).strip() if row[med_start] is not None else ""
        stop_text = ""
        if med_stop is not None and row[med_stop] is not None:
            stop_text = str(row[med_stop]).strip()

        reason = None
        if not pid or not code or not start_text:
            reason = "blank_patient_code_or_start_date"
        elif pid not in valid_patients:
            reason = "unknown_patient"
        else:
            start = strict_date(start_text)
            stop = strict_date(stop_text) if stop_text else None
            if not start or (stop_text and not stop):
                reason = "missing_impossible_or_invalid_date"
            elif start.isoformat() < valid_patients[pid]["birth"]:
                reason = "date_before_birth"
            elif start > today:
                reason = "start_in_future"
            elif stop and stop < start:
                _add_flagged(rules, "medications.csv", "stop_before_start")
                stop = None
                stop_text = ""
            elif stop and stop.isoformat() < valid_patients[pid]["birth"]:
                reason = "date_before_birth"

        if reason:
            _add_removed(rules, "medications.csv", reason)
            _reject(rejections, "medications.csv", row[0], reason)
            medication_removed += 1
            continue

        if valid_patients[pid]["death"] and start.isoformat() > valid_patients[pid]["death"]:
            _add_flagged(rules, "medications.csv", "record_after_death")

        drug, metformin = normalize_metformin_description(description)
        if not metformin:
            _add_flagged(rules, "medications.csv", "unmapped_drug_name")

        cleaned_medication_rows.append(
            (pid, code, drug, start.isoformat(), stop.isoformat() if stop else "")
        )
        kept["medications.csv"] += 1

    removed["medications.csv"] = medication_removed

    observations = pd.read_csv(
        folder / "observations.csv",
        dtype="string",
        keep_default_na=False,
        encoding="utf-8-sig",
    )

    duplicate_mask = observations.duplicated(keep="first")
    exact_duplicate_count = int(duplicate_mask.sum())
    for record_no in observations.index[duplicate_mask].tolist()[:1]:
        _reject(rejections, "observations.csv", int(record_no) + 2, "exact_duplicate_row")
    if exact_duplicate_count:
        _add_removed(rules, "observations.csv", "exact_duplicate_row", exact_duplicate_count)
    observations = observations.loc[~duplicate_mask].copy()

    pid_series = observations["PATIENT"].str.strip()
    code_series = observations["CODE"].str.strip()
    value_series = observations["VALUE"].str.strip()
    date_series = observations["DATE"].str.strip().str[:10]
    unit_series = observations["UNITS"].str.strip() if "UNITS" in observations else pd.Series("", index=observations.index)

    observation_removed = exact_duplicate_count
    remaining = pd.Series(True, index=observations.index)

    blank_mask = (
        pid_series.eq("")
        | code_series.eq("")
        | date_series.eq("")
        | value_series.eq("")
    ) & remaining
    blank_count = int(blank_mask.sum())
    if blank_count:
        _add_removed(rules, "observations.csv", "blank_patient_code_start_date_or_lab_value", blank_count)
        for record_no in observations.index[blank_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "blank_patient_code_start_date_or_lab_value")
    remaining &= ~blank_mask
    observation_removed += blank_count

    unknown_mask = ~pid_series.isin(valid_patients.keys()) & remaining
    unknown_count = int(unknown_mask.sum())
    if unknown_count:
        _add_removed(rules, "observations.csv", "unknown_patient", unknown_count)
        for record_no in observations.index[unknown_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "unknown_patient")
    remaining &= ~unknown_mask
    observation_removed += unknown_count

    date_valid_mask = date_series.str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False)
    parsed_dates = pd.to_datetime(
        date_series.where(date_valid_mask),
        format="%Y-%m-%d",
        errors="coerce",
    )
    invalid_date_mask = parsed_dates.isna() & remaining
    invalid_date_count = int(invalid_date_mask.sum())
    if invalid_date_count:
        _add_removed(rules, "observations.csv", "missing_impossible_or_invalid_date", invalid_date_count)
        for record_no in observations.index[invalid_date_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "missing_impossible_or_invalid_date")
    remaining &= ~invalid_date_mask
    observation_removed += invalid_date_count

    birth_series = pid_series.map(
        {pid: info["birth"] for pid, info in valid_patients.items()}
    )
    birth_before_mask = (
        (parsed_dates.dt.strftime("%Y-%m-%d") < birth_series)
        & remaining
    )
    birth_before_count = int(birth_before_mask.sum())
    if birth_before_count:
        _add_removed(rules, "observations.csv", "date_before_birth", birth_before_count)
        for record_no in observations.index[birth_before_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "date_before_birth")
    remaining &= ~birth_before_mask
    observation_removed += birth_before_count

    future_mask = (parsed_dates.dt.date > today) & remaining
    future_count = int(future_mask.sum())
    if future_count:
        _add_removed(rules, "observations.csv", "start_in_future", future_count)
        for record_no in observations.index[future_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "start_in_future")
    remaining &= ~future_mask
    observation_removed += future_count

    numeric = pd.to_numeric(value_series, errors="coerce")
    non_numeric_mask = numeric.isna() & remaining
    non_numeric_count = int(non_numeric_mask.sum())
    if non_numeric_count:
        _add_removed(rules, "observations.csv", "non_numeric_observation", non_numeric_count)
        for record_no in observations.index[non_numeric_mask].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "non_numeric_observation")
    remaining &= ~non_numeric_mask
    observation_removed += non_numeric_count

    hba1c_mask = code_series.eq("4548-4") & remaining
    unit_normalized = unit_series.str.lower().str.strip()
    hba1c_mmol = hba1c_mask & unit_normalized.eq("mmol/mol")
    hba1c_percent = hba1c_mask & unit_normalized.eq("%")
    hba1c_values = pd.Series(pd.NA, index=observations.index, dtype="Float64")
    hba1c_values.loc[hba1c_mmol] = numeric.loc[hba1c_mmol] * 0.09148 + 2.152
    hba1c_values.loc[hba1c_percent] = numeric.loc[hba1c_percent]
    hba1c_invalid = hba1c_mask & (
        hba1c_values.isna() | hba1c_values.lt(2) | hba1c_values.gt(20)
    )
    hba1c_invalid_count = int(hba1c_invalid.sum())
    if hba1c_invalid_count:
        _add_removed(rules, "observations.csv", "unknown_unit_or_hba1c_out_of_range", hba1c_invalid_count)
        for record_no in observations.index[hba1c_invalid].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "unknown_unit_or_hba1c_out_of_range")
    remaining &= ~hba1c_invalid
    observation_removed += hba1c_invalid_count

    canonical_units = (
        observations.loc[remaining]
        .groupby("CODE", dropna=False)["UNITS"]
        .agg(lambda series: series.value_counts().idxmax() if len(series.value_counts()) else "")
        .to_dict()
    ) if "UNITS" in observations else {}

    other_mask = ~code_series.eq("4548-4") & remaining
    clean_value = pd.Series(pd.NA, index=observations.index, dtype="object")
    clean_unit = pd.Series(pd.NA, index=observations.index, dtype="object")
    source = unit_series.str.strip()
    source_lower = unit_series.str.lower().str.strip()

    for code, canonical in canonical_units.items():
        code_mask = code_series.eq(code) & other_mask
        canonical_text = str(canonical).strip()
        exact = code_mask & source.eq(canonical_text)
        clean_value.loc[exact] = numeric.loc[exact]
        clean_unit.loc[exact] = canonical_text

        if code == "2339-0":
            mg_to_mmol = code_mask & source_lower.eq("mg/dl") & (canonical_text.lower() == "mmol/l")
            mmol_to_mg = code_mask & source_lower.eq("mmol/l") & (canonical_text.lower() == "mg/dl")
            clean_value.loc[mg_to_mmol] = numeric.loc[mg_to_mmol] / 18.0182
            clean_unit.loc[mg_to_mmol] = canonical_text
            clean_value.loc[mmol_to_mg] = numeric.loc[mmol_to_mg] * 18.0182
            clean_unit.loc[mmol_to_mg] = canonical_text

        if code == "10834-0":
            g_l = code_mask & source_lower.eq("g/l") & (canonical_text.lower() == "g/dl")
            g_dl = code_mask & source_lower.eq("g/dl") & (canonical_text.lower() == "g/l")
            clean_value.loc[g_l] = numeric.loc[g_l] / 10
            clean_unit.loc[g_l] = canonical_text
            clean_value.loc[g_dl] = numeric.loc[g_dl] * 10
            clean_unit.loc[g_dl] = canonical_text

        identity_pairs = (
            ("u/l", "[iu]/l"),
            ("k/ul", "10*3/ul"),
            ("ml/min", "ml/min/{1.73_m2}"),
        )
        for left, right in identity_pairs:
            identity = code_mask & (
                (source_lower.eq(left) & (canonical_text.lower() == right))
                | (source_lower.eq(right) & (canonical_text.lower() == left))
            )
            clean_value.loc[identity] = numeric.loc[identity]
            clean_unit.loc[identity] = canonical_text

    other_invalid = other_mask & clean_value.isna()
    other_invalid_count = int(other_invalid.sum())
    if other_invalid_count:
        _add_removed(rules, "observations.csv", "unknown_lab_unit_or_conversion", other_invalid_count)
        for record_no in observations.index[other_invalid].tolist()[:1]:
            _reject(rejections, "observations.csv", int(record_no) + 2, "unknown_lab_unit_or_conversion")
    remaining &= ~other_invalid
    observation_removed += other_invalid_count

    keep_observations = remaining
    kept_count = int(keep_observations.sum())
    final_value = hba1c_values.combine_first(clean_value)
    final_unit = pd.Series(index=observations.index, dtype="object")
    final_unit.loc[hba1c_mask & remaining] = "%"
    final_unit.loc[~code_series.eq("4548-4") & remaining] = clean_unit.loc[
        ~code_series.eq("4548-4") & remaining
    ]

    kept_frame = observations.loc[keep_observations].copy()
    kept_frame["clean_value_final"] = final_value.loc[keep_observations]
    kept_frame["clean_unit_final"] = final_unit.loc[keep_observations]
    death_map = pd.Series(
        {pid: info["death"] for pid, info in valid_patients.items() if info["death"]}
    )
    patient_deaths = kept_frame["PATIENT"].map(death_map)
    observation_death_flags = (
        patient_deaths.notna()
        & kept_frame["DATE"].str.strip().str[:10].gt(patient_deaths)
    ).sum()
    if observation_death_flags:
        _add_flagged(
            rules,
            "observations.csv",
            "record_after_death",
            int(observation_death_flags),
        )

    kept["observations.csv"] = kept_count
    removed["observations.csv"] = observation_removed

    if cleaned_patient_rows:
        connection.executemany(
            "INSERT INTO cleaned_patients VALUES (?, ?, ?, ?, ?)",
            cleaned_patient_rows,
        )
    if cleaned_condition_rows:
        connection.executemany(
            "INSERT INTO cleaned_conditions VALUES (?, ?, ?)",
            cleaned_condition_rows,
        )
    if cleaned_medication_rows:
        connection.executemany(
            "INSERT INTO cleaned_medications VALUES (?, ?, ?, ?, ?)",
            cleaned_medication_rows,
        )
    if kept_count:
        connection.register("cleaned_observation_frame", kept_frame)
        connection.execute(
            "INSERT INTO cleaned_observations "
            "SELECT CAST(PATIENT AS VARCHAR), CAST(CODE AS VARCHAR), "
            "CAST(clean_value_final AS VARCHAR), CAST(clean_unit_final AS VARCHAR), "
            "substr(CAST(DATE AS VARCHAR), 1, 10) "
            "FROM cleaned_observation_frame"
        )
        connection.unregister("cleaned_observation_frame")

    for filename in ingested.counts:
        if filename == "patients.csv":
            kept_count = kept[filename]
            removed_count = removed[filename]
        else:
            kept_count = kept[filename]
            removed_count = removed[filename]
        if rows_read[filename] != kept_count + removed_count:
            raise RuntimeError(f"{filename}: Step 3 row count balance failed")

    return CleanData(
        connection=connection,
        rows_read=rows_read,
        kept=kept,
        removed=removed,
        rules=rules,
        rejections=rejections,
    )
