# File: bot_engine/normalizers.py
from decimal import Decimal, InvalidOperation
import re

PERSIAN_ARABIC_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬",
    "01234567890123456789.,",
)

ARABIC_CHAR_MAP = str.maketrans("يك", "یک")

STRIP_UNIT_RE = re.compile(
    r"(€|\$|£|\beur\b|\beuro\b|\busd\b|\bchf\b|یورو|تومان|متر)",
    re.IGNORECASE,
)


def normalize_digits(raw_text: str) -> str:
    return (raw_text or "").translate(PERSIAN_ARABIC_DIGITS)


def normalize_command_text(raw_text: str) -> str:
    text = normalize_digits(raw_text).translate(ARABIC_CHAR_MAP)
    return " ".join(text.strip().lower().split())


def parse_numeric_input(raw_text: str) -> Decimal | None:
    if not raw_text or not raw_text.strip():
        return None

    cleaned = normalize_digits(raw_text).strip()
    cleaned = STRIP_UNIT_RE.sub("", cleaned)
    cleaned = cleaned.replace(" ", "").replace("_", "")

    multiplier = Decimal("1")
    lower = cleaned.lower()
    if lower.endswith("k"):
        multiplier = Decimal("1000")
        cleaned = cleaned[:-1]
    elif lower.endswith("m"):
        multiplier = Decimal("1000000")
        cleaned = cleaned[:-1]

    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) <= 2:
            cleaned = f"{parts[0]}.{parts[1]}"
        else:
            cleaned = "".join(parts)

    if not re.fullmatch(r"\d+(\.\d+)?", cleaned):
        return None

    try:
        value = Decimal(cleaned) * multiplier
    except (InvalidOperation, ValueError):
        return None

    if value < 0:
        return None
    return value


def decimal_to_json_number(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value)
