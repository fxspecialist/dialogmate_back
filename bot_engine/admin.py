# File: bot_engine/admin.py
from datetime import timedelta

from django.contrib import admin, messages
from django.utils import timezone

from bot_engine.engine import _default_context
from bot_engine.menu_compiler import CHANNEL_DISPLAY_LABELS
from bot_engine.models import ChatSession, Contact
from tenancy.admin_site import TenantModelAdmin, tenant_admin_site
from tenancy.models import TenantMembership


@admin.register(Contact, site=tenant_admin_site)
class ContactAdmin(TenantModelAdmin):
    change_roles = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
        TenantMembership.Role.AGENT,
    )
    list_display = (
        "id",
        "full_name",
        "phone",
        "email",
        "is_member",
        "connected_channels",
        "consent_at",
        "bot_status",
        "bot_paused_until",
    )
    list_filter = ("is_member",)
    search_fields = ("full_name", "phone", "email")
    readonly_fields = ("created_at", "updated_at", "connected_channels")
    ordering = ("-id",)
    actions = ("pause_bot_1h", "resume_bot")

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("sessions")

    @admin.display(description="کانال‌های متصل")
    def connected_channels(self, obj: Contact) -> str:
        channels = sorted({session.channel for session in obj.sessions.all()})
        if not channels:
            return "-"
        return "، ".join(CHANNEL_DISPLAY_LABELS.get(ch, ch) for ch in channels)

    @admin.display(description="وضعیت ربات")
    def bot_status(self, obj: Contact) -> str:
        return "متوقف (پاسخگویی مشاور)" if obj.is_bot_paused else "فعال"

    @admin.action(description="توقف ربات برای ۱ ساعت (پاسخگویی مشاور)", permissions=["change"])
    def pause_bot_1h(self, request, queryset):
        until = timezone.now() + timedelta(hours=1)
        updated = queryset.update(bot_paused_until=until, updated_at=timezone.now())
        self.message_user(
            request,
            f"پاسخگویی خودکار ربات برای {updated} مخاطب به مدت ۱ ساعت متوقف شد.",
            level=messages.SUCCESS,
        )

    @admin.action(description="فعال‌سازی مجدد ربات", permissions=["change"])
    def resume_bot(self, request, queryset):
        updated = queryset.update(bot_paused_until=None, updated_at=timezone.now())
        self.message_user(
            request,
            f"پاسخگویی خودکار ربات برای {updated} مخاطب مجدداً فعال شد.",
            level=messages.SUCCESS,
        )


@admin.register(ChatSession, site=tenant_admin_site)
class ChatSessionAdmin(TenantModelAdmin):
    add_roles = ()
    list_display = (
        "id",
        "channel",
        "external_user_id",
        "contact",
        "current_node",
        "last_inbound_at",
        "expires_at",
        "updated_at",
    )
    list_filter = ("channel",)
    search_fields = (
        "external_user_id",
        "contact__full_name",
        "contact__phone",
        "contact__email",
    )
    list_select_related = ("contact",)
    readonly_fields = ("created_at", "updated_at", "last_inbound_at")
    ordering = ("-updated_at", "-id")
    actions = ("reset_session_context",)

    @admin.display(description="گره فعلی")
    def current_node(self, obj: ChatSession) -> str:
        if isinstance(obj.context, dict):
            return str(obj.context.get("current_node") or "-")
        return "-"

    @admin.action(description="بازنشانی نشست گفتگو به منوی اصلی", permissions=["change"])
    def reset_session_context(self, request, queryset):
        updated = queryset.update(context=_default_context(), updated_at=timezone.now())
        self.message_user(
            request,
            f"وضعیت گفتگوی {updated} نشست به منوی اصلی بازنشانی شد.",
            level=messages.SUCCESS,
        )
