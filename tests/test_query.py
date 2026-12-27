import duckdb
import pytest
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.query import REFUSAL_MESSAGE, count


def build_db(
    total: int = 12,
    matching: int = 12,
    database_path: str = ":memory:",
) -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(database_path)
    connection.execute("CREATE TABLE patients (pid VARCHAR, adult_date VARCHAR)")
    connection.execute("CREATE TABLE conditions (pid VARCHAR, code VARCHAR, date VARCHAR)")
    connection.execute(
        "CREATE TABLE medications "
        "(pid VARCHAR, rxnorm VARCHAR, drug VARCHAR, start_date VARCHAR, stop_date VARCHAR)"
    )
    connection.execute(
        "CREATE TABLE observations "
        "(pid VARCHAR, loinc VARCHAR, value VARCHAR, unit VARCHAR, date VARCHAR)"
    )
    patients = []
    conditions = []
    medications = []
    observations = []
    for index in range(total):
        pid = f"synthetic-{index}"
        patients.append((pid, "2020-01-02"))
        if index < matching:
            conditions.append((pid, "44054006", "2020-01-01"))
            medications.append((pid, "rx", "metformin hydrochloride", "2020-01-02", ""))
            observations.append((pid, "4548-4", "5.8", "%", "2020-01-03"))
    connection.executemany("INSERT INTO patients VALUES (?, ?)", patients)
    if conditions:
        connection.executemany("INSERT INTO conditions VALUES (?, ?, ?)", conditions)
    if medications:
        connection.executemany("INSERT INTO medications VALUES (?, ?, ?, ?, ?)", medications)
    if observations:
        connection.executemany("INSERT INTO observations VALUES (?, ?, ?, ?, ?)", observations)
    return connection


def question(connection: duckdb.DuckDBPyConnection) -> int:
    return count(
        connection,
        diagnosis="44054006",
        drug="metformin",
        lab="4548-4",
        op="gt",
        value="5.7",
        adult_at_drug_start=True,
        lab_after_drug_start=True,
    )


def test_research_query_counts_distinct_patients() -> None:
    connection = build_db()
    try:
        assert question(connection) == 12
    finally:
        connection.close()


@pytest.mark.parametrize(
    "total,matching",
    [(12, 1), (12, 11)],
)
def test_small_and_near_total_counts_are_suppressed(total: int, matching: int) -> None:
    connection = build_db(total=total, matching=matching)
    try:
        with pytest.raises(ValueError, match="requested count cannot be provided"):
            question(connection)
    finally:
        connection.close()


def test_metformin_start_day_and_exact_threshold_are_not_counted() -> None:
    connection = build_db()
    try:
        connection.execute("UPDATE observations SET date='2020-01-02'")
        with pytest.raises(ValueError, match="requested count cannot be provided"):
            question(connection)

        connection.execute("UPDATE observations SET date='2020-01-03', value='5.7'")
        with pytest.raises(ValueError, match="requested count cannot be provided"):
            question(connection)
    finally:
        connection.close()


def test_adult_date_equal_to_start_is_included() -> None:
    connection = build_db()
    try:
        assert question(connection) == 12
    finally:
        connection.close()


def test_invalid_parameters_are_rejected() -> None:
    connection = build_db()
    try:
        with pytest.raises(ValueError, match="Invalid query parameters"):
            count(connection, diagnosis="raw-value")
        with pytest.raises(ValueError, match="Invalid query parameters"):
            count(connection, lab="4548-4", op="gt", value="5.75")
    finally:
        connection.close()


def test_api_returns_count_and_uses_same_refusal_message(tmp_path) -> None:
    database_path = tmp_path / "safe.duckdb"
    connection = build_db(database_path=str(database_path))
    connection.close()

    client = TestClient(create_app(str(database_path)))
    response = client.get(
        "/count",
        params={
            "diagnosis": "44054006",
            "drug": "metformin",
            "lab": "4548-4",
            "op": "gt",
            "value": "5.7",
            "adult_at_drug_start": "true",
            "lab_after_drug_start": "true",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"count": 12}

    refusal_path = tmp_path / "refusal.duckdb"
    refusal_db = build_db(total=12, matching=1, database_path=str(refusal_path))
    refusal_db.close()

    refusal = TestClient(create_app(str(refusal_path))).get(
        "/count",
        params={"diagnosis": "44054006"},
    )
    assert refusal.status_code == 400
    assert refusal.json()["detail"] == REFUSAL_MESSAGE
