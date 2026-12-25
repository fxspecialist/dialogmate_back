# File: bot_engine/api.py
from datetime import timedelta
from typing import Any

from django.db.models import Q
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from bot_engine.models import Contact
from tenancy.api_auth import (
    ALL_TENANT_ROLES,
    MAX_HANDOFF_MINUTES,
    parse_json_body,
    parse_pagination,
    require_tenant_api,
)

DEFAULT_HANDOFF_MINUTES = 60


def _serialize_contact(contact: Contact) -> dict[str, Any]:
    channels = sorted({session.channel for session in contact.sessions.all()})
    return {
        "id": contact.id,
        "full_name": contact.full_name,
        "phone": contact.phone,
        "email": contact.email,
        "is_member": contact.is_member,
        "consent_at": contact.consent_at.isoformat() if contact.consent_at else None,
        "is_bot_paused": contact.is_bot_paused,
        "bot_paused_until": (
            contact.bot_paused_until.isoformat() if contact.bot_paused_until else None
        ),
        "connected_channels": channels,
        "created_at": contact.created_at.isoformat(),
        "updated_at": contact.updated_at.isoformat(),
    }


@require_GET
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ALL_TENANT_ROLES)
def contacts_collection_view(request: HttpRequest) -> JsonResponse:
    qs = Contact.objects.prefetch_related("sessions").order_by("-id")

    raw_member = (request.GET.get("is_member") or "").strip().lower()
    if raw_member in ("true", "1"):
        qs = qs.filter(is_member=True)
    elif raw_member in ("false", "0"):
        qs = qs.filter(is_member=False)

    raw_paused = (request.GET.get("paused") or "").strip().lower()
    now = timezone.now()
    if raw_paused in ("true", "1"):
        qs = qs.filter(bot_paused_until__gt=now)
    elif raw_paused in ("false", "0"):
        qs = qs.filter(Q(bot_paused_until__isnull=True) | Q(bot_paused_until__lte=now))

    search = (request.GET.get("q") or "").strip()
    if search:
        qs = qs.filter(
            Q(full_name__icontains=search)
            | Q(phone__icontains=search)
            | Q(email__icontains=search)
        )

    limit, offset = parse_pagination(request)
    total = qs.count()
    items = list(qs[offset : offset + limit])
    return JsonResponse(
        {
            "count": total,
            "limit": limit,
            "offset": offset,
            "results": [_serialize_contact(item) for item in items],
        },
        status=200,
    )


@require_POST
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ALL_TENANT_ROLES)
def contact_handoff_view(request: HttpRequest, contact_id: int) -> JsonResponse:
    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    action = str(data.get("action") or "").strip().lower()
    if action not in ("pause", "resume"):
        return JsonResponse(
            {"detail": "action must be either 'pause' or 'resume'."},
            status=400,
        )

    contact = (
        Contact.objects.select_for_update()
        .prefetch_related("sessions")
        .filter(pk=contact_id)
        .first()
    )
    if contact is None:
        return JsonResponse({"detail": "Contact not found."}, status=404)

    if action == "pause":
        raw_minutes = data.get("minutes", DEFAULT_HANDOFF_MINUTES)
        if (
            isinstance(raw_minutes, bool)
            or not isinstance(raw_minutes, int)
            or raw_minutes < 1
            or raw_minutes > MAX_HANDOFF_MINUTES
        ):
            return JsonResponse(
                {
                    "detail": f"minutes must be an integer between 1 and {MAX_HANDOFF_MINUTES}."
                },
                status=400,
            )
        contact.bot_paused_until = timezone.now() + timedelta(minutes=raw_minutes)
    else:
        contact.bot_paused_until = None

    contact.save(update_fields=["bot_paused_until", "updated_at"])
    return JsonResponse(_serialize_contact(contact), status=200)
