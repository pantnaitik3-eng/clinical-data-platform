from scripts.profile import date_format, exact_duplicate_count


def test_exact_duplicate_count() -> None:
    rows = [
        {"CODE": "A", "VALUE": "1"},
        {"CODE": "A", "VALUE": "1"},
        {"CODE": "B", "VALUE": "2"},
    ]
    assert exact_duplicate_count(rows) == 1


def test_date_format_classification() -> None:
    assert date_format("2023-02-30") == "YYYY-MM-DD"
    assert date_format("2023-02-30T10:15:30Z") == "ISO timestamp"
    assert date_format("") == "blank"
