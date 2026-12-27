import re
from typing import Any

import duckdb


REFUSAL_MESSAGE = "The requested count cannot be provided."
OPERATORS = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "eq": "=",
}


def _validate_query(
    diagnosis: str | None,
    drug: str | None,
    lab: str | None,
    op: str | None,
    value: str | int | float | None,
    adult_at_drug_start: bool | None,
    lab_after_drug_start: bool | None,
) -> tuple[str | None, str | None, float | None]:
    if diagnosis is not None and (not diagnosis.isdigit() or len(diagnosis) > 18):
        raise ValueError("Invalid query parameters.")
    if drug is not None and (not drug.strip() or len(drug) > 100):
        raise ValueError("Invalid query parameters.")
    if lab is not None and (not lab.strip() or len(lab) > 100):
        raise ValueError("Invalid query parameters.")

    provided_threshold = value is not None
    if (op is None) != (not provided_threshold):
        raise ValueError("Invalid query parameters.")
    if op is not None and op not in OPERATORS:
        raise ValueError("Invalid query parameters.")

    numeric_value = None
    if provided_threshold:
        value_text = str(value)
        if not re.fullmatch(r"-?\d+(?:\.\d)?", value_text):
            raise ValueError("Invalid query parameters.")
        numeric_value = float(value_text)

    if lab is None and (op is not None or value is not None):
        raise ValueError("Invalid query parameters.")
    if adult_at_drug_start is not None and not isinstance(adult_at_drug_start, bool):
        raise ValueError("Invalid query parameters.")
    if lab_after_drug_start is not None and not isinstance(lab_after_drug_start, bool):
        raise ValueError("Invalid query parameters.")
    if adult_at_drug_start and drug is None:
        raise ValueError("Invalid query parameters.")
    if lab_after_drug_start and (drug is None or lab is None):
        raise ValueError("Invalid query parameters.")

    return diagnosis, drug, numeric_value


def count(
    connection: duckdb.DuckDBPyConnection,
    diagnosis: str | None = None,
    drug: str | None = None,
    lab: str | None = None,
    op: str | None = None,
    value: str | int | float | None = None,
    adult_at_drug_start: bool | None = None,
    lab_after_drug_start: bool | None = None,
) -> int:
    """Return a distinct patient count, refusing unsafe small counts."""
    diagnosis, drug, numeric_value = _validate_query(
        diagnosis,
        drug,
        lab,
        op,
        value,
        adult_at_drug_start,
        lab_after_drug_start,
    )

    parameters: list[Any] = []
    first_drug_where = ""
    if drug is not None:
        first_drug_where = "WHERE contains(lower(drug), lower(?))"
        parameters.append(drug.strip())

    joins = []
    if drug is not None:
        joins.append("JOIN first_drug fd ON fd.pid = p.pid")
    else:
        joins.append("LEFT JOIN first_drug fd ON fd.pid = p.pid")

    conditions = ["1 = 1"]
    if diagnosis is not None:
        joins.append(
            "JOIN (SELECT DISTINCT pid FROM conditions WHERE code = ?) d "
            "ON d.pid = p.pid"
        )
        parameters.append(diagnosis)

    if adult_at_drug_start:
        conditions.append("CAST(fd.drug_start AS DATE) >= CAST(p.adult_date AS DATE)")
    if lab_after_drug_start:
        conditions.append("fd.drug_start IS NOT NULL")

    if lab is not None:
        lab_conditions = ["o.pid = p.pid", "o.loinc = ?"]
        parameters.append(lab)
        if lab_after_drug_start:
            lab_conditions.append("CAST(o.date AS DATE) > CAST(fd.drug_start AS DATE)")
        if numeric_value is not None and op is not None:
            lab_conditions.append(f"TRY_CAST(o.value AS DOUBLE) {OPERATORS[op]} ?")
            parameters.append(numeric_value)
        conditions.append(
            "EXISTS (SELECT 1 FROM observations o WHERE "
            + " AND ".join(lab_conditions)
            + ")"
        )

    sql = (
        "WITH first_drug AS ("
        "SELECT pid, MIN(CAST(start_date AS DATE)) AS drug_start "
        "FROM medications "
        + first_drug_where
        + " GROUP BY pid"
        + "), selected AS ("
        "SELECT DISTINCT p.pid FROM patients p "
        + " ".join(joins)
        + " WHERE "
        + " AND ".join(conditions)
        + ") "
        "SELECT (SELECT COUNT(DISTINCT pid) FROM selected), "
        "(SELECT COUNT(DISTINCT pid) FROM patients)"
    )
    matching, total = connection.execute(sql, parameters).fetchone()
    complement = total - matching
    if matching < 10 or 1 <= complement <= 9:
        raise ValueError(REFUSAL_MESSAGE)
    return int(matching)
