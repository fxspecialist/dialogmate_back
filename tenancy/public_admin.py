# File: tenancy/public_admin.py
from django import forms
from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm


class PlatformAdminAuthenticationForm(AdminAuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_superuser:
            raise forms.ValidationError(
                self.error_messages["invalid_login"],
                code="invalid_login",
                params={"username": self.username_field.verbose_name},
            )


class PlatformAdminSite(admin.AdminSite):
    site_header = "DialogMate Platform Administration"
    site_title = "DialogMate Platform"
    index_title = "مدیریت مرکزی پلتفرم"
    login_form = PlatformAdminAuthenticationForm

    def has_permission(self, request) -> bool:
        return bool(
            request.user
            and request.user.is_active
            and request.user.is_superuser
        )
