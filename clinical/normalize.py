import calendar
import re
from datetime import date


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


PACK_NAME_MAP = {
    "camila": "norgestrel",
    "errin": "norethindrone",
    "estrostep fe": "norethindrone / ethinyl estradiol / ferrous fumarate",
    "jolivette": "norethindrone",
    "levora": "levonorgestrel / ethinyl estradiol",
    "natazia": "estradiol valerate / dienogest",
    "norinyl 1+50": "norethindrone / ethinyl estradiol",
    "ortho tri-cyclen": "norgestimate / ethinyl estradiol",
    "seasonique": "levonorgestrel / ethinyl estradiol",
    "trinessa": "norgestimate / ethinyl estradiol",
    "yaz": "drospirenone / ethinyl estradiol",
    "kyleena": "levonorgestrel",
    "mirena": "levonorgestrel",
    "liletta": "levonorgestrel",
    "nuvaring": "etonogestrel / ethinyl estradiol",
}

FORM_WORDS = (
    "extended release",
    "delayed release",
    "chewable",
    "oral",
    "tablet",
    "capsule",
    "injection",
    "injectable",
    "solution",
    "suspension",
    "cream",
    "inhalant",
    "inhalation",
    "metered dose inhaler",
    "dry powder inhaler",
    "prefilled syringe",
    "pen injector",
    "transdermal system",
    "transdermal patch",
    "topical",
    "drug implant",
    "intrauterine system",
    "vaginal ring",
    "mucosal spray",
    "auto-injector",
    "auto injector",
    "day pack",
    "28 day pack",
    "21 day",
    "91 day",
)


def _clean_component(component: str) -> str:
    text = " ".join(component.strip().lower().split())
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"\([^)]*\)", lambda match: match.group(0)[1:-1] if "dornase" in match.group(0).lower() else " ", text)
    text = re.sub(r"(?i)^abuse[- ]deterrent\s+", "", text)
    text = re.sub(r"(?i)^(?:\d+(?:\.\d+)?\s*(?:ml|actuat|hr|hr\.|mg|unt)\s+)+", "", text)
    text = re.sub(r"(?i)^nda\d+(?:\s+\d+(?:\.\d+)?\s*(?:actuat|ml))?\s+", "", text)

    strength = re.search(
        r"\b\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?\s*"
        r"(?:mg|mcg|ug|unt|ml|hr|actuat|pg|mciu|m[cil]?|units?)(?:\s*/\s*[a-z0-9_.{}]+)?\b",
        text,
        flags=re.I,
    )
    if strength:
        text = text[:strength.start()].strip()

    text = re.sub(r"(?i)\b(?:macrocrystals|modified)\b", "", text)
    text = re.sub(r"(?i)\b(?:sodium chloride)\b", "sodium chloride", text)
    text = re.sub(r"(?i)\b(?:\d+(?:\.\d+)?\s*(?:day|hr|mg|ml|unt|actuat)\s*)+$", "", text)

    for form in sorted(FORM_WORDS, key=len, reverse=True):
        pattern = r"(?i)\b" + re.escape(form).replace(r"\ ", r"\s+") + r"\b"
        text = re.sub(pattern, " ", text)

    text = re.sub(r"[^a-z0-9+]+", " ", text)
    text = " ".join(text.split())
    return text


def derive_generic_drug_name(description: str) -> str:
    raw = " ".join((description or "").strip().split())
    if not raw:
        return ""

    lower = raw.lower()
    for brand, generic in PACK_NAME_MAP.items():
        if lower.startswith(brand):
            return generic

    if lower.startswith("pulmozyme"):
        return "dornase alfa"

    raw = re.sub(r"\[[^\]]*\]", " ", raw)
    raw = re.sub(r"\b(?:nda\d+\s*)", " ", raw, flags=re.I)
    raw = re.sub(r"(?i)^24hr\s+", "", raw)

    protected = re.sub(
        r"(?i)(mg|mcg|unt|ml|mciu|mg)\s*/\s*(ml|hr|actuat|m2)",
        lambda match: match.group(1) + "__SLASH__" + match.group(2),
        raw,
    )
    parts = re.split(r"\s*/\s*", protected)
    names = []
    for part in parts:
        part = part.replace("__SLASH__", "/")
        name = _clean_component(part)
        if name:
            names.append(name)

    generic = " / ".join(dict.fromkeys(names))
    return generic

def normalize_metformin_description(description: str) -> tuple[str, bool]:
    generic = derive_generic_drug_name(description)
    metformin = "metformin" in generic
    if metformin:
        generic = "metformin"
    return generic, metformin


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
