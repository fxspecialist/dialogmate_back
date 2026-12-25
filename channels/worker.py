# File: channels/worker.py
from collections.abc import Callable
from datetime import timedelta
import logging

from django.db import transaction
from django.utils import timezone

from channels.adapters.base import (
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)
from channels.adapters.instagram import InstagramAdapter
from channels.adapters.telegram import TelegramAdapter
from channels.adapters.whatsapp import WhatsAppAdapter
from channels.models import ChannelAccount, MessageQueue
from tenancy.schema import tenant_schema_context

logger = logging.getLogger(__name__)

InboundHandler = Callable[[CanonicalEvent, ChannelAccount], CanonicalResponse | None]
AdapterResolver = Callable[[str], BaseChannelAdapter]


def default_adapter_resolver(channel: str) -> BaseChannelAdapter:
    if channel == ChannelAccount.ChannelType.WHATSAPP:
        return WhatsAppAdapter()
    if channel == ChannelAccount.ChannelType.TELEGRAM:
        return TelegramAdapter()
    if channel == ChannelAccount.ChannelType.INSTAGRAM:
        return InstagramAdapter()
    raise ValueError(f"Unsupported channel adapter: {channel}")


def default_inbound_handler(
    event: CanonicalEvent,
    account: ChannelAccount,
) -> CanonicalResponse | None:
    from bot_engine.engine import handle_inbound_event

    return handle_inbound_event(event, account)


def reclaim_stale_processing_jobs(stale_after_seconds: int = 300) -> int:
    cutoff = timezone.now() - timedelta(seconds=stale_after_seconds)
    return MessageQueue.objects.filter(
        status=MessageQueue.Status.PROCESSING,
        locked_at__lt=cutoff,
    ).update(
        status=MessageQueue.Status.PENDING,
        locked_at=None,
        next_run_at=timezone.now(),
        updated_at=timezone.now(),
    )


def claim_next_job(direction: str) -> MessageQueue | None:
    now = timezone.now()
    with transaction.atomic():
        job = (
            MessageQueue.objects.select_for_update(skip_locked=True)
            .select_related("channel_account", "channel_account__tenant")
            .filter(
                direction=direction,
                status=MessageQueue.Status.PENDING,
                next_run_at__lte=now,
            )
            .order_by("next_run_at", "id")
            .first()
        )
        if job is None:
            return None

        job.status = MessageQueue.Status.PROCESSING
        job.locked_at = now
        job.attempts += 1
        job.save(update_fields=["status", "locked_at", "attempts", "updated_at"])
        return job


def mark_job_failed(job: MessageQueue, error: Exception) -> None:
    now = timezone.now()
    error_message = f"{type(error).__name__}: {error}"[:2000]
    if job.attempts >= job.max_attempts:
        job.status = MessageQueue.Status.FAILED
        job.locked_at = None
        job.last_error = error_message
        job.save(update_fields=["status", "locked_at", "last_error", "updated_at"])
        return

    delay_seconds = min(300, (2 ** job.attempts) * 5)
    job.status = MessageQueue.Status.PENDING
    job.locked_at = None
    job.next_run_at = now + timedelta(seconds=delay_seconds)
    job.last_error = error_message
    job.save(
        update_fields=[
            "status",
            "locked_at",
            "next_run_at",
            "last_error",
            "updated_at",
        ]
    )


def process_inbound_job(
    job: MessageQueue,
    handler: InboundHandler | None = None,
) -> bool:
    resolved_handler = handler or default_inbound_handler
    try:
        event = CanonicalEvent.from_dict(job.payload)
        with tenant_schema_context(job.tenant_schema):
            response = resolved_handler(event, job.channel_account)
            if response is not None:
                outbound_payload = response.to_dict()
                tg_cb_id = (
                    job.payload.get("tg_callback_query_id")
                    if isinstance(job.payload, dict)
                    else None
                )
                if tg_cb_id:
                    outbound_payload["tg_callback_query_id"] = tg_cb_id

                # Commit outbound response in the same transaction as tenant state updates.
                MessageQueue.objects.create(
                    direction=MessageQueue.Direction.OUTBOUND,
                    status=MessageQueue.Status.PENDING,
                    tenant_schema=job.tenant_schema,
                    channel_account=job.channel_account,
                    payload=outbound_payload,
                )

            job.status = MessageQueue.Status.DONE
            job.locked_at = None
            job.processed_at = timezone.now()
            job.last_error = ""
            job.save(
                update_fields=[
                    "status",
                    "locked_at",
                    "processed_at",
                    "last_error",
                    "updated_at",
                ]
            )
        return True
    except Exception as exc:
        logger.exception("Failed processing inbound job %s", job.id)
        mark_job_failed(job, exc)
        return False


def process_outbound_job(
    job: MessageQueue,
    adapter_resolver: AdapterResolver | None = None,
) -> bool:
    resolver = adapter_resolver or default_adapter_resolver
    try:
        response = CanonicalResponse.from_dict(job.payload)
        adapter = resolver(job.channel_account.channel)
        # Perform outbound HTTP delivery outside any database lock or open transaction.
        adapter.send_response(job.channel_account, response)

        tg_cb_id = (
            job.payload.get("tg_callback_query_id")
            if isinstance(job.payload, dict)
            else None
        )
        if tg_cb_id and hasattr(adapter, "answer_callback_query"):
            try:
                adapter.answer_callback_query(job.channel_account, str(tg_cb_id))
            except Exception as cb_exc:
                logger.warning(
                    "Failed to answer Telegram callback query %s: %s",
                    tg_cb_id,
                    cb_exc,
                )

        job.status = MessageQueue.Status.DONE
        job.locked_at = None
        job.processed_at = timezone.now()
        job.last_error = ""
        job.save(
            update_fields=[
                "status",
                "locked_at",
                "processed_at",
                "last_error",
                "updated_at",
            ]
        )
        return True
    except Exception as exc:
        logger.exception("Failed processing outbound job %s", job.id)
        mark_job_failed(job, exc)
        return False


def run_once(
    *,
    direction: str = "all",
    batch_size: int = 20,
    inbound_handler: InboundHandler | None = None,
    adapter_resolver: AdapterResolver | None = None,
) -> tuple[int, int]:
    inbound_count = 0
    outbound_count = 0

    if direction in ("all", MessageQueue.Direction.INBOUND):
        for _ in range(batch_size):
            job = claim_next_job(MessageQueue.Direction.INBOUND)
            if job is None:
                break
            process_inbound_job(job, handler=inbound_handler)
            inbound_count += 1

    if direction in ("all", MessageQueue.Direction.OUTBOUND):
        for _ in range(batch_size):
            job = claim_next_job(MessageQueue.Direction.OUTBOUND)
            if job is None:
                break
            process_outbound_job(job, adapter_resolver=adapter_resolver)
            outbound_count += 1

    return inbound_count, outbound_count
