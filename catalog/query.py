# File: catalog/query.py
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from django.db.models import DecimalField, Q, QuerySet
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from django.utils.dateparse import parse_datetime

from catalog.models import MenuNode, Offering

DEFAULT_PAGE_SIZE = 5
ALLOWED_COLUMN_TARGETS = frozenset(
    {"base_price", "pricing_model", "currency", "fulfillment_mode"}
)
ALLOWED_OPERATORS = frozenset({"eq", "lte", "gte", "icontains"})
ATTR_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


@dataclass(frozen=True)
class PageResult:
    items: list[Offering]
    has_more: bool
    next_cursor: dict[str, Any] | None


def _to_decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _apply_single_filter(
    qs: QuerySet[Offering],
    *,
    target: str,
    op: str,
    value: Any,
    input_type: str = "text",
) -> QuerySet[Offering]:
    if op not in ALLOWED_OPERATORS or value is None or value == "":
        return qs

    if target.startswith("col."):
        col_name = target[4:]
        if col_name not in ALLOWED_COLUMN_TARGETS:
            return qs

        resolved_value: Any = value
        if input_type == "number" or col_name == "base_price":
            numeric_value = _to_decimal(value)
            if numeric_value is None:
                return qs
            resolved_value = numeric_value

        if op == "eq":
            return qs.filter(**{col_name: resolved_value})
        return qs.filter(**{f"{col_name}__{op}": resolved_value})

    if target.startswith("attr."):
        attr_key = target[5:]
        if not ATTR_KEY_RE.match(attr_key):
            return qs

        if input_type == "number" and op in ("eq", "lte", "gte"):
            numeric_value = _to_decimal(value)
            if numeric_value is None:
                return qs
            alias = f"_flt_num_{attr_key}"
            qs = qs.annotate(
                **{
                    alias: Cast(
                        KeyTextTransform(attr_key, "attributes"),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )
                }
            )
            if op == "eq":
                return qs.filter(**{alias: numeric_value})
            return qs.filter(**{f"{alias}__{op}": numeric_value})

        if op == "eq":
            # Uses the jsonb_path_ops GIN index on Offering.attributes.
            return qs.filter(attributes__contains={attr_key: value})

        if op == "icontains":
            alias = f"_flt_txt_{attr_key}"
            qs = qs.annotate(**{alias: KeyTextTransform(attr_key, "attributes")})
            return qs.filter(**{f"{alias}__icontains": str(value)})

    return qs


def _apply_preset_filters(
    qs: QuerySet[Offering],
    preset_filters: dict[str, Any] | None,
) -> QuerySet[Offering]:
    if not isinstance(preset_filters, dict):
        return qs

    for raw_key, value in preset_filters.items():
        if value is None or value == "":
            continue
        if raw_key.startswith(("col.", "attr.")):
            target = raw_key
        else:
            target = f"attr.{raw_key}"
        qs = _apply_single_filter(qs, target=target, op="eq", value=value)
    return qs


def build_base_queryset(node: MenuNode) -> QuerySet[Offering]:
    qs = Offering.objects.filter(status=Offering.Status.ACTIVE)
    if node.category_slug:
        qs = qs.filter(category_slug=node.category_slug)

    preset_filters = (node.config or {}).get("preset_filters")
    return _apply_preset_filters(qs, preset_filters)


def category_has_active_offerings(
    category_slug: str,
    preset_filters: dict[str, Any] | None = None,
) -> bool:
    qs = Offering.objects.filter(
        status=Offering.Status.ACTIVE,
        category_slug=category_slug,
    )
    qs = _apply_preset_filters(qs, preset_filters)
    return qs.exists()


def query_offerings_page(
    node: MenuNode,
    active_filters: dict[str, Any] | None = None,
    cursor: dict[str, Any] | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> PageResult:
    qs = build_base_queryset(node)
    raw_filters = (node.config or {}).get("filters") or []
    filter_defs = {
        flt["key"]: flt
        for flt in raw_filters
        if isinstance(flt, dict) and flt.get("key")
    }

    for key, value in (active_filters or {}).items():
        flt = filter_defs.get(key)
        if not flt:
            continue
        qs = _apply_single_filter(
            qs,
            target=str(flt.get("target") or ""),
            op=str(flt.get("op") or "eq"),
            value=value,
            input_type=str(flt.get("input_type") or "text"),
        )

    qs = qs.order_by("-published_at", "-id")

    if isinstance(cursor, dict):
        raw_dt = cursor.get("last_published_at")
        raw_id = cursor.get("last_id")
        parsed_dt = parse_datetime(raw_dt) if isinstance(raw_dt, str) else None
        if parsed_dt is not None and raw_id is not None:
            try:
                last_id = int(raw_id)
            except (TypeError, ValueError):
                last_id = None
            if last_id is not None:
                qs = qs.filter(
                    Q(published_at__lt=parsed_dt)
                    | Q(published_at=parsed_dt, id__lt=last_id)
                )

    rows = list(qs[: page_size + 1])
    has_more = len(rows) > page_size
    items = rows[:page_size]

    next_cursor: dict[str, Any] | None = None
    if has_more and items:
        last_item = items[-1]
        next_cursor = {
            "last_published_at": last_item.published_at.isoformat(),
            "last_id": last_item.id,
        }

    return PageResult(items=items, has_more=has_more, next_cursor=next_cursor)


def get_distinct_filter_options(
    node: MenuNode,
    filter_def: dict[str, Any],
    limit: int = 20,
) -> list[str]:
    target = str(filter_def.get("target") or "")
    qs = build_base_queryset(node)

    if target.startswith("attr."):
        attr_key = target[5:]
        if not ATTR_KEY_RE.match(attr_key):
            return []
        values = (
            qs.annotate(_opt=KeyTextTransform(attr_key, "attributes"))
            .exclude(_opt__isnull=True)
            .exclude(_opt="")
            .values_list("_opt", flat=True)
            .distinct()
            .order_by("_opt")[:limit]
        )
        return [str(val) for val in values]

    if target.startswith("col."):
        col_name = target[4:]
        if col_name not in ALLOWED_COLUMN_TARGETS:
            return []
        values = (
            qs.exclude(**{f"{col_name}__isnull": True})
            .exclude(**{col_name: ""})
            .values_list(col_name, flat=True)
            .distinct()
            .order_by(col_name)[:limit]
        )
        return [str(val) for val in values]

    return []
