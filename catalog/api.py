# File: catalog/api.py
from datetime import timezone as dt_timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import validate_slug
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET, require_http_methods

from catalog.booking import format_booking_slot_local
from catalog.formatters import format_price
from catalog.models import Interaction, MenuNode, Offering
from tenancy.api_auth import (
    ADMIN_TENANT_ROLES,
    ALL_TENANT_ROLES,
    parse_json_body,
    parse_pagination,
    require_tenant_api,
)

ALLOWED_MEDIA_TYPES = frozenset({"image", "document", "video"})
MEDIA_SOURCE_KEYS = ("url", "wa_media_id", "tg_file_id", "ig_attachment_id")

OFFERING_WRITABLE_FIELDS = frozenset(
    {
        "category_slug",
        "title",
        "summary",
        "description",
        "base_price",
        "pricing_model",
        "currency",
        "fulfillment_mode",
        "status",
        "attributes",
        "media",
        "published_at",
    }
)

MENU_NODE_WRITABLE_FIELDS = frozenset(
    {"title", "body", "sort_order", "is_active", "config"}
)

INTERACTION_WRITABLE_FIELDS = frozenset({"status", "staff_note"})


def _serialize_offering(offering: Offering) -> dict[str, Any]:
    return {
        "id": offering.id,
        "category_slug": offering.category_slug,
        "title": offering.title,
        "summary": offering.summary,
        "description": offering.description,
        "base_price": (
            f"{offering.base_price:.2f}" if offering.base_price is not None else None
        ),
        "formatted_price": format_price(offering),
        "pricing_model": offering.pricing_model,
        "currency": offering.currency,
        "fulfillment_mode": offering.fulfillment_mode,
        "status": offering.status,
        "attributes": dict(offering.attributes or {}),
        "media": list(offering.media or []),
        "published_at": offering.published_at.isoformat() if offering.published_at else None,
        "created_at": offering.created_at.isoformat(),
        "updated_at": offering.updated_at.isoformat(),
    }


def _serialize_menu_node(node: MenuNode) -> dict[str, Any]:
    return {
        "id": node.id,
        "parent_id": node.parent_id,
        "parent_code": node.parent.code if node.parent_id and node.parent else None,
        "code": node.code,
        "title": node.title,
        "body": node.body,
        "node_type": node.node_type,
        "category_slug": node.category_slug,
        "required_capability": node.required_capability,
        "config": dict(node.config or {}),
        "sort_order": node.sort_order,
        "is_active": node.is_active,
        "created_at": node.created_at.isoformat(),
        "updated_at": node.updated_at.isoformat(),
    }


def _serialize_interaction(interaction: Interaction) -> dict[str, Any]:
    rng = interaction.slot_range
    slot_start = rng.lower.isoformat() if rng is not None and rng.lower is not None else None
    slot_end = rng.upper.isoformat() if rng is not None and rng.upper is not None else None
    formatted_slot = None
    if rng is not None and rng.lower is not None and rng.upper is not None:
        tz_name = str((interaction.payload or {}).get("timezone") or "Europe/Berlin")
        formatted_slot = format_booking_slot_local(rng.lower, rng.upper, tz_name=tz_name)

    return {
        "id": interaction.id,
        "kind": interaction.kind,
        "status": interaction.status,
        "resource_key": interaction.resource_key,
        "slot_start": slot_start,
        "slot_end": slot_end,
        "formatted_slot": formatted_slot,
        "payload": dict(interaction.payload or {}),
        "contact": {
            "id": interaction.contact_id,
            "full_name": interaction.contact.full_name,
            "phone": interaction.contact.phone,
            "email": interaction.contact.email,
        },
        "offering": (
            {
                "id": interaction.offering_id,
                "title": interaction.offering.title,
                "category_slug": interaction.offering.category_slug,
            }
            if interaction.offering is not None
            else None
        ),
        "created_at": interaction.created_at.isoformat(),
        "updated_at": interaction.updated_at.isoformat(),
    }


def _parse_base_price(raw_value: Any) -> tuple[Decimal | None, str | None]:
    if raw_value is None or raw_value == "":
        return None, None
    if isinstance(raw_value, bool):
        return None, "base_price must be a non-negative number."
    try:
        dec = Decimal(str(raw_value))
    except (InvalidOperation, TypeError, ValueError):
        return None, "base_price must be a valid decimal number."
    if not dec.is_finite() or dec < 0:
        return None, "base_price must be a non-negative number."
    dec = dec.quantize(Decimal("0.01"))
    if dec >= Decimal("1000000000000.00"):
        return None, "base_price exceeds maximum allowed value."
    return dec, None


def _validate_media_list(raw_media: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
    if raw_media is None:
        return [], None
    if not isinstance(raw_media, list):
        return None, "media must be a JSON array."

    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_media, start=1):
        if not isinstance(item, dict):
            return None, f"media item #{idx} must be a JSON object."
        media_type = str(item.get("type") or "image").strip().lower()
        if media_type not in ALLOWED_MEDIA_TYPES:
            return (
                None,
                f"Invalid media type in item #{idx}: '{media_type}'.",
            )
        has_source = any(
            isinstance(item.get(key), str) and item.get(key).strip()
            for key in MEDIA_SOURCE_KEYS
        )
        if not has_source:
            return (
                None,
                f"media item #{idx} must include url or a channel media ID.",
            )
        cleaned.append(dict(item))
    return cleaned, None


def _validate_offering_payload(
    data: dict[str, Any],
    *,
    partial: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    disallowed = sorted(set(data.keys()) - OFFERING_WRITABLE_FIELDS)
    if disallowed:
        return None, f"Unsupported offering fields: {', '.join(disallowed)}."

    cleaned: dict[str, Any] = {}

    if not partial or "category_slug" in data:
        slug = str(data.get("category_slug") or "").strip()
        if not slug or len(slug) > 64:
            return None, "category_slug is required and must be at most 64 characters."
        try:
            validate_slug(slug)
        except ValidationError:
            return None, "category_slug must be a valid slug."
        cleaned["category_slug"] = slug

    if not partial or "title" in data:
        title = str(data.get("title") or "").strip()
        if not title or len(title) > 150:
            return None, "title is required and must be at most 150 characters."
        cleaned["title"] = title

    if "summary" in data:
        summary = "" if data["summary"] is None else str(data["summary"]).strip()
        if len(summary) > 255:
            return None, "summary must be at most 255 characters."
        cleaned["summary"] = summary

    if "description" in data:
        cleaned["description"] = (
            "" if data["description"] is None else str(data["description"])
        )

    if "base_price" in data:
        price, err = _parse_base_price(data["base_price"])
        if err:
            return None, err
        cleaned["base_price"] = price

    if "pricing_model" in data:
        pricing_model = str(data["pricing_model"] or "").strip()
        if pricing_model not in Offering.PricingModel.values:
            return None, f"Invalid pricing_model: '{pricing_model}'."
        cleaned["pricing_model"] = pricing_model

    if "currency" in data:
        currency = str(data["currency"] or "").strip().upper()
        if not currency or len(currency) > 8:
            return None, "currency must be a 1-8 character currency code."
        cleaned["currency"] = currency

    if "fulfillment_mode" in data:
        mode = str(data["fulfillment_mode"] or "").strip()
        if mode not in Offering.FulfillmentMode.values:
            return None, f"Invalid fulfillment_mode: '{mode}'."
        cleaned["fulfillment_mode"] = mode

    if "status" in data:
        status_val = str(data["status"] or "").strip()
        if status_val not in Offering.Status.values:
            return None, f"Invalid status: '{status_val}'."
        cleaned["status"] = status_val

    if "attributes" in data:
        attrs = data["attributes"]
        if attrs is None:
            attrs = {}
        if not isinstance(attrs, dict):
            return None, "attributes must be a JSON object."
        cleaned["attributes"] = attrs

    if "media" in data:
        media, err = _validate_media_list(data["media"])
        if err:
            return None, err
        cleaned["media"] = media

    if "published_at" in data:
        raw_dt = data["published_at"]
        if not isinstance(raw_dt, str) or not raw_dt.strip():
            return None, "published_at must be an ISO-8601 datetime string."
        parsed_dt = parse_datetime(raw_dt.strip())
        if parsed_dt is None:
            return None, "published_at must be a valid ISO-8601 datetime."
        if timezone.is_naive(parsed_dt):
            parsed_dt = timezone.make_aware(parsed_dt, dt_timezone.utc)
        cleaned["published_at"] = parsed_dt

    return cleaned, None


@require_http_methods(["GET", "POST"])
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ADMIN_TENANT_ROLES)
def offerings_collection_view(request: HttpRequest) -> JsonResponse:
    if request.method == "GET":
        qs = Offering.objects.all().order_by("-published_at", "-id")

        category_slug = (request.GET.get("category_slug") or "").strip()
        if category_slug:
            qs = qs.filter(category_slug=category_slug)

        status_val = (request.GET.get("status") or "").strip()
        if status_val:
            qs = qs.filter(status=status_val)

        fulfillment_mode = (request.GET.get("fulfillment_mode") or "").strip()
        if fulfillment_mode:
            qs = qs.filter(fulfillment_mode=fulfillment_mode)

        search = (request.GET.get("q") or "").strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(summary__icontains=search)
                | Q(description__icontains=search)
            )

        limit, offset = parse_pagination(request)
        total = qs.count()
        items = list(qs[offset : offset + limit])
        return JsonResponse(
            {
                "count": total,
                "limit": limit,
                "offset": offset,
                "results": [_serialize_offering(item) for item in items],
            },
            status=200,
        )

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    cleaned, err = _validate_offering_payload(data, partial=False)
    if err or cleaned is None:
        return JsonResponse({"detail": err}, status=400)

    offering = Offering.objects.create(**cleaned)
    return JsonResponse(_serialize_offering(offering), status=201)


@require_http_methods(["GET", "PATCH", "DELETE"])
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ADMIN_TENANT_ROLES)
def offering_detail_view(request: HttpRequest, offering_id: int) -> HttpResponse:
    offering = Offering.objects.filter(pk=offering_id).first()
    if offering is None:
        return JsonResponse({"detail": "Offering not found."}, status=404)

    if request.method == "GET":
        return JsonResponse(_serialize_offering(offering), status=200)

    if request.method == "DELETE":
        offering.delete()
        return HttpResponse(status=204)

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    cleaned, err = _validate_offering_payload(data, partial=True)
    if err or cleaned is None:
        return JsonResponse({"detail": err}, status=400)

    if cleaned:
        for field_name, value in cleaned.items():
            setattr(offering, field_name, value)
        offering.save(update_fields=[*cleaned.keys(), "updated_at"])

    return JsonResponse(_serialize_offering(offering), status=200)


@require_GET
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ADMIN_TENANT_ROLES)
def menu_nodes_collection_view(request: HttpRequest) -> JsonResponse:
    qs = MenuNode.objects.select_related("parent").order_by("parent_id", "sort_order", "id")

    node_type = (request.GET.get("node_type") or "").strip()
    if node_type:
        qs = qs.filter(node_type=node_type)

    raw_active = (request.GET.get("is_active") or "").strip().lower()
    if raw_active in ("true", "1"):
        qs = qs.filter(is_active=True)
    elif raw_active in ("false", "0"):
        qs = qs.filter(is_active=False)

    parent_code = (request.GET.get("parent_code") or "").strip()
    if parent_code:
        qs = qs.filter(parent__code=parent_code)

    nodes = list(qs)
    return JsonResponse(
        {
            "count": len(nodes),
            "results": [_serialize_menu_node(node) for node in nodes],
        },
        status=200,
    )


@require_http_methods(["GET", "PATCH"])
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ADMIN_TENANT_ROLES)
def menu_node_detail_view(request: HttpRequest, node_id: int) -> JsonResponse:
    node = MenuNode.objects.select_related("parent").filter(pk=node_id).first()
    if node is None:
        return JsonResponse({"detail": "Menu node not found."}, status=404)

    if request.method == "GET":
        return JsonResponse(_serialize_menu_node(node), status=200)

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    disallowed = sorted(set(data.keys()) - MENU_NODE_WRITABLE_FIELDS)
    if disallowed:
        return JsonResponse(
            {
                "detail": "Unsupported or protected menu node fields.",
                "fields": disallowed,
            },
            status=400,
        )

    updated_fields: list[str] = []

    if "title" in data:
        title = str(data["title"] or "").strip()
        if not title or len(title) > 120:
            return JsonResponse(
                {"detail": "title is required and must be at most 120 characters."},
                status=400,
            )
        node.title = title
        updated_fields.append("title")

    if "body" in data:
        node.body = "" if data["body"] is None else str(data["body"])
        updated_fields.append("body")

    if "sort_order" in data:
        sort_order = data["sort_order"]
        if (
            isinstance(sort_order, bool)
            or not isinstance(sort_order, int)
            or sort_order < 0
            or sort_order > 32767
        ):
            return JsonResponse(
                {"detail": "sort_order must be an integer between 0 and 32767."},
                status=400,
            )
        node.sort_order = sort_order
        updated_fields.append("sort_order")

    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            return JsonResponse(
                {"detail": "is_active must be a boolean."},
                status=400,
            )
        node.is_active = data["is_active"]
        updated_fields.append("is_active")

    if "config" in data:
        cfg = data["config"]
        if cfg is None:
            cfg = {}
        if not isinstance(cfg, dict):
            return JsonResponse(
                {"detail": "config must be a JSON object."},
                status=400,
            )
        node.config = cfg
        updated_fields.append("config")

    if updated_fields:
        node.save(update_fields=[*updated_fields, "updated_at"])

    return JsonResponse(_serialize_menu_node(node), status=200)


@require_GET
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ALL_TENANT_ROLES)
def interactions_collection_view(request: HttpRequest) -> JsonResponse:
    qs = Interaction.objects.select_related("contact", "offering").order_by(
        "-created_at", "-id"
    )

    kind = (request.GET.get("kind") or "").strip()
    if kind:
        qs = qs.filter(kind=kind)

    status_val = (request.GET.get("status") or "").strip()
    if status_val:
        qs = qs.filter(status=status_val)

    resource_key = (request.GET.get("resource_key") or "").strip()
    if resource_key:
        qs = qs.filter(resource_key=resource_key)

    raw_offering_id = (request.GET.get("offering_id") or "").strip()
    if raw_offering_id:
        try:
            qs = qs.filter(offering_id=int(raw_offering_id))
        except ValueError:
            return JsonResponse({"detail": "offering_id must be an integer."}, status=400)

    raw_contact_id = (request.GET.get("contact_id") or "").strip()
    if raw_contact_id:
        try:
            qs = qs.filter(contact_id=int(raw_contact_id))
        except ValueError:
            return JsonResponse({"detail": "contact_id must be an integer."}, status=400)

    limit, offset = parse_pagination(request)
    total = qs.count()
    items = list(qs[offset : offset + limit])
    return JsonResponse(
        {
            "count": total,
            "limit": limit,
            "offset": offset,
            "results": [_serialize_interaction(item) for item in items],
        },
        status=200,
    )


@require_http_methods(["GET", "PATCH"])
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ALL_TENANT_ROLES)
def interaction_detail_view(request: HttpRequest, interaction_id: int) -> JsonResponse:
    interaction = (
        Interaction.objects.select_related("contact", "offering")
        .filter(pk=interaction_id)
        .first()
    )
    if interaction is None:
        return JsonResponse({"detail": "Interaction not found."}, status=404)

    if request.method == "GET":
        return JsonResponse(_serialize_interaction(interaction), status=200)

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    disallowed = sorted(set(data.keys()) - INTERACTION_WRITABLE_FIELDS)
    if disallowed:
        return JsonResponse(
            {
                "detail": "Unsupported interaction fields.",
                "fields": disallowed,
            },
            status=400,
        )

    updated_fields: list[str] = []

    if "status" in data:
        if interaction.kind == Interaction.Kind.FAVORITE:
            return JsonResponse(
                {"detail": "Favorite interaction status cannot be modified."},
                status=400,
            )
        new_status = str(data["status"] or "").strip()
        if new_status not in Interaction.Status.values:
            return JsonResponse({"detail": f"Invalid status: '{new_status}'."}, status=400)
        interaction.status = new_status
        updated_fields.append("status")

    if "staff_note" in data:
        raw_note = data["staff_note"]
        if raw_note is not None and not isinstance(raw_note, str):
            return JsonResponse({"detail": "staff_note must be a string."}, status=400)
        payload = dict(interaction.payload or {})
        if raw_note and raw_note.strip():
            payload["staff_note"] = raw_note.strip()[:2000]
        else:
            payload.pop("staff_note", None)
        interaction.payload = payload
        updated_fields.append("payload")

    if updated_fields:
        try:
            # Savepoint prevents PostgreSQL GIST exclusion conflicts from poisoning the outer transaction.
            with transaction.atomic():
                interaction.save(update_fields=[*updated_fields, "updated_at"])
        except IntegrityError:
            return JsonResponse(
                {
                    "detail": "Selected time slot conflicts with an existing active booking."
                },
                status=409,
            )

    return JsonResponse(_serialize_interaction(interaction), status=200)
