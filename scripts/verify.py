import argparse
from datetime import date
from pathlib import Path

import pandas as pd


def strict_dates(series: pd.Series) -> pd.Series:
    text = series.astype("string").fillna("").str.strip().str[:10]
    valid = text.str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False)
    parsed = pd.to_datetime(text.where(valid), format="%Y-%m-%d", errors="coerce")
    return parsed


def adult_date(day: pd.Timestamp) -> date:
    if pd.isna(day):
        return date.min
    if day.month == 2 and day.day == 29:
        return date(day.year + 18, 3, 1)
    return date(day.year + 18, day.month, day.day)


def verify(data_folder: str | Path, reference_date: date | None = None) -> int:
    folder = Path(data_folder)
    today = reference_date or date.today()

    patients = pd.read_csv(
        folder / "patients.csv",
        dtype="string",
        keep_default_na=False,
    )
    patients = patients.drop_duplicates()
    patient_id = "Id" if "Id" in patients.columns else "ID"
    duplicate_id_rows = patients.loc[patients.duplicated(patient_id, keep=False)]
    conflicting_ids = set()
    for pid, group in duplicate_id_rows.groupby(patient_id, dropna=False):
        if group.drop(columns=[patient_id]).drop_duplicates().shape[0] > 1:
            conflicting_ids.add(str(pid))

    patient_info = {}
    births = strict_dates(patients["BIRTHDATE"])
    for index, row in patients.iterrows():
        pid = str(row[patient_id]).strip()
        if not pid or pid in conflicting_ids or pid in patient_info:
            continue
        birth = births.loc[index]
        if pd.isna(birth):
            continue
        patient_info[pid] = {
            "birth": birth.date(),
            "adult": adult_date(birth),
            "death": (
                strict_dates(pd.Series([row.get("DEATHDATE", "")])).iloc[0].date()
                if row.get("DEATHDATE", "")
                and pd.notna(strict_dates(pd.Series([row.get("DEATHDATE", "")])).iloc[0])
                else None
            ),
        }

    conditions = pd.read_csv(
        folder / "conditions.csv",
        dtype="string",
        keep_default_na=False,
    ).drop_duplicates()
    condition_dates = strict_dates(conditions["START"])
    conditions = conditions.assign(_start=condition_dates.dt.date)
    condition_pid = conditions["PATIENT"].astype("string").str.strip()
    condition_code = conditions["CODE"].astype("string").str.strip()
    condition_valid = (
        condition_pid.isin(patient_info)
        & condition_code.ne("")
        & condition_dates.notna()
    )
    condition_valid &= pd.Series(
        [
            start is not None
            and pid in patient_info
            and start >= patient_info[pid]["birth"]
            and start <= today
            for pid, start in zip(condition_pid, conditions["_start"])
        ],
        index=conditions.index,
    )
    if "STOP" in conditions.columns:
        condition_stop = strict_dates(conditions["STOP"])
        condition_stop_valid = conditions["STOP"].astype("string").str.strip().eq("") | condition_stop.notna()
        condition_valid &= condition_stop_valid
    conditions = conditions.loc[condition_valid].copy()
    conditions["PATIENT"] = condition_pid.loc[condition_valid]
    diabetic = set(
        conditions.loc[
            conditions["CODE"].astype("string").str.strip().eq("44054006")
        ]["PATIENT"].astype("string").str.strip()
    )

    medications = pd.read_csv(
        folder / "medications.csv",
        dtype="string",
        keep_default_na=False,
    ).drop_duplicates()
    medication_dates = strict_dates(medications["START"])
    medications = medications.assign(_start=medication_dates.dt.date)
    medication_pid = medications["PATIENT"].astype("string").str.strip()
    medication_code = medications["CODE"].astype("string").str.strip()
    medication_valid = (
        medication_pid.isin(patient_info)
        & medication_code.ne("")
        & medication_dates.notna()
    )
    medication_valid &= pd.Series(
        [
            start is not None
            and pid in patient_info
            and start >= patient_info[pid]["birth"]
            and start <= today
            for pid, start in zip(medication_pid, medications["_start"])
        ],
        index=medications.index,
    )
    if "STOP" in medications.columns:
        medication_stop = strict_dates(medications["STOP"])
        medication_stop_valid = medications["STOP"].astype("string").str.strip().eq("") | medication_stop.notna()
        medication_valid &= medication_stop_valid
    medications = medications.loc[medication_valid].copy()
    medications["PATIENT"] = medication_pid.loc[medication_valid]
    metformin = medications[
        medications["DESCRIPTION"].astype("string").str.lower().str.contains("metformin", regex=False)
    ].copy()
    metformin["PATIENT"] = metformin["PATIENT"].astype("string").str.strip()
    first_metformin = metformin.groupby("PATIENT")["_start"].min()

    observations = pd.read_csv(
        folder / "observations.csv",
        dtype="string",
        keep_default_na=False,
    ).drop_duplicates()
    observation_dates = strict_dates(observations["DATE"])
    observations = observations.assign(_date=observation_dates.dt.date)

    hba1c = observations[
        observations["CODE"].astype("string").str.strip().eq("4548-4")
    ].copy()
    hba1c["PATIENT"] = hba1c["PATIENT"].astype("string").str.strip()
    hba1c["numeric"] = pd.to_numeric(hba1c["VALUE"], errors="coerce")
    unit = hba1c["UNITS"].astype("string").str.strip().str.lower()

    percent = unit.eq("%")
    mmol = unit.eq("mmol/mol")
    converted = pd.Series(pd.NA, index=hba1c.index, dtype="Float64")
    converted.loc[percent] = hba1c.loc[percent, "numeric"]
    converted.loc[mmol] = hba1c.loc[mmol, "numeric"] * 0.09148 + 2.152
    hba1c["converted"] = converted
    birth_text = hba1c["PATIENT"].map(
        {pid: info["birth"].isoformat() for pid, info in patient_info.items()}
    )
    observed_text = hba1c["_date"].map(
        lambda value: value.isoformat() if value is not None and not pd.isna(value) else ""
    )
    hba1c = hba1c[
        hba1c["converted"].notna()
        & hba1c["converted"].ge(2)
        & hba1c["converted"].le(20)
        & hba1c["PATIENT"].isin(patient_info)
        & hba1c["converted"].gt(5.7)
        & hba1c["_date"].notna()
        & hba1c["_date"].le(today)
        & observed_text.ne("")
        & birth_text.ne("")
        & observed_text.ge(birth_text)
    ]

    qualifying = set()
    for pid in set(hba1c["PATIENT"]).intersection(diabetic).intersection(first_metformin.index):
        start = first_metformin.loc[pid]
        if pd.isna(start):
            continue
        info = patient_info[pid]
        if start < info["birth"] or start > today:
            continue
        if start < info["adult"]:
            continue
        if hba1c[
            hba1c["PATIENT"].eq(pid)
            & hba1c["_date"].gt(start)
        ].shape[0]:
            qualifying.add(pid)

    return len(qualifying)


def main() -> None:
    parser = argparse.ArgumentParser(description="Independently verify the research count using pandas.")
    parser.add_argument("--data", required=True, type=Path)
    args = parser.parse_args()
    print(verify(args.data))


if __name__ == "__main__":
    main()
