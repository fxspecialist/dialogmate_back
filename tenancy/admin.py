# File: tenancy/admin.py
from django.contrib import admin

from tenancy.models import Tenant


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "slug", "schema_name", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "slug", "schema_name")
    readonly_fields = ("created_at", "updated_at")
