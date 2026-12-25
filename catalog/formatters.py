# File: catalog/formatters.py
from decimal import Decimal
import re
from typing import Any

from catalog.models import MenuNode, Offering

CURRENCY_SYMBOLS = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
    "CHF": "CHF",
}

DEFAULT_ATTRIBUTE_LABELS = {
    "city": "شهر",
    "rooms": "تعداد اتاق",
    "area_sqm": "متراژ (متر مربع)",
    "year_built": "سال ساخت",
    "floor": "طبقه",
    "yield_pct": "بازدهی سالانه (٪)",
    "units": "تعداد واحد",
}

PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _format_number(value: Decimal | int | float) -> str:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    if dec == dec.to_integral_value():
        return f"{int(dec):,}"
    return f"{dec:,.2f}".rstrip("0").rstrip(".")


def format_price(offering: Offering) -> str:
    if (
        offering.pricing_model == Offering.PricingModel.NEGOTIABLE
        or offering.base_price is None
    ):
        return "توافقی"

    symbol = CURRENCY_SYMBOLS.get(offering.currency.upper(), offering.currency)
    formatted_amount = _format_number(offering.base_price)
    price_str = f"{formatted_amount}{symbol}"

    if offering.pricing_model == Offering.PricingModel.STARTING_FROM:
        return f"از {price_str}"
    if offering.pricing_model == Offering.PricingModel.HOURLY:
        return f"{price_str}/ساعت"
    return price_str


def format_card_description(offering: Offering, card_template: str = "") -> str:
    if not card_template:
        return offering.summary or format_price(offering)

    values: dict[str, Any] = dict(offering.attributes or {})
    values["price"] = format_price(offering)
    values["summary"] = offering.summary
    values["title"] = offering.title

    segments = [seg.strip() for seg in card_template.split("•")]
    rendered_segments: list[str] = []

    for segment in segments:
        if not segment:
            continue
        keys = PLACEHOLDER_RE.findall(segment)
        if any(values.get(key) in (None, "") for key in keys):
            continue
        rendered = segment
        for key in keys:
            raw_val = values[key]
            display_val = (
                _format_number(raw_val)
                if isinstance(raw_val, (Decimal, float))
                else str(raw_val)
            )
            rendered = rendered.replace(f"{{{key}}}", display_val)
        rendered_segments.append(rendered)

    if rendered_segments:
        return " • ".join(rendered_segments)
    return offering.summary or format_price(offering)


def format_filter_value(value: Any, filter_def: dict[str, Any]) -> str:
    if filter_def.get("input_type") == "number":
        try:
            formatted = _format_number(Decimal(str(value)))
        except Exception:
            formatted = str(value)
        unit = str(filter_def.get("unit") or "").upper()
        if unit:
            symbol = CURRENCY_SYMBOLS.get(unit, unit)
            return f"{formatted}{symbol}"
        return formatted
    return str(value)


def format_active_filters_banner(
    node: MenuNode,
    active_filters: dict[str, Any] | None,
) -> str:
    if not active_filters:
        return ""

    raw_filters = (node.config or {}).get("filters") or []
    filter_defs = {
        flt["key"]: flt
        for flt in raw_filters
        if isinstance(flt, dict) and flt.get("key")
    }

    parts: list[str] = []
    for key, value in active_filters.items():
        if value in (None, ""):
            continue
        flt = filter_defs.get(key)
        if not flt:
            continue
        label = str(flt.get("label") or key)
        formatted_val = format_filter_value(value, flt)
        parts.append(f"{label}: {formatted_val}")

    if not parts:
        return ""
    return "فیلترهای فعال: " + " | ".join(parts)


def format_offering_details(
    offering: Offering,
    attribute_labels: dict[str, str] | None = None,
) -> str:
    labels = {**DEFAULT_ATTRIBUTE_LABELS, **(attribute_labels or {})}
    lines = [
        f"*{offering.title}*",
        f"قیمت: {format_price(offering)}",
    ]

    attrs = offering.attributes or {}
    if attrs:
        attr_lines: list[str] = []
        for key, value in attrs.items():
            if value in (None, ""):
                continue
            label = labels.get(key, key)
            attr_lines.append(f"• {label}: {value}")
        if attr_lines:
            lines.append("")
            lines.extend(attr_lines)

    if offering.summary:
        lines.append("")
        lines.append(offering.summary)

    if offering.description:
        lines.append("")
        lines.append(offering.description)

    return "\n".join(lines).strip()
