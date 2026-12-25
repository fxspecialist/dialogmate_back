# File: tenancy/blueprints.py
import json
from pathlib import Path
import re
from typing import Any

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connections

from catalog.models import MenuNode, Offering
from tenancy.models import Tenant
from tenancy.schema import tenant_schema_context

BLUEPRINT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,60}$")
ATTR_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
ALLOWED_INDEX_CASTS = {"numeric", "integer", "text"}


def get_blueprints_dir() -> Path:
    return Path(settings.BASE_DIR) / "blueprints"


def load_blueprint(blueprint_id: str) -> dict[str, Any]:
    if not isinstance(blueprint_id, str) or not BLUEPRINT_ID_RE.match(blueprint_id):
        raise ValueError(
            "Blueprint ID must match '^[a-z][a-z0-9_]{1,60}$'."
        )

    path = get_blueprints_dir() / f"{blueprint_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Blueprint file not found: {path}")

    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    if not isinstance(data, dict):
        raise ValueError("Blueprint JSON root must be an object.")
    if data.get("blueprint_id") != blueprint_id:
        raise ValueError(
            f"Blueprint file '{blueprint_id}.json' has mismatched blueprint_id."
        )
    return data


def _merge_unique_list(existing: list[str], incoming: list[str]) -> list[str]:
    result = list(existing)
    seen = set(result)
    for item in incoming:
        if isinstance(item, str) and item and item not in seen:
            result.append(item)
            seen.add(item)
    return result


def _ensure_attribute_indexes(
    schema_name: str,
    index_specs: list[dict[str, Any]],
    *,
    using: str = DEFAULT_DB_ALIAS,
) -> int:
    if not index_specs:
        return 0

    conn = connections[using]
    quoted_schema = conn.ops.quote_name(schema_name)
    quoted_table = conn.ops.quote_name(Offering._meta.db_table)
    created_count = 0

    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s)",
            [f"{schema_name}.{Offering._meta.db_table}"],
        )
        if cursor.fetchone()[0] is None:
            return 0

        for spec in index_specs:
            if not isinstance(spec, dict):
                raise ValueError("Each attribute_indexes entry must be an object.")

            key = spec.get("key", "")
            cast = spec.get("cast", "text")
            if not isinstance(key, str) or not ATTR_KEY_RE.match(key):
                raise ValueError(f"Invalid attribute index key: {key!r}")
            if cast not in ALLOWED_INDEX_CASTS:
                raise ValueError(f"Unsupported attribute index cast: {cast!r}")

            index_name = conn.ops.quote_name(f"idx_offering_attr_{key}_{cast}")
            if cast == "text":
                expr = f"((attributes ->> '{key}'))"
            else:
                expr = f"(((attributes ->> '{key}')::{cast}))"

            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} "
                f"ON {quoted_schema}.{quoted_table} {expr}"
            )
            created_count += 1

    return created_count


def apply_blueprint(
    tenant: Tenant,
    blueprint_id: str,
    *,
    overwrite: bool = False,
    using: str = DEFAULT_DB_ALIAS,
) -> dict[str, int]:
    blueprint = load_blueprint(blueprint_id)
    incoming_caps = blueprint.get("capabilities") or []
    incoming_lexicon = blueprint.get("lexicon") or {}
    node_specs = blueprint.get("menu_nodes") or []
    index_specs = blueprint.get("attribute_indexes") or []

    nodes_created = 0
    nodes_updated = 0

    with tenant_schema_context(tenant.schema_name, using=using):
        locked_tenant = (
            Tenant.objects.using(using)
            .select_for_update()
            .get(pk=tenant.pk)
        )

        config = dict(locked_tenant.config or {})
        existing_caps = config.get("capabilities") or []
        config["capabilities"] = _merge_unique_list(existing_caps, incoming_caps)

        existing_lexicon = dict(config.get("lexicon") or {})
        for key, value in incoming_lexicon.items():
            if overwrite or key not in existing_lexicon:
                existing_lexicon[key] = value
        config["lexicon"] = existing_lexicon

        config.setdefault("privacy_policy_url", "")
        applied = config.get("applied_blueprints") or []
        config["applied_blueprints"] = _merge_unique_list(applied, [blueprint_id])

        locked_tenant.config = config
        locked_tenant.save(update_fields=["config", "updated_at"])

        node_map: dict[str, MenuNode] = {}
        created_codes: set[str] = set()

        for spec in node_specs:
            code = spec["code"]
            defaults = {
                "title": spec["title"],
                "body": spec.get("body", ""),
                "node_type": spec.get("node_type", MenuNode.NodeType.MENU),
                "category_slug": spec.get("category_slug", ""),
                "required_capability": spec.get("required_capability", ""),
                "config": spec.get("config") or {},
                "sort_order": spec.get("sort_order", 0),
                "is_active": spec.get("is_active", True),
            }

            if overwrite:
                node, created = MenuNode.objects.using(using).update_or_create(
                    code=code,
                    defaults=defaults,
                )
                if created:
                    nodes_created += 1
                    created_codes.add(code)
                else:
                    nodes_updated += 1
            else:
                node, created = MenuNode.objects.using(using).get_or_create(
                    code=code,
                    defaults=defaults,
                )
                if created:
                    nodes_created += 1
                    created_codes.add(code)

            node_map[code] = node

        # Resolve parent links in a second pass so menu_nodes order in JSON is flexible.
        for spec in node_specs:
            code = spec["code"]
            parent_code = spec.get("parent_code")
            if not parent_code:
                continue

            if not overwrite and code not in created_codes:
                continue

            parent_node = node_map.get(parent_code)
            if parent_node is None:
                parent_node = MenuNode.objects.using(using).filter(code=parent_code).first()
            if parent_node is None:
                raise ValueError(
                    f"MenuNode '{code}' references unknown parent_code '{parent_code}'."
                )

            node = node_map[code]
            if node.parent_id != parent_node.id:
                node.parent = parent_node
                node.save(update_fields=["parent", "updated_at"])

        indexes_ensured = _ensure_attribute_indexes(
            tenant.schema_name,
            index_specs,
            using=using,
        )

    tenant.refresh_from_db(using=using)
    return {
        "nodes_created": nodes_created,
        "nodes_updated": nodes_updated,
        "indexes_ensured": indexes_ensured,
    }
