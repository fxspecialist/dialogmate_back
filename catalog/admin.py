# File: catalog/admin.py
from django import forms
from django.contrib import admin, messages
from django.db import IntegrityError, transaction
from django.utils import timezone

from catalog.booking import format_booking_slot_local
from catalog.formatters import format_price
from catalog.models import Interaction, MenuNode, Offering
from tenancy.admin_site import TenantModelAdmin, tenant_admin_site
from tenancy.models import TenantMembership

ALLOWED_MEDIA_TYPES = frozenset({"image", "document", "video"})
MEDIA_SOURCE_KEYS = ("url", "wa_media_id", "tg_file_id", "ig_attachment_id")


class OfferingAdminForm(forms.ModelForm):
    class Meta:
        model = Offering
        fields = "__all__"

    def clean_attributes(self):
        value = self.cleaned_data.get("attributes")
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise forms.ValidationError("ویژگی‌ها (attributes) باید یک آبجکت JSON معتبر باشند.")
        return value

    def clean_media(self):
        value = self.cleaned_data.get("media")
        if value in (None, ""):
            return []
        if not isinstance(value, list):
            raise forms.ValidationError("فیلد رسانه (media) باید یک لیست JSON باشد.")

        for idx, item in enumerate(value, start=1):
            if not isinstance(item, dict):
                raise forms.ValidationError(f"آیتم رسانه شماره {idx} باید یک آبجکت JSON باشد.")
            media_type = str(item.get("type") or "image").strip().lower()
            if media_type not in ALLOWED_MEDIA_TYPES:
                raise forms.ValidationError(
                    f"نوع رسانه نامعتبر در آیتم {idx}: '{media_type}'. مقادیر مجاز: image, document, video."
                )
            has_source = any(
                isinstance(item.get(key), str) and item.get(key).strip()
                for key in MEDIA_SOURCE_KEYS
            )
            if not has_source:
                raise forms.ValidationError(
                    f"آیتم رسانه شماره {idx} باید حداقل یکی از کلیدهای url یا media_id را داشته باشد."
                )

        return value


@admin.register(Offering, site=tenant_admin_site)
class OfferingAdmin(TenantModelAdmin):
    form = OfferingAdminForm
    list_display = (
        "id",
        "title",
        "category_slug",
        "formatted_price",
        "attributes_summary",
        "fulfillment_mode",
        "status",
        "published_at",
    )
    list_filter = ("status", "category_slug", "fulfillment_mode", "pricing_model", "currency")
    search_fields = ("title", "summary", "description", "category_slug")
    readonly_fields = ("created_at", "updated_at")
    ordering = ("-published_at", "-id")
    actions = ("publish_offerings", "archive_offerings", "mark_reserved_offerings")

    @admin.display(description="قیمت")
    def formatted_price(self, obj: Offering) -> str:
        return format_price(obj)

    @admin.display(description="خلاصه ویژگی‌ها")
    def attributes_summary(self, obj: Offering) -> str:
        attrs = obj.attributes or {}
        parts: list[str] = []
        if attrs.get("city"):
            parts.append(str(attrs["city"]))
        if attrs.get("rooms") not in (None, ""):
            parts.append(f"{attrs['rooms']} اتاق")
        if attrs.get("area_sqm") not in (None, ""):
            parts.append(f"{attrs['area_sqm']} متر")
        if attrs.get("duration_min") not in (None, ""):
            parts.append(f"{attrs['duration_min']} دقیقه")
        return " • ".join(parts) if parts else "-"

    @admin.action(description="انتشار موارد انتخاب‌شده", permissions=["change"])
    def publish_offerings(self, request, queryset):
        updated = queryset.update(status=Offering.Status.ACTIVE, updated_at=timezone.now())
        self.message_user(request, f"{updated} مورد با موفقیت منتشر شد.", level=messages.SUCCESS)

    @admin.action(description="آرشیو موارد انتخاب‌شده", permissions=["change"])
    def archive_offerings(self, request, queryset):
        updated = queryset.update(status=Offering.Status.ARCHIVED, updated_at=timezone.now())
        self.message_user(request, f"{updated} مورد آرشیو شد.", level=messages.SUCCESS)

    @admin.action(description="تغییر وضعیت به رزروشده", permissions=["change"])
    def mark_reserved_offerings(self, request, queryset):
        updated = queryset.update(status=Offering.Status.RESERVED, updated_at=timezone.now())
        self.message_user(request, f"{updated} مورد به وضعیت رزروشده تغییر یافت.", level=messages.SUCCESS)


class MenuNodeAdminForm(forms.ModelForm):
    class Meta:
        model = MenuNode
        fields = "__all__"

    def clean_config(self):
        value = self.cleaned_data.get("config")
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise forms.ValidationError("تنظیمات گره (config) باید یک آبجکت JSON معتبر باشد.")
        return value


@admin.register(MenuNode, site=tenant_admin_site)
class MenuNodeAdmin(TenantModelAdmin):
    form = MenuNodeAdminForm
    list_display = (
        "id",
        "code",
        "title",
        "parent",
        "node_type",
        "category_slug",
        "required_capability",
        "sort_order",
        "is_active",
    )
    list_filter = ("node_type", "is_active", "required_capability")
    search_fields = ("code", "title", "body", "category_slug")
    list_editable = ("sort_order", "is_active")
    list_select_related = ("parent",)
    readonly_fields = ("created_at", "updated_at")
    ordering = ("parent_id", "sort_order", "id")
    actions = ("activate_nodes", "deactivate_nodes")

    @admin.action(description="فعال‌سازی گره‌های انتخاب‌شده", permissions=["change"])
    def activate_nodes(self, request, queryset):
        updated = queryset.update(is_active=True, updated_at=timezone.now())
        self.message_user(request, f"{updated} گره منو فعال شد.", level=messages.SUCCESS)

    @admin.action(description="غیرفعال‌سازی گره‌های انتخاب‌شده", permissions=["change"])
    def deactivate_nodes(self, request, queryset):
        updated = queryset.update(is_active=False, updated_at=timezone.now())
        self.message_user(request, f"{updated} گره منو غیرفعال شد.", level=messages.SUCCESS)


@admin.register(Interaction, site=tenant_admin_site)
class InteractionAdmin(TenantModelAdmin):
    change_roles = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
        TenantMembership.Role.AGENT,
    )
    list_display = (
        "id",
        "kind",
        "status",
        "contact",
        "offering",
        "resource_key",
        "formatted_slot",
        "filters_snapshot",
        "created_at",
    )
    list_filter = ("kind", "status", "resource_key")
    search_fields = (
        "contact__full_name",
        "contact__phone",
        "contact__email",
        "offering__title",
        "resource_key",
    )
    list_select_related = ("contact", "offering")
    readonly_fields = ("created_at", "updated_at", "formatted_slot", "filters_snapshot")
    ordering = ("-created_at", "-id")
    actions = ("confirm_bookings", "cancel_bookings", "mark_completed")

    @admin.display(description="بازه نوبت")
    def formatted_slot(self, obj: Interaction) -> str:
        rng = obj.slot_range
        if rng is None or rng.lower is None or rng.upper is None:
            return "-"
        tz_name = str((obj.payload or {}).get("timezone") or "Europe/Berlin")
        return format_booking_slot_local(rng.lower, rng.upper, tz_name=tz_name)

    @admin.display(description="اسنپ‌شات فیلترها")
    def filters_snapshot(self, obj: Interaction) -> str:
        active_filters = (obj.payload or {}).get("active_filters")
        if not isinstance(active_filters, dict) or not active_filters:
            return "-"
        return " | ".join(f"{k}={v}" for k, v in active_filters.items())

    @admin.action(description="تایید نوبت‌های انتخاب‌شده", permissions=["change"])
    def confirm_bookings(self, request, queryset):
        confirmed = 0
        conflicts = 0
        for booking in queryset.filter(kind=Interaction.Kind.BOOKING):
            try:
                # Isolate PostgreSQL GIST exclusion conflicts per row via savepoint.
                with transaction.atomic():
                    booking.status = Interaction.Status.CONFIRMED
                    booking.save(update_fields=["status", "updated_at"])
                confirmed += 1
            except IntegrityError:
                conflicts += 1

        if confirmed:
            self.message_user(request, f"{confirmed} نوبت تایید شد.", level=messages.SUCCESS)
        if conflicts:
            self.message_user(
                request,
                f"{conflicts} نوبت به دلیل تداخل زمانی با رزرو فعال دیگر قابل تایید نبود.",
                level=messages.ERROR,
            )

    @admin.action(description="لغو نوبت‌های انتخاب‌شده (آزادسازی اسلات)", permissions=["change"])
    def cancel_bookings(self, request, queryset):
        updated = queryset.filter(kind=Interaction.Kind.BOOKING).update(
            status=Interaction.Status.CANCELLED,
            updated_at=timezone.now(),
        )
        self.message_user(
            request,
            f"{updated} نوبت لغو و اسلات زمانی آن آزاد شد.",
            level=messages.SUCCESS,
        )

    @admin.action(description="تغییر وضعیت به تکمیل‌شده", permissions=["change"])
    def mark_completed(self, request, queryset):
        updated = queryset.exclude(kind=Interaction.Kind.FAVORITE).update(
            status=Interaction.Status.COMPLETED,
            updated_at=timezone.now(),
        )
        self.message_user(request, f"{updated} تعامل تکمیل شد.", level=messages.SUCCESS)
