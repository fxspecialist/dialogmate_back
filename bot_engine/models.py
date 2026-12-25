# File: bot_engine/models.py
from django.db import models
from django.utils import timezone


class Contact(models.Model):
    full_name = models.CharField(max_length=150, blank=True, default="")
    phone = models.CharField(max_length=32, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    is_member = models.BooleanField(default=False)
    consent_at = models.DateTimeField(null=True, blank=True)
    bot_paused_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bot_engine_contact"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["phone"],
                condition=~models.Q(phone=""),
                name="uq_contact_nonempty_phone",
            ),
            models.UniqueConstraint(
                fields=["email"],
                condition=~models.Q(email=""),
                name="uq_contact_nonempty_email",
            ),
        ]

    def __str__(self) -> str:
        return self.full_name or self.phone or f"Contact #{self.id}"

    @property
    def is_bot_paused(self) -> bool:
        return bool(self.bot_paused_until and self.bot_paused_until > timezone.now())


class ChatSession(models.Model):
    contact = models.ForeignKey(
        Contact,
        on_delete=models.CASCADE,
        related_name="sessions",
    )
    channel = models.CharField(max_length=20)
    external_user_id = models.CharField(max_length=128)
    context = models.JSONField(default=dict, blank=True)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bot_engine_chat_session"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "external_user_id"],
                name="uq_chat_session_channel_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.external_user_id}"
