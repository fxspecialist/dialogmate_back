# File: channels/views.py
import hmac
import json

from django.conf import settings
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from channels.adapters.instagram import InstagramAdapter
from channels.adapters.telegram import TelegramAdapter
from channels.adapters.whatsapp import WhatsAppAdapter
from channels.models import ChannelAccount, MessageQueue, ProcessedEvent


def _get_active_channel_account(
    channel: str,
    external_account_id: str,
) -> ChannelAccount | None:
    return (
        ChannelAccount.objects.select_related("tenant")
        .filter(
            channel=channel,
            external_account_id=external_account_id,
            is_active=True,
            tenant__is_active=True,
        )
        .first()
    )


def _get_active_whatsapp_account(external_account_id: str) -> ChannelAccount | None:
    return _get_active_channel_account(
        ChannelAccount.ChannelType.WHATSAPP,
        external_account_id,
    )


def _handle_whatsapp_verification(
    request: HttpRequest,
    external_account_id: str | None,
) -> HttpResponse:
    mode = request.GET.get("hub.mode", "")
    token = request.GET.get("hub.verify_token", "")
    challenge = request.GET.get("hub.challenge", "")

    if mode != "subscribe" or not token or not challenge:
        return HttpResponseForbidden("Invalid verification request.")

    if external_account_id is not None:
        account = _get_active_whatsapp_account(external_account_id)
        if account is None:
            return HttpResponseForbidden("Unknown channel account.")
        expected_token = account.get_credentials().get("verify_token", "")
    else:
        expected_token = getattr(settings, "WHATSAPP_WEBHOOK_VERIFY_TOKEN", "")

    if not expected_token or not hmac.compare_digest(token, expected_token):
        return HttpResponseForbidden("Verify token mismatch.")

    return HttpResponse(challenge, content_type="text/plain", status=200)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(
    request: HttpRequest,
    external_account_id: str | None = None,
) -> HttpResponse:
    if request.method == "GET":
        return _handle_whatsapp_verification(request, external_account_id)

    adapter = WhatsAppAdapter()
    scoped_account: ChannelAccount | None = None

    if external_account_id is not None:
        scoped_account = _get_active_whatsapp_account(external_account_id)
        if scoped_account is None:
            return HttpResponseForbidden("Unknown channel account.")
        secret = scoped_account.get_webhook_secret()
    else:
        secret = getattr(settings, "WHATSAPP_APP_SECRET", "")

    if not adapter.verify_signature(request.body, request.headers, secret):
        return HttpResponseForbidden("Invalid webhook signature.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponseBadRequest("Invalid JSON payload.")

    if not isinstance(payload, dict):
        return HttpResponseBadRequest("JSON body must be an object.")

    parsed_events = adapter.parse_webhook_payload(payload)
    enqueued_count = 0
    account_cache: dict[str, ChannelAccount | None] = {}

    if scoped_account is not None:
        account_cache[scoped_account.external_account_id] = scoped_account

    for phone_number_id, event in parsed_events:
        if scoped_account is not None and phone_number_id != scoped_account.external_account_id:
            continue

        if phone_number_id not in account_cache:
            account_cache[phone_number_id] = _get_active_whatsapp_account(phone_number_id)

        account = account_cache[phone_number_id]
        if account is None:
            continue

        with transaction.atomic():
            if not ProcessedEvent.register_if_new(account.id, event.message_id):
                continue

            MessageQueue.objects.create(
                direction=MessageQueue.Direction.INBOUND,
                status=MessageQueue.Status.PENDING,
                tenant_schema=account.tenant.schema_name,
                channel_account=account,
                payload=event.to_dict(),
            )
            enqueued_count += 1

    return JsonResponse({"status": "ok", "enqueued": enqueued_count}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
def telegram_webhook(
    request: HttpRequest,
    external_account_id: str,
) -> HttpResponse:
    account = _get_active_channel_account(
        ChannelAccount.ChannelType.TELEGRAM,
        external_account_id,
    )
    if account is None:
        return HttpResponseForbidden("Unknown channel account.")

    adapter = TelegramAdapter()
    secret = account.get_webhook_secret()
    if not adapter.verify_signature(request.body, request.headers, secret):
        return HttpResponseForbidden("Invalid webhook signature.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponseBadRequest("Invalid JSON payload.")

    if not isinstance(payload, dict):
        return HttpResponseBadRequest("JSON body must be an object.")

    parsed_events = adapter.parse_webhook_payload(payload)
    callback_query_id = adapter.extract_callback_query_id(payload)
    enqueued_count = 0

    for _, event in parsed_events:
        with transaction.atomic():
            if not ProcessedEvent.register_if_new(account.id, event.message_id):
                continue

            queued_payload = event.to_dict()
            if callback_query_id:
                queued_payload["tg_callback_query_id"] = callback_query_id

            MessageQueue.objects.create(
                direction=MessageQueue.Direction.INBOUND,
                status=MessageQueue.Status.PENDING,
                tenant_schema=account.tenant.schema_name,
                channel_account=account,
                payload=queued_payload,
            )
            enqueued_count += 1

    return JsonResponse({"status": "ok", "enqueued": enqueued_count}, status=200)


def _handle_instagram_verification(
    request: HttpRequest,
    external_account_id: str | None,
) -> HttpResponse:
    mode = request.GET.get("hub.mode", "")
    token = request.GET.get("hub.verify_token", "")
    challenge = request.GET.get("hub.challenge", "")

    if mode != "subscribe" or not token or not challenge:
        return HttpResponseForbidden("Invalid verification request.")

    if external_account_id is not None:
        account = _get_active_channel_account(
            ChannelAccount.ChannelType.INSTAGRAM,
            external_account_id,
        )
        if account is None:
            return HttpResponseForbidden("Unknown channel account.")
        expected_token = account.get_credentials().get("verify_token", "")
    else:
        expected_token = getattr(settings, "INSTAGRAM_WEBHOOK_VERIFY_TOKEN", "")

    if not expected_token or not hmac.compare_digest(token, expected_token):
        return HttpResponseForbidden("Verify token mismatch.")

    return HttpResponse(challenge, content_type="text/plain", status=200)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def instagram_webhook(
    request: HttpRequest,
    external_account_id: str | None = None,
) -> HttpResponse:
    if request.method == "GET":
        return _handle_instagram_verification(request, external_account_id)

    adapter = InstagramAdapter()
    scoped_account: ChannelAccount | None = None

    if external_account_id is not None:
        scoped_account = _get_active_channel_account(
            ChannelAccount.ChannelType.INSTAGRAM,
            external_account_id,
        )
        if scoped_account is None:
            return HttpResponseForbidden("Unknown channel account.")
        secret = scoped_account.get_webhook_secret()
    else:
        secret = getattr(settings, "INSTAGRAM_APP_SECRET", "")

    if not adapter.verify_signature(request.body, request.headers, secret):
        return HttpResponseForbidden("Invalid webhook signature.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponseBadRequest("Invalid JSON payload.")

    if not isinstance(payload, dict):
        return HttpResponseBadRequest("JSON body must be an object.")

    parsed_events = adapter.parse_webhook_payload(payload)
    enqueued_count = 0
    account_cache: dict[str, ChannelAccount | None] = {}

    if scoped_account is not None:
        account_cache[scoped_account.external_account_id] = scoped_account

    for ig_account_id, event in parsed_events:
        if scoped_account is not None and ig_account_id != scoped_account.external_account_id:
            continue

        if ig_account_id not in account_cache:
            account_cache[ig_account_id] = _get_active_channel_account(
                ChannelAccount.ChannelType.INSTAGRAM,
                ig_account_id,
            )

        account = account_cache[ig_account_id]
        if account is None:
            continue

        with transaction.atomic():
            if not ProcessedEvent.register_if_new(account.id, event.message_id):
                continue

            MessageQueue.objects.create(
                direction=MessageQueue.Direction.INBOUND,
                status=MessageQueue.Status.PENDING,
                tenant_schema=account.tenant.schema_name,
                channel_account=account,
                payload=event.to_dict(),
            )
            enqueued_count += 1

    return JsonResponse({"status": "ok", "enqueued": enqueued_count}, status=200)
