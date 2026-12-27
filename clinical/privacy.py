import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd

from clinical.validate import CleanData


SAFE_TABLE_COLUMNS = {
    "patients": ("pid", "name_token", "address_token", "ssn_token", "drivers_token", "passport_token", "sex", "adult_date"),
    "conditions": ("pid", "code", "date"),
    "medications": ("pid", "rxnorm", "drug", "start_date", "stop_date"),
    "observations": ("pid", "loinc", "value", "unit", "date"),
}


@dataclass
class PrivacyResult:
    connection: duckdb.DuckDBPyConnection
    key: bytes
    raw_pid_by_token: dict[str, str]
    offsets: dict[str, int]

    def close(self) -> None:
        self.connection.close()


def load_or_create_key(project_root: str | Path) -> bytes:
    env_key = os.getenv("PSEUDONYM_KEY")
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest()

    secret_path = Path(project_root) / ".secret_key"
    if secret_path.is_file():
        key = secret_path.read_bytes()
        if len(key) >= 32:
            return key[:32]

    key = secrets.token_bytes(32)
    secret_path.write_bytes(key)
    return key


def pseudonymize(field_type: str, value: str, key: bytes) -> str:
    if not value:
        return ""
    payload = f"{field_type}:{value}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()[:16]


def pseudonymize_clean_data(clean: CleanData, key: bytes) -> PrivacyResult:
    source = clean.connection
    safe = duckdb.connect(database=":memory:")

    safe.execute(
        "CREATE TABLE patients "
        "(pid VARCHAR, name_token VARCHAR, address_token VARCHAR, ssn_token VARCHAR, "
        "drivers_token VARCHAR, passport_token VARCHAR, sex VARCHAR, adult_date VARCHAR)"
    )
    safe.execute("CREATE TABLE conditions (pid VARCHAR, code VARCHAR, date VARCHAR)")
    safe.execute(
        "CREATE TABLE medications "
        "(pid VARCHAR, rxnorm VARCHAR, drug VARCHAR, start_date VARCHAR, stop_date VARCHAR)"
    )
    safe.execute(
        "CREATE TABLE observations "
        "(pid VARCHAR, loinc VARCHAR, value VARCHAR, unit VARCHAR, date VARCHAR)"
    )

    cleaned_patients = source.execute(
        "SELECT pid, sex, adult_date FROM cleaned_patients"
    ).fetchdf()
    raw_patients = source.execute("SELECT * FROM patients").fetchdf()

    pid_column = "Id" if "Id" in raw_patients.columns else "ID"
    raw_patients["raw_pid"] = raw_patients[pid_column].astype("string").fillna("").str.strip()
    raw_patients = raw_patients.drop_duplicates("raw_pid")

    raw_ids = [
        str(value).strip()
        for value in cleaned_patients["pid"].drop_duplicates().tolist()
        if str(value).strip()
    ]

    pid_rows = []
    raw_pid_by_token = {}
    offsets_by_token = {}
    seen_pid_tokens: dict[str, str] = {}
    for raw_pid in raw_ids:
        pid_token = pseudonymize("patient", raw_pid, key)
        previous = seen_pid_tokens.get(pid_token)
        if previous is not None and previous != raw_pid:
            raise RuntimeError("token collision detected for patient")
        seen_pid_tokens[pid_token] = raw_pid
        digest = hmac.new(
            key,
            f"shift{raw_pid}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        offset = -(1 + int(digest, 16) % 365)
        pid_rows.append((raw_pid, pid_token, offset))
        raw_pid_by_token[pid_token] = raw_pid
        offsets_by_token[pid_token] = offset

    pid_map = pd.DataFrame(pid_rows, columns=["raw_pid", "pid_token", "shift_offset"])
    safe.register("pid_map_frame", pid_map)
    safe.execute(
        "CREATE TEMP TABLE pid_map "
        "(raw_pid VARCHAR, pid_token VARCHAR, shift_offset INTEGER)"
    )
    safe.execute(
        "INSERT INTO pid_map SELECT raw_pid, pid_token, shift_offset FROM pid_map_frame"
    )
    safe.unregister("pid_map_frame")

    name_value = (
        raw_patients["FIRST"].fillna("").astype("string").str.strip()
        if "FIRST" in raw_patients.columns
        else pd.Series("", index=raw_patients.index)
    )
    if "LAST" in raw_patients.columns:
        name_value = name_value + pd.Series("|", index=name_value.index) + raw_patients["LAST"].fillna("").astype("string").str.strip()
    if "MAIDEN" in raw_patients.columns:
        name_value = name_value + pd.Series("|", index=name_value.index) + raw_patients["MAIDEN"].fillna("").astype("string").str.strip()
    name_value = name_value.str.strip("|")

    def token_column(column_name: str, field_type: str) -> pd.Series:
        if column_name not in raw_patients.columns:
            return pd.Series("", index=raw_patients.index)
        values = raw_patients[column_name].fillna("").astype("string").str.strip()
        unique_values = values.drop_duplicates()
        token_map = {}
        seen_tokens: dict[str, str] = {}
        for value in unique_values:
            text = str(value).strip()
            if not text:
                continue
            token = pseudonymize(field_type, text, key)
            previous = seen_tokens.get(token)
            if previous is not None and previous != text:
                raise RuntimeError(f"token collision detected for {field_type}")
            seen_tokens[token] = text
            token_map[text] = token
        token_map[""] = ""
        return values.map(token_map)

    name_token_map = {}
    seen_name_tokens: dict[str, str] = {}
    for value in name_value.drop_duplicates():
        text = str(value).strip("|").strip()
        if not text:
            continue
        token = pseudonymize("name", text, key)
        previous = seen_name_tokens.get(token)
        if previous is not None and previous != text:
            raise RuntimeError("token collision detected for name")
        seen_name_tokens[token] = text
        name_token_map[text] = token
    name_token_map[""] = ""
    raw_patients["name_token"] = name_value.str.strip("|").str.strip().map(name_token_map).fillna("")
    raw_patients["address_token"] = token_column("ADDRESS", "address")
    raw_patients["ssn_token"] = token_column("SSN", "ssn")
    raw_patients["drivers_token"] = token_column("DRIVERS", "drivers")
    raw_patients["passport_token"] = token_column("PASSPORT", "passport")

    cleaned_patients["raw_pid"] = cleaned_patients["pid"].astype("string").str.strip()
    patient_tokens = cleaned_patients.merge(
        pid_map,
        left_on="raw_pid",
        right_on="raw_pid",
        how="left",
    ).merge(
        raw_patients[
            ["raw_pid", "name_token", "address_token", "ssn_token", "drivers_token", "passport_token"]
        ],
        on="raw_pid",
        how="left",
    )
    patient_tokens["pid"] = patient_tokens["pid_token"]
    for column in (
        "name_token",
        "address_token",
        "ssn_token",
        "drivers_token",
        "passport_token",
    ):
        patient_tokens[column] = patient_tokens[column].fillna("")

    safe.register("patient_frame", patient_tokens)
    safe.execute(
        "CREATE OR REPLACE TABLE patients AS "
        "SELECT pid, name_token, address_token, ssn_token, drivers_token, passport_token, "
        "CAST(sex AS VARCHAR) AS sex, CAST(adult_date AS VARCHAR) AS adult_date "
        "FROM patient_frame"
    )
    safe.unregister("patient_frame")

    clean_conditions = source.execute(
        "SELECT pid, code, date FROM cleaned_conditions"
    ).fetchdf()
    clean_medications = source.execute(
        "SELECT pid, rxnorm, drug, start_date, stop_date FROM cleaned_medications"
    ).fetchdf()
    clean_observations = source.execute(
        "SELECT pid, loinc, value, unit, date FROM cleaned_observations"
    ).fetchdf()

    safe.register("clean_conditions_frame", clean_conditions)
    safe.execute(
        "CREATE OR REPLACE TABLE conditions AS SELECT * FROM clean_conditions_frame"
    )
    safe.unregister("clean_conditions_frame")
    safe.register("clean_medications_frame", clean_medications)
    safe.execute(
        "CREATE OR REPLACE TABLE medications AS SELECT * FROM clean_medications_frame"
    )
    safe.unregister("clean_medications_frame")
    safe.register("clean_observations_frame", clean_observations)
    safe.execute(
        "CREATE OR REPLACE TABLE observations AS SELECT * FROM clean_observations_frame"
    )
    safe.unregister("clean_observations_frame")

    safe.execute(
        "CREATE OR REPLACE TABLE conditions AS "
        "SELECT m.pid_token AS pid, c.code, c.date "
        "FROM conditions c JOIN pid_map m ON c.pid = m.raw_pid"
    )
    safe.execute(
        "CREATE OR REPLACE TABLE medications AS "
        "SELECT m.pid_token AS pid, c.rxnorm, c.drug, c.start_date, c.stop_date "
        "FROM medications c JOIN pid_map m ON c.pid = m.raw_pid"
    )
    safe.execute(
        "CREATE OR REPLACE TABLE observations AS "
        "SELECT m.pid_token AS pid, c.loinc, c.value, c.unit, c.date "
        "FROM observations c JOIN pid_map m ON c.pid = m.raw_pid"
    )
    safe.execute("DROP TABLE pid_map")

    return PrivacyResult(
        connection=safe,
        key=key,
        raw_pid_by_token=raw_pid_by_token,
        offsets=offsets_by_token,
    )


def shift_offsets(result: PrivacyResult) -> dict[str, int]:
    return dict(result.offsets)


def shift_safe_database(result: PrivacyResult, no_shift: bool = False) -> None:
    if no_shift:
        return

    connection = result.connection.cursor()
    offsets = shift_offsets(result)
    offset_frame = pd.DataFrame(
        [(pid_token, shift_offset) for pid_token, shift_offset in offsets.items()],
        columns=["pid_token", "shift_offset"],
    )
    connection.register("shift_map_frame", offset_frame)
    connection.execute(
        "CREATE TEMP TABLE pid_map "
        "(pid_token VARCHAR, shift_offset INTEGER)"
    )
    connection.execute(
        "INSERT INTO pid_map SELECT pid_token, shift_offset FROM shift_map_frame"
    )
    connection.unregister("shift_map_frame")

    connection.execute(
        "CREATE OR REPLACE TABLE patients AS "
        "SELECT p.pid, p.name_token, p.address_token, p.ssn_token, p.drivers_token, "
        "p.passport_token, p.sex, "
        "CASE WHEN p.adult_date IS NULL OR p.adult_date='' THEN '' "
        "ELSE CAST(CAST(p.adult_date AS DATE) + CAST(m.shift_offset AS INTEGER) * INTERVAL 1 DAY AS VARCHAR) END AS adult_date "
        "FROM patients p JOIN pid_map m ON p.pid=m.pid_token"
    )
    connection.execute(
        "CREATE OR REPLACE TABLE conditions AS "
        "SELECT c.pid, c.code, "
        "CASE WHEN c.date IS NULL OR c.date='' THEN '' "
        "ELSE CAST(CAST(c.date AS DATE) + CAST(m.shift_offset AS INTEGER) * INTERVAL 1 DAY AS VARCHAR) END AS date "
        "FROM conditions c JOIN pid_map m ON c.pid=m.pid_token"
    )
    connection.execute(
        "CREATE OR REPLACE TABLE medications AS "
        "SELECT c.pid, c.rxnorm, c.drug, "
        "CASE WHEN c.start_date IS NULL OR c.start_date='' THEN '' "
        "ELSE CAST(CAST(c.start_date AS DATE) + CAST(m.shift_offset AS INTEGER) * INTERVAL 1 DAY AS VARCHAR) END AS start_date, "
        "CASE WHEN c.stop_date IS NULL OR c.stop_date='' THEN '' "
        "ELSE CAST(CAST(c.stop_date AS DATE) + CAST(m.shift_offset AS INTEGER) * INTERVAL 1 DAY AS VARCHAR) END AS stop_date "
        "FROM medications c JOIN pid_map m ON c.pid=m.pid_token"
    )
    connection.execute(
        "CREATE OR REPLACE TABLE observations AS "
        "SELECT c.pid, c.loinc, c.value, c.unit, "
        "CASE WHEN c.date IS NULL OR c.date='' THEN '' "
        "ELSE CAST(CAST(c.date AS DATE) + CAST(m.shift_offset AS INTEGER) * INTERVAL 1 DAY AS VARCHAR) END AS date "
        "FROM observations c JOIN pid_map m ON c.pid=m.pid_token"
    )
    connection.execute("DROP TABLE pid_map")


def write_safe_database(result: PrivacyResult, output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    attached_name = "safe_output"
    escaped = str(path).replace("'", "''")
    result.connection.execute(f"ATTACH '{escaped}' AS {attached_name}")
    try:
        for table in ("patients", "conditions", "medications", "observations"):
            result.connection.execute(
                f"CREATE TABLE {attached_name}.{table} AS "
                f"SELECT * FROM main.{table}"
            )
    finally:
        result.connection.execute(f"DETACH {attached_name}")
