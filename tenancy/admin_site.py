# File: tenancy/admin_site.py
from django import forms
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.forms import AuthenticationForm
from django.http import HttpResponseRedirect
from django.shortcuts import resolve_url
from django.urls import reverse

from tenancy.models import TenantMembership


class TenantAdminAuthenticationForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        tenant = getattr(self.request, "tenant", None)
        if not TenantMembership.user_has_access(user, tenant):
            raise forms.ValidationError(
                self.error_messages["invalid_login"],
                code="invalid_login",
                params={"username": self.username_field.verbose_name},
            )


class TenantAdminSite(admin.AdminSite):
    site_header = "پنل مدیریت شرکت"
    site_title = "DialogMate"
    index_title = "داشبورد مدیریت"
    login_form = TenantAdminAuthenticationForm

    def has_permission(self, request) -> bool:
        return TenantMembership.user_has_access(
            request.user,
            getattr(request, "tenant", None),
        )

    def login(self, request, extra_context=None):
        response = super().login(request, extra_context=extra_context)
        if (
            request.method == "POST"
            and response.status_code == 302
            and self.has_permission(request)
            and REDIRECT_FIELD_NAME not in request.POST
            and REDIRECT_FIELD_NAME not in request.GET
            and response.get("Location") == resolve_url(settings.LOGIN_REDIRECT_URL)
        ):
            return HttpResponseRedirect(reverse("admin:index", current_app=self.name))
        return response

    def each_context(self, request):
        context = super().each_context(request)
        tenant = getattr(request, "tenant", None)
        if tenant is not None:
            context["site_header"] = f"پنل مدیریت {tenant.name}"
            context["site_title"] = f"{tenant.name} | DialogMate"
            context["index_title"] = f"داشبورد مدیریت {tenant.name}"
        return context


tenant_admin_site = TenantAdminSite(name="tenant_admin")


class TenantModelAdmin(admin.ModelAdmin):
    view_roles: tuple[str, ...] = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
        TenantMembership.Role.AGENT,
    )
    add_roles: tuple[str, ...] = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
    )
    change_roles: tuple[str, ...] = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
    )
    delete_roles: tuple[str, ...] = (
        TenantMembership.Role.OWNER,
        TenantMembership.Role.MANAGER,
    )

    def _has_role_permission(self, request, roles: tuple[str, ...]) -> bool:
        if not roles:
            return False
        return TenantMembership.user_has_access(
            request.user,
            getattr(request, "tenant", None),
            roles=roles,
        )

    def has_module_permission(self, request) -> bool:
        return self._has_role_permission(request, self.view_roles)

    def has_view_permission(self, request, obj=None) -> bool:
        return self._has_role_permission(request, self.view_roles)

    def has_add_permission(self, request) -> bool:
        return self._has_role_permission(request, self.add_roles)

    def has_change_permission(self, request, obj=None) -> bool:
        return self._has_role_permission(request, self.change_roles)

    def has_delete_permission(self, request, obj=None) -> bool:
        return self._has_role_permission(request, self.delete_roles)
