# File: tenancy/apps.py
from django.apps import AppConfig
from django.contrib.admin.apps import AdminConfig


class TenancyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tenancy"


class PlatformAdminConfig(AdminConfig):
    default_site = "tenancy.public_admin.PlatformAdminSite"
