# File: bot_engine/flows.py
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bot_engine.lexicon import LexiconResolver
from bot_engine.normalizers import decimal_to_json_number, parse_numeric_input
from catalog.formatters import format_active_filters_banner
from catalog.models import MenuNode
from catalog.query import get_distinct_filter_options
from channels.adapters.base import CanonicalResponse

ALL_OPTION_ID = "__all__"
DEFAULT_FILTER_FLOW_SCREEN = "FILTER_SCREEN"
FILTER_TOKEN_PREFIX = "flt:"


@dataclass(frozen=True)
class FlowConfig:
    flow_id: str
    screen: str = DEFAULT_FILTER_FLOW_SCREEN
    cta: str = ""
    mode: str = ""
    header: str = ""
    footer: str = ""


def _parse_flow_entry(raw: Any) -> FlowConfig | None:
    if isinstance(raw, str) and raw.strip():
        return FlowConfig(flow_id=raw.strip())
    if isinstance(raw, Mapping):
        flow_id = str(raw.get("flow_id") or "").strip()
        if not flow_id:
            return None
        return FlowConfig(
            flow_id=flow_id,
            screen=str(raw.get("screen") or DEFAULT_FILTER_FLOW_SCREEN).strip(),
            cta=str(raw.get("cta") or "").strip(),
            mode=str(raw.get("mode") or "").strip(),
            header=str(raw.get("header") or "").strip(),
            footer=str(raw.get("footer") or "").strip(),
        )
    return None


def resolve_filter_flow_config(
    node: MenuNode,
    tenant_config: Mapping[str, Any] | None,
) -> FlowConfig | None:
    node_config = node.config if isinstance(node.config, Mapping) else {}
    for candidate in (
        node_config.get("whatsapp_flow"),
        node_config.get("whatsapp_flow_id"),
    ):
        resolved = _parse_flow_entry(candidate)
        if resolved is not None:
            return resolved

    tenant_flows = (tenant_config or {}).get("whatsapp_flows")
    if isinstance(tenant_flows, Mapping):
        for key in (node.code, "catalog_filter"):
            resolved = _parse_flow_entry(tenant_flows.get(key))
            if resolved is not None:
                return resolved

    return None


def build_filter_flow_data(
    node: MenuNode,
    active_filters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    active = active_filters or {}
    raw_filters = (node.config or {}).get("filters") or []
    data: dict[str, Any] = {}

    for flt in raw_filters:
        if not isinstance(flt, Mapping) or not flt.get("key"):
            continue
        key = str(flt["key"])
        input_type = str(flt.get("input_type") or "text")

        if input_type == "dynamic_enum":
            options = get_distinct_filter_options(node, dict(flt), limit=20)
            data[f"show_{key}"] = len(options) >= 2
            # Always include an "all" entry so Meta Flow Dropdown data-source is never empty.
            data[f"{key}_options"] = [
                {"id": ALL_OPTION_ID, "title": "همه موارد"},
                *[{"id": opt, "title": opt} for opt in options],
            ]
            current_val = active.get(key)
            data[f"initial_{key}"] = (
                str(current_val)
                if current_val is not None and str(current_val) in options
                else ALL_OPTION_ID
            )
        else:
            current_val = active.get(key)
            data[f"initial_{key}"] = (
                "" if current_val in (None, "") else str(current_val)
            )

    return data


def build_filter_flow_response(
    *,
    recipient_id: str,
    node: MenuNode,
    active_filters: Mapping[str, Any] | None,
    tenant_config: Mapping[str, Any] | None,
) -> CanonicalResponse | None:
    flow_cfg = resolve_filter_flow_config(node, tenant_config)
    if flow_cfg is None:
        return None

    lexicon = LexiconResolver.for_node(dict(tenant_config or {}), node)
    banner = format_active_filters_banner(node, dict(active_filters or {}))
    prompt = "برای اعمال هم‌زمان فیلترهای جستجو، دکمه زیر را لمس کنید:"
    body_text = f"{banner}\n{prompt}" if banner else prompt

    flow_payload: dict[str, Any] = {
        "version": "3",
        "flow_id": flow_cfg.flow_id,
        "flow_token": f"{FILTER_TOKEN_PREFIX}{node.code}",
        "cta": flow_cfg.cta or lexicon.get("filters_btn"),
        "action": "navigate",
        "action_payload": {
            "screen": flow_cfg.screen,
            "data": build_filter_flow_data(node, active_filters),
        },
    }
    if flow_cfg.mode:
        flow_payload["mode"] = flow_cfg.mode
    if flow_cfg.header:
        flow_payload["header"] = flow_cfg.header
    if flow_cfg.footer:
        flow_payload["footer"] = flow_cfg.footer

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=body_text,
        flow=flow_payload,
    )


def extract_catalog_node_from_flow_token(
    form_data: Mapping[str, Any] | None,
) -> str | None:
    if not isinstance(form_data, Mapping):
        return None
    token = str(form_data.get("flow_token") or "").strip()
    if not token.startswith(FILTER_TOKEN_PREFIX):
        return None
    node_code = token[len(FILTER_TOKEN_PREFIX) :].split(":", 1)[0].strip()
    return node_code or None


def parse_filter_flow_submission(
    node: MenuNode,
    form_data: Mapping[str, Any],
    *,
    existing_filters: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    raw_clear = form_data.get("clear_filters")
    if raw_clear in (True, "true", "True", "1", 1):
        return {}, []

    updated = dict(existing_filters or {})
    invalid_labels: list[str] = []
    raw_filters = (node.config or {}).get("filters") or []

    for flt in raw_filters:
        if not isinstance(flt, Mapping) or not flt.get("key"):
            continue
        key = str(flt["key"])
        if key not in form_data:
            continue

        raw_value = form_data.get(key)
        text_value = "" if raw_value is None else str(raw_value).strip()
        if not text_value or text_value == ALL_OPTION_ID:
            updated.pop(key, None)
            continue

        input_type = str(flt.get("input_type") or "text")
        if input_type == "number":
            parsed_num = parse_numeric_input(text_value)
            if parsed_num is None:
                invalid_labels.append(str(flt.get("label") or key))
                continue
            updated[key] = decimal_to_json_number(parsed_num)
        else:
            updated[key] = text_value[:100]

    return updated, invalid_labels
