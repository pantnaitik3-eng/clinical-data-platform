import calendar
import re
from datetime import date, datetime
from typing import Iterable


def strict_date(value: str) -> date | None:
    text = (value or "").strip()
    if len(text) < 10:
        return None
    first_ten = text[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", first_ten):
        return None
    try:
        return date.fromisoformat(first_ten)
    except ValueError:
        return None


def adult_date(birth_date: date) -> date:
    if birth_date.month == 2 and birth_date.day == 29:
        return date(birth_date.year + 18, 3, 1)
    return date(birth_date.year + 18, birth_date.month, birth_date.day)


def normalize_metformin_description(description: str) -> tuple[str, bool]:
    text = " ".join((description or "").lower().split())
    if "metformin" in text:
        return "metformin", True

    text = re.sub(r"\b\d+(?:\.\d+)?(?:\s*(?:mg|mcg|ml|hr|hr\.|hours?))?\b", " ", text)
    text = re.sub(r"\boral\b|\btablet\b|\bcapsule\b|\binjection\b|\bsolution\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = " ".join(text.split())
    return text, False


def convert_hba1c(value: str, unit: str) -> float | None:
    try:
        numeric = float(value.strip())
    except (AttributeError, ValueError):
        return None

    normalized_unit = " ".join(unit.lower().split())
    if normalized_unit == "mmol/mol":
        numeric = numeric * 0.09148 + 2.152
    elif normalized_unit == "%":
        pass
    else:
        return None

    if numeric < 2 or numeric > 20:
        return None
    return numeric


def convert_lab(code: str, value: str, unit: str, canonical: str) -> tuple[float | None, str | None]:
    try:
        numeric = float(value.strip())
    except (AttributeError, ValueError):
        return None, None

    source = " ".join(unit.lower().split())
    target = " ".join(canonical.lower().split())
    if source == target:
        return numeric, canonical

    if code == "2339-0" and {source, target} == {"mg/dl", "mmol/l"}:
        converted = numeric / 18.0182 if source == "mg/dl" else numeric * 18.0182
        return converted, canonical

    if {source, target} == {"u/l", "[iu]/l"}:
        return numeric, canonical
    if {source, target} == {"k/ul", "10*3/ul"}:
        return numeric, canonical
    if {source, target} == {"ml/min", "ml/min/{1.73_m2}"}:
        return numeric, canonical
    if code == "10834-0" and {source, target} == {"g/l", "g/dl"}:
        converted = numeric / 10 if source == "g/l" else numeric * 10
        return converted, canonical

    return None, None
