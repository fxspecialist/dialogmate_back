# File: channels/notifications.py
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone as dt_timezone
import logging
from typing import Any
from django.db.models import F
from django.utils import timezone

from bot_engine.models import ChatSession
from catalog.booking import format_booking_slot_local
from catalog.models import Interaction
from channels.adapters.base import CanonicalResponse
from channels.models import ChannelAccount, MessageQueue
from tenancy.models import Tenant
from tenancy.schema import tenant_schema_context

logger = logging.getLogger(__name__)

WHATSAPP_WINDOW_HOURS = 24


class CustomerServiceWindowExpiredError(Exception):
    pass


def is_within_24h_window(
    session: ChatSession,
    *,
    now: datetime | None = None,
) -> bool:
    if session.last_inbound_at is None:
        return False
    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    last_inbound_utc = session.last_inbound_at.astimezone(dt_timezone.utc)
    return (current_utc - last_inbound_utc) < timedelta(hours=WHATSAPP_WINDOW_HOURS)


def build_template_spec(
    name: str,
    *,
    language_code: str = "fa",
    body_params: Sequence[str] | None = None,
    components: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    template_name = (name or "").strip()
    if not template_name:
        raise ValueError("Template name is required.")

    spec: dict[str, Any] = {
        "name": template_name,
        "language_code": (language_code or "fa").strip(),
    }

    if components is not None:
        spec["components"] = list(components)
    elif body_params:
        spec["components"] = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": str(param)} for param in body_params
                ],
            }
        ]

    return spec


def enqueue_proactive_message(
    *,
    account: ChannelAccount,
    session: ChatSession,
    text: str = "",
    template: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> MessageQueue:
    if not text and not template:
        raise ValueError("Either text or template must be provided.")

    if (
        account.channel == ChannelAccount.ChannelType.WHATSAPP
        and not template
        and not is_within_24h_window(session, now=now)
    ):
        raise CustomerServiceWindowExpiredError(
            f"WhatsApp 24h customer service window expired for session {session.id}; "
            "a Meta-approved template is required."
        )

    if (
        account.channel == ChannelAccount.ChannelType.INSTAGRAM
        and not is_within_24h_window(session, now=now)
    ):
        raise CustomerServiceWindowExpiredError(
            f"Instagram 24h customer service window expired for session {session.id}."
        )

    response = CanonicalResponse(
        recipient_id=session.external_user_id,
        text=text,
        template=template,
    )
    return MessageQueue.objects.create(
        direction=MessageQueue.Direction.OUTBOUND,
        status=MessageQueue.Status.PENDING,
        tenant_schema=account.tenant.schema_name,
        channel_account=account,
        payload=response.to_dict(),
    )


def _resolve_booking_reminder_template_cfg(
    tenant_config: Mapping[str, Any] | None,
) -> tuple[str, str] | None:
    notifications = (tenant_config or {}).get("notifications")
    if not isinstance(notifications, Mapping):
        return None

    raw = notifications.get("booking_reminder_template")
    if isinstance(raw, str) and raw.strip():
        return raw.strip(), "fa"
    if isinstance(raw, Mapping):
        name = str(raw.get("name") or "").strip()
        if not name:
            return None
        lang = str(raw.get("language_code") or raw.get("language") or "fa").strip()
        return name, lang
    return None


def dispatch_booking_reminders_for_tenant(
    tenant: Tenant,
    *,
    lookahead_hours: int = 24,
    force_template: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    tenant_config = dict(tenant.config or {})
    capabilities = tenant_config.get("capabilities") or []
    if "appointment_booking" not in capabilities:
        return {"checked": 0, "enqueued": 0, "skipped": 0}

    accounts_by_channel = {
        account.channel: account
        for account in ChannelAccount.objects.select_related("tenant")
        .filter(tenant=tenant, is_active=True)
        .order_by("id")
    }
    if not accounts_by_channel:
        return {"checked": 0, "enqueued": 0, "skipped": 0}

    template_cfg = _resolve_booking_reminder_template_cfg(tenant_config)
    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    horizon_utc = current_utc + timedelta(hours=max(1, lookahead_hours))

    checked = 0
    enqueued = 0
    skipped = 0

    with tenant_schema_context(tenant.schema_name):
        # Lock only catalog_interaction rows because offering is a nullable outer join.
        candidates = (
            Interaction.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("contact", "offering")
            .filter(
                kind=Interaction.Kind.BOOKING,
                status=Interaction.Status.CONFIRMED,
                slot_range__isnull=False,
                slot_range__overlap=(current_utc, horizon_utc),
            )
            .order_by("id")
        )

        for booking in candidates:
            payload = dict(booking.payload or {})
            if payload.get("reminder_sent_at"):
                continue

            if (
                booking.slot_range is None
                or booking.slot_range.lower is None
                or booking.slot_range.upper is None
            ):
                continue

            start_utc = booking.slot_range.lower.astimezone(dt_timezone.utc)
            end_utc = booking.slot_range.upper.astimezone(dt_timezone.utc)
            if start_utc < current_utc or start_utc > horizon_utc:
                continue

            checked += 1

            session = (
                ChatSession.objects.filter(
                    contact=booking.contact,
                    channel__in=list(accounts_by_channel.keys()),
                )
                .order_by(F("last_inbound_at").desc(nulls_last=True), "-id")
                .first()
            )
            if session is None:
                skipped += 1
                continue

            account = accounts_by_channel.get(session.channel)
            if account is None:
                skipped += 1
                continue

            if (
                account.channel == ChannelAccount.ChannelType.INSTAGRAM
                and not is_within_24h_window(session, now=current_utc)
            ):
                logger.warning(
                    "Skipping Instagram reminder for booking %s in %s: 24h window expired.",
                    booking.id,
                    tenant.schema_name,
                )
                skipped += 1
                continue

            tz_name = str(payload.get("timezone") or "Europe/Berlin")
            offering_title = (
                booking.offering.title
                if booking.offering is not None
                else str(payload.get("offering_title") or "نوبت شما")
            )
            formatted_time = format_booking_slot_local(
                start_utc,
                end_utc,
                tz_name=tz_name,
            )

            use_template = False
            if account.channel == ChannelAccount.ChannelType.WHATSAPP:
                within_24h = is_within_24h_window(session, now=current_utc)
                use_template = force_template or not within_24h

            if use_template:
                if template_cfg is None:
                    logger.warning(
                        "Skipping reminder for booking %s in %s: 24h window expired and no template configured.",
                        booking.id,
                        tenant.schema_name,
                    )
                    skipped += 1
                    continue

                template_name, language_code = template_cfg
                template_spec = build_template_spec(
                    template_name,
                    language_code=language_code,
                    body_params=[offering_title, formatted_time],
                )
                enqueue_proactive_message(
                    account=account,
                    session=session,
                    template=template_spec,
                    now=current_utc,
                )
                reminder_mode = "template"
            else:
                reminder_text = (
                    f"یادآوری نوبت شما:\n"
                    f"*{offering_title}*\n"
                    f"{formatted_time}"
                )
                enqueue_proactive_message(
                    account=account,
                    session=session,
                    text=reminder_text,
                    now=current_utc,
                )
                reminder_mode = "text"

            payload["reminder_sent_at"] = current_utc.isoformat()
            payload["reminder_mode"] = reminder_mode
            booking.payload = payload
            booking.save(update_fields=["payload", "updated_at"])
            enqueued += 1

    return {"checked": checked, "enqueued": enqueued, "skipped": skipped}
