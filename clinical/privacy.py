import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb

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


def _header_indexes(connection: duckdb.DuckDBPyConnection, table: str) -> dict[str, int]:
    description = connection.execute(f'SELECT * FROM "{table}" LIMIT 0').description
    names = [item[0] for item in description]
    return {name.lower(): index for index, name in enumerate(names)}


def _safe_table_name(value: str) -> str:
    return value


def pseudonymize_clean_data(clean: CleanData, key: bytes) -> PrivacyResult:
    source = clean.connection
    safe = duckdb.connect(database=":memory:")

    safe.execute(
        "CREATE TABLE patients "
        "(pid VARCHAR, name_token VARCHAR, address_token VARCHAR, ssn_token VARCHAR, "
        "drivers_token VARCHAR, passport_token VARCHAR, sex VARCHAR, adult_date VARCHAR)"
    )
    safe.execute(
        "CREATE TABLE conditions (pid VARCHAR, code VARCHAR, date VARCHAR)"
    )
    safe.execute(
        "CREATE TABLE medications "
        "(pid VARCHAR, rxnorm VARCHAR, drug VARCHAR, start_date VARCHAR, stop_date VARCHAR)"
    )
    safe.execute(
        "CREATE TABLE observations "
        "(pid VARCHAR, loinc VARCHAR, value VARCHAR, unit VARCHAR, date VARCHAR)"
    )

    raw_patient_indexes = _header_indexes(source, "patients")
    def raw_value(row: tuple, column_names: tuple[str, ...]) -> str:
        for name in column_names:
            index = raw_patient_indexes.get(name.lower())
            if index is not None and row[index] is not None:
                text = str(row[index]).strip()
                if text:
                    return text
        return ""

    raw_patients: dict[str, tuple] = {}
    rows = source.execute('SELECT * FROM patients').fetchall()
    for row in rows:
        pid = raw_value(row, ("ID", "Id"))
        if pid:
            raw_patients[pid] = row

    cleaned_patient_rows = source.execute(
        "SELECT pid, sex, adult_date FROM cleaned_patients"
    ).fetchall()
    patient_table_rows = []
    pid_tokens: dict[str, str] = {}
    token_sources: dict[str, dict[str, str]] = {
        "name": {},
        "address": {},
        "ssn": {},
        "drivers": {},
        "passport": {},
    }
    raw_values: dict[str, str] = {}

    for pid, sex, adult_date in cleaned_patient_rows:
        raw = raw_patients.get(str(pid))
        pid_token = pseudonymize("patient", str(pid), key)
        pid_tokens[str(pid)] = pid_token
        if raw is None:
            name_token = address_token = ssn_token = drivers_token = passport_token = ""
        else:
            first = raw_value(raw, ("FIRST",))
            last = raw_value(raw, ("LAST",))
            maiden = raw_value(raw, ("MAIDEN",))
            name_value = "|".join(value for value in (first, last, maiden) if value)
            address = raw_value(raw, ("ADDRESS",))
            ssn = raw_value(raw, ("SSN",))
            drivers = raw_value(raw, ("DRIVERS",))
            passport = raw_value(raw, ("PASSPORT",))

            name_token = pseudonymize("name", name_value, key)
            address_token = pseudonymize("address", address, key)
            ssn_token = pseudonymize("ssn", ssn, key)
            drivers_token = pseudonymize("drivers", drivers, key)
            passport_token = pseudonymize("passport", passport, key)
            raw_values = {
                "name": name_value,
                "address": address,
                "ssn": ssn,
                "drivers": drivers,
                "passport": passport,
            }
            for field_type, raw_value_text in raw_values.items():
                token = {
                    "name": name_token,
                    "address": address_token,
                    "ssn": ssn_token,
                    "drivers": drivers_token,
                    "passport": passport_token,
                }[field_type]
                if raw_value_text:
                    existing = token_sources[field_type].get(token)
                    if existing is not None and existing != raw_value_text:
                        raise RuntimeError(f"token collision detected for {field_type}")
                    token_sources[field_type][token] = raw_value_text

        patient_table_rows.append(
            (
                pid_token,
                name_token,
                address_token,
                ssn_token,
                drivers_token,
                passport_token,
                "" if sex is None else str(sex),
                "" if adult_date is None else str(adult_date),
            )
        )

    safe.executemany(
        "INSERT INTO patients VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        patient_table_rows,
    )

    conditions = source.execute(
        "SELECT pid, code, date FROM cleaned_conditions"
    ).fetchall()
    safe.executemany(
        "INSERT INTO conditions VALUES (?, ?, ?)",
        [(pid_tokens.get(str(pid), pseudonymize("patient", str(pid), key)), code, date)
         for pid, code, date in conditions],
    )

    medications = source.execute(
        "SELECT pid, rxnorm, drug, start_date, stop_date FROM cleaned_medications"
    ).fetchall()
    safe.executemany(
        "INSERT INTO medications VALUES (?, ?, ?, ?, ?)",
        [(pid_tokens.get(str(pid), pseudonymize("patient", str(pid), key)), rxnorm, drug, start_date, stop_date)
         for pid, rxnorm, drug, start_date, stop_date in medications],
    )

    observations = source.execute(
        "SELECT pid, loinc, value, unit, date FROM cleaned_observations"
    ).fetchall()
    safe.executemany(
        "INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
        [(pid_tokens.get(str(pid), pseudonymize("patient", str(pid), key)), loinc, value, unit, date)
         for pid, loinc, value, unit, date in observations],
    )

    reverse_pid_map = {
        pid_token: raw_pid
        for raw_pid, pid_token in (
            (raw_pid, pseudonymize("patient", raw_pid, key))
            for raw_pid in pid_tokens
        )
    }
    return PrivacyResult(
        connection=safe,
        key=key,
        raw_pid_by_token=reverse_pid_map,
    )


def shift_offsets(result: PrivacyResult) -> dict[str, int]:
    offsets: dict[str, int] = {}
    for pid_token, raw_pid in result.raw_pid_by_token.items():
        digest = hmac.new(
            result.key,
            f"shift{raw_pid}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        offsets[pid_token] = -(1 + int(digest, 16) % 365)
    return offsets


def shift_safe_database(result: PrivacyResult, no_shift: bool = False) -> None:
    if no_shift:
        return

    offsets = shift_offsets(result)

    patient_rows = result.connection.execute(
        "SELECT pid, adult_date FROM patients"
    ).fetchall()
    shifted_patients = []
    for pid, adult_date_text in patient_rows:
        shifted_patients.append(
            (
                pid,
                (
                    (date.fromisoformat(adult_date_text) + timedelta(days=offsets[pid])).isoformat()
                    if adult_date_text
                    else ""
                ),
            )
        )
    result.connection.executemany(
        "UPDATE patients SET adult_date = ? WHERE pid = ?",
        [(adult_text, pid) for pid, adult_text in shifted_patients],
    )

    for table, date_column in (
        ("conditions", "date"),
        ("medications", "start_date"),
        ("medications", "stop_date"),
        ("observations", "date"),
    ):
        rows = result.connection.execute(
            f'SELECT rowid, pid, "{date_column}" FROM "{table}"'
        ).fetchall()
        shifted_rows = []
        for row_id, pid, date_text in rows:
            if not date_text:
                shifted_rows.append((row_id, ""))
                continue
            shifted_rows.append(
                (
                    row_id,
                    (
                        date.fromisoformat(date_text)
                        + timedelta(days=offsets.get(pid, 0))
                    ).isoformat(),
                )
            )
        if shifted_rows:
            result.connection.executemany(
                f'UPDATE "{table}" SET "{date_column}" = ? '
                f'WHERE rowid = ?',
                [(date_text, row_id) for row_id, date_text in shifted_rows],
            )


def write_safe_database(result: PrivacyResult, output_path: str | Path) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    output = duckdb.connect(str(path))
    try:
        schemas = {
            "patients": "(pid VARCHAR, name_token VARCHAR, address_token VARCHAR, ssn_token VARCHAR, drivers_token VARCHAR, passport_token VARCHAR, sex VARCHAR, adult_date VARCHAR)",
            "conditions": "(pid VARCHAR, code VARCHAR, date VARCHAR)",
            "medications": "(pid VARCHAR, rxnorm VARCHAR, drug VARCHAR, start_date VARCHAR, stop_date VARCHAR)",
            "observations": "(pid VARCHAR, loinc VARCHAR, value VARCHAR, unit VARCHAR, date VARCHAR)",
        }
        for table, schema in schemas.items():
            output.execute(f'CREATE TABLE "{table}" {schema}')
            frame = result.connection.execute(
                f'SELECT * FROM "{table}"'
            ).fetchdf()
            if frame.empty:
                continue
            frame_name = f"{table}_frame"
            output.register(frame_name, frame)
            output.execute(
                f'INSERT INTO "{table}" SELECT * FROM "{frame_name}"'
            )
            output.unregister(frame_name)
    finally:
        output.close()
