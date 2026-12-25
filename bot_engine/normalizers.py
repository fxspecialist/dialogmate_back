# File: bot_engine/normalizers.py
from decimal import Decimal, InvalidOperation
import re

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator

PERSIAN_ARABIC_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬",
    "01234567890123456789.,",
)

ARABIC_CHAR_MAP = str.maketrans("يك", "یک")

STRIP_UNIT_RE = re.compile(
    r"(€|\$|£|\beur\b|\beuro\b|\busd\b|\bchf\b|یورو|تومان|متر)",
    re.IGNORECASE,
)

PHONE_SEPARATOR_RE = re.compile(r"[\s\-\(\)\./]+")
E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
EMAIL_VALIDATOR = EmailValidator()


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


def normalize_email(raw_text: str) -> str | None:
    candidate = (raw_text or "").strip().lower()
    if not candidate or len(candidate) > 254:
        return None
    try:
        EMAIL_VALIDATOR(candidate)
    except ValidationError:
        return None
    return candidate


def normalize_phone_e164(
    raw_text: str,
    default_country_code: str = "+49",
) -> str | None:
    if not raw_text or not raw_text.strip():
        return None

    cleaned = normalize_digits(raw_text).strip()
    cleaned = PHONE_SEPARATOR_RE.sub("", cleaned)
    if not cleaned:
        return None

    if cleaned.startswith("00"):
        cleaned = f"+{cleaned[2:]}"
    elif cleaned.startswith("0"):
        prefix = (default_country_code or "+49").strip()
        if not prefix.startswith("+"):
            prefix = f"+{prefix}"
        cleaned = f"{prefix}{cleaned[1:]}"

    if not E164_RE.fullmatch(cleaned):
        return None
    return cleaned


def parse_otp_code(raw_text: str, length: int = 6) -> str | None:
    if not raw_text or not raw_text.strip():
        return None

    cleaned = normalize_digits(raw_text).strip()
    cleaned = re.sub(r"[\s\-]+", "", cleaned)
    if not re.fullmatch(rf"\d{{{length}}}", cleaned):
        return None
    return cleaned
