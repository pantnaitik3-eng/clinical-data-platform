from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from clinical.ingest import IngestResult, ingest_folder
from clinical.normalize import (
    adult_date,
    derive_generic_drug_name,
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


def _rule(rules: dict[str, RuleCounts], filename: str) -> RuleCounts:
    return rules.setdefault(filename, RuleCounts())


def _count_removed(
    rules: dict[str, RuleCounts],
    filename: str,
    rule: str,
    count: int,
) -> None:
    file_rules = _rule(rules, filename)
    file_rules.removed[rule] = file_rules.removed.get(rule, 0) + count


def _count_flagged(
    rules: dict[str, RuleCounts],
    filename: str,
    rule: str,
    count: int,
) -> None:
    file_rules = _rule(rules, filename)
    file_rules.flagged[rule] = file_rules.flagged.get(rule, 0) + count


def _reject(rejections: list[dict[str, object]], filename: str, rule: str) -> None:
    rejections.append({"file": filename, "record_no": None, "rule": rule, "action": "removed"})


def _parsed_dates(series: pd.Series) -> pd.Series:
    text = series.astype("string").fillna("").str.strip().str[:10]
    valid = text.str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False)
    return pd.to_datetime(text.where(valid), format="%Y-%m-%d", errors="coerce")


def clean_folder(
    data_folder: str | Path,
    reference_date: date | None = None,
    ingested: IngestResult | None = None,
) -> CleanData:
    folder = Path(data_folder)
    if ingested is None:
        ingested = ingest_folder(folder)
    connection = ingested.connection
    today = reference_date or date.today()
    rejections = list(ingested.rejections)
    rules: dict[str, RuleCounts] = {}

    rows_read = {name: counts.rows_read for name, counts in ingested.counts.items()}
    kept = {name: 0 for name in ingested.counts}
    removed = {name: 0 for name in ingested.counts}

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

    patients = pd.read_csv(
        folder / "patients.csv",
        dtype="string",
        keep_default_na=False,
        encoding="utf-8-sig",
    )
    pid_column = "Id" if "Id" in patients.columns else "ID"
    patients["__pid"] = patients[pid_column].astype("string").str.strip()
    patients["__birth"] = _parsed_dates(patients["BIRTHDATE"])
    death_column = "DEATHDATE" if "DEATHDATE" in patients.columns else None
    sex_column = "GENDER" if "GENDER" in patients.columns else None
    if death_column:
        patients["__death"] = _parsed_dates(patients[death_column])
    else:
        patients["__death"] = pd.NaT

    exact_duplicate_mask = patients.duplicated(keep="first")
    exact_duplicate_count = int(exact_duplicate_mask.sum())
    if exact_duplicate_count:
        _count_removed(rules, "patients.csv", "exact_duplicate_row", exact_duplicate_count)
        _reject(rejections, "patients.csv", "exact_duplicate_row")
    patients = patients.loc[~exact_duplicate_mask].copy()

    conflicting_ids = set()
    for pid, group in patients.groupby("__pid", dropna=False):
        if pid and group.drop(columns=["__pid", "__birth", "__death"]).drop_duplicates().shape[0] > 1:
            conflicting_ids.add(str(pid))

    conflict_mask = patients["__pid"].isin(conflicting_ids)
    conflict_count = int(conflict_mask.sum())
    if conflict_count:
        _count_removed(rules, "patients.csv", "duplicate_patient_id_with_different_data", conflict_count)
        _reject(rejections, "patients.csv", "duplicate_patient_id_with_different_data")
    patients = patients.loc[~conflict_mask].copy()

    blank_pid_mask = patients["__pid"].eq("")
    blank_birth_mask = patients["__birth"].isna()
    invalid_patient_mask = blank_pid_mask | blank_birth_mask
    invalid_patient_count = int(invalid_patient_mask.sum())
    if invalid_patient_count:
        _count_removed(rules, "patients.csv", "missing_or_invalid_birth_date", invalid_patient_count)
        _reject(rejections, "patients.csv", "missing_or_invalid_birth_date")
    patients = patients.loc[~invalid_patient_mask].copy()

    cleaned_patients = patients.copy()
    cleaned_patients["__adult"] = cleaned_patients["__birth"].map(
        lambda value: adult_date(value).isoformat()
        if pd.notna(value)
        else ""
    )
    cleaned_patients["__sex"] = (
        cleaned_patients[sex_column].astype("string").fillna("").str.strip()
        if sex_column
        else ""
    )
    cleaned_patients["__birth_text"] = cleaned_patients["__birth"].dt.strftime("%Y-%m-%d")
    cleaned_patients["__death_text"] = cleaned_patients["__death"].dt.strftime("%Y-%m-%d").fillna("")

    patient_table = cleaned_patients[
        ["__pid", "__birth_text", "__death_text", "__sex", "__adult"]
    ].rename(columns={
        "__pid": "pid",
        "__birth_text": "birth_date",
        "__death_text": "death_date",
        "__sex": "sex",
        "__adult": "adult_date",
    })
    connection.register("patient_frame", patient_table)
    connection.execute(
        "INSERT INTO cleaned_patients "
        "SELECT pid, birth_date, death_date, sex, adult_date FROM patient_frame"
    )
    connection.unregister("patient_frame")

    valid_patients = set(cleaned_patients["__pid"].tolist())
    birth_map = dict(zip(cleaned_patients["__pid"], cleaned_patients["__birth"]))
    death_map = dict(zip(cleaned_patients["__pid"], cleaned_patients["__death"]))

    kept["patients.csv"] = len(cleaned_patients)
    removed["patients.csv"] = exact_duplicate_count + conflict_count + invalid_patient_count

    conditions = pd.read_csv(
        folder / "conditions.csv",
        dtype="string",
        keep_default_na=False,
        encoding="utf-8-sig",
    )
    condition_duplicate = conditions.duplicated(keep="first")
    condition_duplicate_count = int(condition_duplicate.sum())
    if condition_duplicate_count:
        _count_removed(rules, "conditions.csv", "exact_duplicate_row", condition_duplicate_count)
        _reject(rejections, "conditions.csv", "exact_duplicate_row")
    conditions = conditions.loc[~condition_duplicate].copy()

    conditions["__pid"] = conditions["PATIENT"].astype("string").str.strip()
    conditions["__code"] = conditions["CODE"].astype("string").str.strip()
    conditions["__start_raw"] = conditions["START"].astype("string").fillna("").str.strip()
    conditions["__stop_raw"] = (
        conditions["STOP"].astype("string").fillna("").str.strip()
        if "STOP" in conditions
        else ""
    )
    conditions["__start"] = _parsed_dates(conditions["__start_raw"])
    conditions["__stop"] = (
        _parsed_dates(conditions["__stop_raw"])
        if "STOP" in conditions
        else pd.NaT
    )
    remaining = pd.Series(True, index=conditions.index)

    blank_mask = (
        conditions["__pid"].eq("")
        | conditions["__code"].eq("")
        | conditions["__start_raw"].eq("")
    ) & remaining
    blank_count = int(blank_mask.sum())
    if blank_count:
        _count_removed(rules, "conditions.csv", "blank_patient_code_or_start_date", blank_count)
        _reject(rejections, "conditions.csv", "blank_patient_code_or_start_date")
    remaining &= ~blank_mask

    invalid_date_mask = (
        (
            conditions["__start_raw"].ne("")
            & conditions["__start"].isna()
        )
        | (
            conditions["__stop_raw"].ne("")
            & conditions["__stop"].isna()
        )
    ) & remaining
    invalid_date_count = int(invalid_date_mask.sum())
    if invalid_date_count:
        _count_removed(
            rules,
            "conditions.csv",
            "missing_impossible_or_invalid_date",
            invalid_date_count,
        )
        _reject(rejections, "conditions.csv", "missing_impossible_or_invalid_date")
    remaining &= ~invalid_date_mask

    unknown_mask = ~conditions["__pid"].isin(valid_patients) & remaining
    unknown_count = int(unknown_mask.sum())
    if unknown_count:
        _count_removed(rules, "conditions.csv", "unknown_patient", unknown_count)
        _reject(rejections, "conditions.csv", "unknown_patient")
    remaining &= ~unknown_mask

    birth_for_row = conditions["__pid"].map(birth_map)
    before_birth_mask = (
        conditions["__start"].notna()
        & birth_for_row.notna()
        & conditions["__start"].lt(birth_for_row)
    ) & remaining
    before_birth_count = int(before_birth_mask.sum())
    if before_birth_count:
        _count_removed(rules, "conditions.csv", "date_before_birth", before_birth_count)
        _reject(rejections, "conditions.csv", "date_before_birth")
    remaining &= ~before_birth_mask

    future_mask = conditions["__start"].dt.date.gt(today) & remaining
    future_count = int(future_mask.sum())
    if future_count:
        _count_removed(rules, "conditions.csv", "start_in_future", future_count)
        _reject(rejections, "conditions.csv", "start_in_future")
    remaining &= ~future_mask

    stop_before_mask = (
        conditions["__stop"].notna()
        & conditions["__start"].notna()
        & conditions["__stop"].lt(conditions["__start"])
        & remaining
    )
    stop_before_count = int(stop_before_mask.sum())
    if stop_before_count:
        _count_flagged(rules, "conditions.csv", "stop_before_start", stop_before_count)
    remaining &= ~stop_before_mask
    conditions.loc[stop_before_mask, "__stop"] = pd.NaT
    remaining.loc[stop_before_mask] = True

    death_for_row = conditions["__pid"].map(death_map)
    after_death_mask = (
        death_for_row.notna()
        & conditions["__start"].gt(death_for_row)
        & remaining
    )
    after_death_count = int(after_death_mask.sum())
    if after_death_count:
        _count_flagged(rules, "conditions.csv", "record_after_death", after_death_count)

    kept_condition_mask = remaining
    kept_condition_count = int(kept_condition_mask.sum())
    conditions_kept = conditions.loc[kept_condition_mask].copy()
    condition_table = pd.DataFrame({
        "pid": conditions_kept["__pid"],
        "code": conditions_kept["__code"],
        "date": conditions_kept["__start"].dt.strftime("%Y-%m-%d"),
    })
    connection.register("condition_frame", condition_table)
    connection.execute(
        "INSERT INTO cleaned_conditions SELECT pid, code, date FROM condition_frame"
    )
    connection.unregister("condition_frame")

    removed_condition_count = (
        condition_duplicate_count
        + blank_count
        + invalid_date_count
        + unknown_count
        + before_birth_count
        + future_count
    )
    kept["conditions.csv"] = kept_condition_count
    removed["conditions.csv"] = removed_condition_count

    medications = pd.read_csv(
        folder / "medications.csv",
        dtype="string",
        keep_default_na=False,
        encoding="utf-8-sig",
    )
    medication_duplicate = medications.duplicated(keep="first")
    medication_duplicate_count = int(medication_duplicate.sum())
    if medication_duplicate_count:
        _count_removed(rules, "medications.csv", "exact_duplicate_row", medication_duplicate_count)
        _reject(rejections, "medications.csv", "exact_duplicate_row")
    medications = medications.loc[~medication_duplicate].copy()

    medications["__pid"] = medications["PATIENT"].astype("string").str.strip()
    medications["__code"] = medications["CODE"].astype("string").str.strip()
    medications["__description"] = medications["DESCRIPTION"].astype("string").str.strip()
    medications["__start_raw"] = medications["START"].astype("string").fillna("").str.strip()
    medications["__stop_raw"] = (
        medications["STOP"].astype("string").fillna("").str.strip()
        if "STOP" in medications
        else ""
    )
    medications["__start"] = _parsed_dates(medications["__start_raw"])
    medications["__stop"] = (
        _parsed_dates(medications["__stop_raw"])
        if "STOP" in medications
        else pd.NaT
    )
    remaining = pd.Series(True, index=medications.index)

    blank_mask = (
        medications["__pid"].eq("")
        | medications["__code"].eq("")
        | medications["__start_raw"].eq("")
    ) & remaining
    blank_count = int(blank_mask.sum())
    if blank_count:
        _count_removed(rules, "medications.csv", "blank_patient_code_or_start_date", blank_count)
        _reject(rejections, "medications.csv", "blank_patient_code_or_start_date")
    remaining &= ~blank_mask

    invalid_date_mask = (
        (
            medications["__start_raw"].ne("")
            & medications["__start"].isna()
        )
        | (
            medications["__stop_raw"].ne("")
            & medications["__stop"].isna()
        )
    ) & remaining
    invalid_date_count = int(invalid_date_mask.sum())
    if invalid_date_count:
        _count_removed(
            rules,
            "medications.csv",
            "missing_impossible_or_invalid_date",
            invalid_date_count,
        )
        _reject(rejections, "medications.csv", "missing_impossible_or_invalid_date")
    remaining &= ~invalid_date_mask

    unknown_mask = ~medications["__pid"].isin(valid_patients) & remaining
    unknown_count = int(unknown_mask.sum())
    if unknown_count:
        _count_removed(rules, "medications.csv", "unknown_patient", unknown_count)
        _reject(rejections, "medications.csv", "unknown_patient")
    remaining &= ~unknown_mask

    birth_for_row = medications["__pid"].map(birth_map)
    before_birth_mask = (
        medications["__start"].notna()
        & birth_for_row.notna()
        & medications["__start"].lt(birth_for_row)
    ) & remaining
    before_birth_count = int(before_birth_mask.sum())
    if before_birth_count:
        _count_removed(rules, "medications.csv", "date_before_birth", before_birth_count)
        _reject(rejections, "medications.csv", "date_before_birth")
    remaining &= ~before_birth_mask

    future_mask = medications["__start"].dt.date.gt(today) & remaining
    future_count = int(future_mask.sum())
    if future_count:
        _count_removed(rules, "medications.csv", "start_in_future", future_count)
        _reject(rejections, "medications.csv", "start_in_future")
    remaining &= ~future_mask

    stop_before_mask = (
        medications["__stop"].notna()
        & medications["__start"].notna()
        & medications["__stop"].lt(medications["__start"])
        & remaining
    )
    stop_before_count = int(stop_before_mask.sum())
    if stop_before_count:
        _count_flagged(rules, "medications.csv", "stop_before_start", stop_before_count)
    remaining &= ~stop_before_mask
    medications.loc[stop_before_mask, "__stop"] = pd.NaT
    remaining.loc[stop_before_mask] = True

    description_cache = {
        str(description): derive_generic_drug_name(str(description))
        for description in medications["__description"].drop_duplicates().tolist()
    }
    medications["__drug"] = medications["__description"].map(description_cache)
    unmapped_mask = medications["__drug"].eq("") & remaining
    unmapped_count = int(unmapped_mask.sum())
    if unmapped_count:
        _count_flagged(rules, "medications.csv", "unmapped_drug_name", unmapped_count)

    death_for_row = medications["__pid"].map(death_map)
    after_death_mask = (
        death_for_row.notna()
        & medications["__start"].gt(death_for_row)
        & remaining
    )
    after_death_count = int(after_death_mask.sum())
    if after_death_count:
        _count_flagged(rules, "medications.csv", "record_after_death", after_death_count)

    kept_medication_mask = remaining
    kept_medication_count = int(kept_medication_mask.sum())
    medication_kept = medications.loc[kept_medication_mask].copy()
    medication_table = pd.DataFrame({
        "pid": medication_kept["__pid"],
        "rxnorm": medication_kept["__code"],
        "drug": medication_kept["__drug"],
        "start_date": medication_kept["__start"].dt.strftime("%Y-%m-%d"),
        "stop_date": medication_kept["__stop"].dt.strftime("%Y-%m-%d").fillna(""),
    })
    connection.register("medication_frame", medication_table)
    connection.execute(
        "INSERT INTO cleaned_medications "
        "SELECT pid, rxnorm, drug, start_date, stop_date FROM medication_frame"
    )
    connection.unregister("medication_frame")

    removed_medication_count = (
        medication_duplicate_count
        + blank_count
        + invalid_date_count
        + unknown_count
        + before_birth_count
        + future_count
    )
    kept["medications.csv"] = kept_medication_count
    removed["medications.csv"] = removed_medication_count

    observations = pd.read_csv(
        folder / "observations.csv",
        dtype="string",
        keep_default_na=False,
        encoding="utf-8-sig",
    )
    observation_duplicate = observations.duplicated(keep="first")
    observation_duplicate_count = int(observation_duplicate.sum())
    if observation_duplicate_count:
        _count_removed(rules, "observations.csv", "exact_duplicate_row", observation_duplicate_count)
        _reject(rejections, "observations.csv", "exact_duplicate_row")
    observations = observations.loc[~observation_duplicate].copy()

    observations["__pid"] = observations["PATIENT"].astype("string").str.strip()
    observations["__code"] = observations["CODE"].astype("string").str.strip()
    observations["__value"] = observations["VALUE"].astype("string").str.strip()
    observations["__unit"] = (
        observations["UNITS"].astype("string").fillna("").str.strip()
        if "UNITS" in observations
        else ""
    )
    observations["__date_raw"] = observations["DATE"].astype("string").fillna("").str.strip()
    observations["__date"] = _parsed_dates(observations["__date_raw"])
    remaining = pd.Series(True, index=observations.index)

    blank_mask = (
        observations["__pid"].eq("")
        | observations["__code"].eq("")
        | observations["__value"].eq("")
        | observations["__date_raw"].eq("")
    ) & remaining
    blank_count = int(blank_mask.sum())
    if blank_count:
        _count_removed(rules, "observations.csv", "blank_patient_code_start_date_or_lab_value", blank_count)
        _reject(rejections, "observations.csv", "blank_patient_code_start_date_or_lab_value")
    remaining &= ~blank_mask

    invalid_date_mask = observations["__date_raw"].ne("") & observations["__date"].isna() & remaining
    invalid_date_count = int(invalid_date_mask.sum())
    if invalid_date_count:
        _count_removed(
            rules,
            "observations.csv",
            "missing_impossible_or_invalid_date",
            invalid_date_count,
        )
        _reject(rejections, "observations.csv", "missing_impossible_or_invalid_date")
    remaining &= ~invalid_date_mask

    unknown_mask = ~observations["__pid"].isin(valid_patients) & remaining
    unknown_count = int(unknown_mask.sum())
    if unknown_count:
        _count_removed(rules, "observations.csv", "unknown_patient", unknown_count)
        _reject(rejections, "observations.csv", "unknown_patient")
    remaining &= ~unknown_mask

    birth_for_row = observations["__pid"].map(birth_map)
    before_birth_mask = (
        observations["__date"].notna()
        & birth_for_row.notna()
        & observations["__date"].lt(birth_for_row)
    ) & remaining
    before_birth_count = int(before_birth_mask.sum())
    if before_birth_count:
        _count_removed(rules, "observations.csv", "date_before_birth", before_birth_count)
        _reject(rejections, "observations.csv", "date_before_birth")
    remaining &= ~before_birth_mask

    future_mask = observations["__date"].dt.date.gt(today) & remaining
    future_count = int(future_mask.sum())
    if future_count:
        _count_removed(rules, "observations.csv", "start_in_future", future_count)
        _reject(rejections, "observations.csv", "start_in_future")
    remaining &= ~future_mask

    numeric = pd.to_numeric(observations["__value"], errors="coerce")
    non_numeric_mask = numeric.isna() & remaining
    non_numeric_count = int(non_numeric_mask.sum())
    if non_numeric_count:
        _count_removed(rules, "observations.csv", "non_numeric_observation", non_numeric_count)
        _reject(rejections, "observations.csv", "non_numeric_observation")
    remaining &= ~non_numeric_mask

    hba1c_mask = observations["__code"].eq("4548-4") & remaining
    unit_lower = observations["__unit"].str.lower()
    hba1c_value = pd.Series(pd.NA, index=observations.index, dtype="Float64")
    hba1c_value.loc[hba1c_mask & unit_lower.eq("mmol/mol")] = (
        numeric.loc[hba1c_mask & unit_lower.eq("mmol/mol")] * 0.09148 + 2.152
    )
    hba1c_value.loc[hba1c_mask & unit_lower.eq("%")] = numeric.loc[
        hba1c_mask & unit_lower.eq("%")
    ]
    hba1c_invalid = hba1c_mask & (
        hba1c_value.isna() | hba1c_value.lt(2) | hba1c_value.gt(20)
    )
    hba1c_invalid_count = int(hba1c_invalid.sum())
    if hba1c_invalid_count:
        _count_removed(rules, "observations.csv", "unknown_unit_or_hba1c_out_of_range", hba1c_invalid_count)
        _reject(rejections, "observations.csv", "unknown_unit_or_hba1c_out_of_range")
    remaining &= ~hba1c_invalid

    canonical_units = (
        observations.loc[remaining]
        .groupby("__code", dropna=False)["__unit"]
        .agg(lambda series: series.value_counts().idxmax() if len(series.value_counts()) else "")
        .to_dict()
    )
    other_mask = ~observations["__code"].eq("4548-4") & remaining
    clean_value = pd.Series(pd.NA, index=observations.index, dtype="object")
    clean_unit = pd.Series(pd.NA, index=observations.index, dtype="object")

    canonical_series = observations["__code"].map(canonical_units)
    canonical_text = canonical_series.astype("string").fillna("").str.strip()
    source = observations["__unit"].str.lower()
    exact = other_mask & source.eq(canonical_text.str.lower())
    clean_value.loc[exact] = numeric.loc[exact]
    clean_unit.loc[exact] = canonical_text.loc[exact]

    code_2339 = observations["__code"].eq("2339-0") & other_mask
    canonical_2339 = canonical_text.loc[code_2339].drop_duplicates()
    canonical_2339_value = str(canonical_2339.iloc[0]).lower() if len(canonical_2339) else ""
    mg_mask = code_2339 & source.eq("mg/dl") & (canonical_2339_value == "mmol/l")
    mmol_mask = code_2339 & source.eq("mmol/l") & (canonical_2339_value == "mg/dl")
    clean_value.loc[mg_mask] = numeric.loc[mg_mask] / 18.0182
    clean_unit.loc[mg_mask] = canonical_text.loc[mg_mask]
    clean_value.loc[mmol_mask] = numeric.loc[mmol_mask] * 18.0182
    clean_unit.loc[mmol_mask] = canonical_text.loc[mmol_mask]

    code_10834 = observations["__code"].eq("10834-0") & other_mask
    canonical_10834 = canonical_text.loc[code_10834].drop_duplicates()
    canonical_10834_value = str(canonical_10834.iloc[0]).lower() if len(canonical_10834) else ""
    g_l_mask = code_10834 & source.eq("g/l") & (canonical_10834_value == "g/dl")
    g_dl_mask = code_10834 & source.eq("g/dl") & (canonical_10834_value == "g/l")
    clean_value.loc[g_l_mask] = numeric.loc[g_l_mask] / 10
    clean_unit.loc[g_l_mask] = canonical_text.loc[g_l_mask]
    clean_value.loc[g_dl_mask] = numeric.loc[g_dl_mask] * 10
    clean_unit.loc[g_dl_mask] = canonical_text.loc[g_dl_mask]

    identity_pairs = (
        ("u/l", "[iu]/l"),
        ("k/ul", "10*3/ul"),
        ("ml/min", "ml/min/{1.73_m2}"),
    )
    for left, right in identity_pairs:
        canonical_pair = (canonical_text.str.lower().eq(left) & source.eq(right)) | (
            canonical_text.str.lower().eq(right) & source.eq(left)
        )
        identity = other_mask & canonical_pair
        clean_value.loc[identity] = numeric.loc[identity]
        clean_unit.loc[identity] = canonical_text.loc[identity]

    other_invalid = other_mask & clean_value.isna()
    other_invalid_count = int(other_invalid.sum())
    if other_invalid_count:
        _count_removed(rules, "observations.csv", "unknown_lab_unit_or_conversion", other_invalid_count)
        _reject(rejections, "observations.csv", "unknown_lab_unit_or_conversion")
    remaining &= ~other_invalid

    death_for_row = observations["__pid"].map(death_map)
    after_death_mask = (
        death_for_row.notna()
        & observations["__date"].gt(death_for_row)
        & remaining
    )
    after_death_count = int(after_death_mask.sum())
    if after_death_count:
        _count_flagged(rules, "observations.csv", "record_after_death", after_death_count)

    final_value = hba1c_value.combine_first(clean_value)
    kept_observation_mask = remaining
    kept_observation_count = int(kept_observation_mask.sum())
    observation_kept = observations.loc[kept_observation_mask].copy()
    observation_kept["__clean_value"] = final_value.loc[kept_observation_mask]
    observation_kept["__clean_unit"] = pd.Series(
        pd.NA,
        index=observation_kept.index,
        dtype="object",
    )
    hba_keep = observation_kept["__code"].eq("4548-4")
    observation_kept.loc[hba_keep, "__clean_unit"] = "%"
    observation_kept.loc[~hba_keep, "__clean_unit"] = clean_unit.loc[
        observation_kept.index[~hba_keep]
    ]

    observation_table = pd.DataFrame({
        "pid": observation_kept["__pid"],
        "loinc": observation_kept["__code"],
        "value": observation_kept["__clean_value"].astype("string"),
        "unit": observation_kept["__clean_unit"].astype("string"),
        "date": observation_kept["__date"].dt.strftime("%Y-%m-%d"),
    })
    connection.register("observation_frame", observation_table)
    connection.execute(
        "INSERT INTO cleaned_observations "
        "SELECT pid, loinc, value, unit, date FROM observation_frame"
    )
    connection.unregister("observation_frame")

    removed_observation_count = (
        observation_duplicate_count
        + blank_count
        + invalid_date_count
        + unknown_count
        + before_birth_count
        + future_count
        + non_numeric_count
        + hba1c_invalid_count
        + other_invalid_count
    )
    kept["observations.csv"] = kept_observation_count
    removed["observations.csv"] = removed_observation_count

    for filename in ingested.counts:
        if rows_read[filename] != kept[filename] + removed[filename]:
            raise RuntimeError(f"{filename}: Step 3 row count balance failed")

    return CleanData(
        connection=connection,
        rows_read=rows_read,
        kept=kept,
        removed=removed,
        rules=rules,
        rejections=rejections,
    )
