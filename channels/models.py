# File: channels/models.py
from django.db import connection, models
from django.utils import timezone

from channels.crypto import decrypt_json, decrypt_text, encrypt_json, encrypt_text
from tenancy.models import Tenant
from tenancy.schema import validate_tenant_schema_name


class ChannelAccount(models.Model):
    class ChannelType(models.TextChoices):
        WHATSAPP = "whatsapp", "WhatsApp"
        TELEGRAM = "telegram", "Telegram"
        INSTAGRAM = "instagram", "Instagram"

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name="channel_accounts",
    )
    channel = models.CharField(max_length=20, choices=ChannelType.choices)
    external_account_id = models.CharField(max_length=128)
    display_name = models.CharField(max_length=150, blank=True, default="")
    credentials_enc = models.TextField(blank=True, default="")
    webhook_secret_enc = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "channels_channel_account"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "external_account_id"],
                name="uq_channel_external_account",
            ),
        ]

    def __str__(self) -> str:
        label = self.display_name or self.external_account_id
        return f"{self.channel}:{label} ({self.tenant.slug})"

    def set_credentials(self, data: dict) -> None:
        self.credentials_enc = encrypt_json(data)

    def get_credentials(self) -> dict:
        return decrypt_json(self.credentials_enc)

    def set_webhook_secret(self, secret: str) -> None:
        self.webhook_secret_enc = encrypt_text(secret)

    def get_webhook_secret(self) -> str:
        return decrypt_text(self.webhook_secret_enc)


class ProcessedEvent(models.Model):
    channel_account = models.ForeignKey(
        ChannelAccount,
        on_delete=models.CASCADE,
        related_name="processed_events",
    )
    external_message_id = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "channels_processed_event"
        constraints = [
            models.UniqueConstraint(
                fields=["channel_account", "external_message_id"],
                name="uq_processed_event_account_msg",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel_account_id}:{self.external_message_id}"

    @classmethod
    def register_if_new(cls, channel_account_id: int, external_message_id: str) -> bool:
        table = connection.ops.quote_name(cls._meta.db_table)
        # Atomic idempotency check without raising IntegrityError inside active transactions.
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                INSERT INTO {table} (channel_account_id, external_message_id, created_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (channel_account_id, external_message_id) DO NOTHING
                RETURNING id
                """,
                [channel_account_id, external_message_id, timezone.now()],
            )
            return cursor.fetchone() is not None


class MessageQueue(models.Model):
    class Direction(models.TextChoices):
        INBOUND = "in", "Inbound"
        OUTBOUND = "out", "Outbound"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    direction = models.CharField(max_length=8, choices=Direction.choices)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    tenant_schema = models.CharField(
        max_length=63,
        validators=[validate_tenant_schema_name],
    )
    channel_account = models.ForeignKey(
        ChannelAccount,
        on_delete=models.CASCADE,
        related_name="queued_messages",
    )
    payload = models.JSONField(default=dict)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    next_run_at = models.DateTimeField(default=timezone.now)
    locked_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "channels_message_queue"
        ordering = ["id"]
        indexes = [
            models.Index(
                fields=["direction", "next_run_at", "id"],
                condition=models.Q(status="pending"),
                name="idx_msg_queue_pending",
            ),
            models.Index(
                fields=["status", "locked_at"],
                condition=models.Q(status="processing"),
                name="idx_msg_queue_processing",
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.id} [{self.direction}/{self.status}] {self.tenant_schema}"
