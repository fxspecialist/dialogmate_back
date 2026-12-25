# File: channels/admin.py
from django import forms
from django.contrib import admin

from channels.models import ChannelAccount, MessageQueue, ProcessedEvent


class ChannelAccountAdminForm(forms.ModelForm):
    access_token = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing encrypted access token.",
    )
    verify_token = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing encrypted verify token.",
    )
    webhook_secret = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing encrypted webhook secret.",
    )

    class Meta:
        model = ChannelAccount
        fields = [
            "tenant",
            "channel",
            "external_account_id",
            "display_name",
            "is_active",
        ]

    def save(self, commit=True):
        instance = super().save(commit=False)
        existing_creds = {}
        if instance.pk and instance.credentials_enc:
            existing_creds = instance.get_credentials()

        access_token = self.cleaned_data.get("access_token")
        verify_token = self.cleaned_data.get("verify_token")
        webhook_secret = self.cleaned_data.get("webhook_secret")

        if access_token:
            existing_creds["access_token"] = access_token
        if verify_token:
            existing_creds["verify_token"] = verify_token
        if access_token or verify_token:
            instance.set_credentials(existing_creds)

        if webhook_secret:
            instance.set_webhook_secret(webhook_secret)

        if commit:
            instance.save()
        return instance


@admin.register(ChannelAccount)
class ChannelAccountAdmin(admin.ModelAdmin):
    form = ChannelAccountAdminForm
    list_display = (
        "id",
        "tenant",
        "channel",
        "external_account_id",
        "display_name",
        "is_active",
        "created_at",
    )
    list_filter = ("channel", "is_active")
    search_fields = ("external_account_id", "display_name", "tenant__slug", "tenant__name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(MessageQueue)
class MessageQueueAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "direction",
        "status",
        "tenant_schema",
        "channel_account",
        "attempts",
        "next_run_at",
        "created_at",
    )
    list_filter = ("direction", "status", "tenant_schema")
    search_fields = ("tenant_schema", "last_error")
    readonly_fields = ("created_at", "updated_at", "locked_at", "processed_at")


@admin.register(ProcessedEvent)
class ProcessedEventAdmin(admin.ModelAdmin):
    list_display = ("id", "channel_account", "external_message_id", "created_at")
    search_fields = ("external_message_id",)
    readonly_fields = ("created_at",)
