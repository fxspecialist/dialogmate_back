# File: tenancy/models.py
from django.conf import settings
from django.db import models

from tenancy.schema import validate_tenant_schema_name


class Tenant(models.Model):
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=64, unique=True)
    schema_name = models.CharField(
        max_length=63,
        unique=True,
        validators=[validate_tenant_schema_name],
    )
    is_active = models.BooleanField(default=True, db_index=True)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenancy_tenant"
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.schema_name})"


class TenantMembership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Manager"
        AGENT = "agent", "Agent"

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tenant_memberships",
    )
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.MANAGER,
    )
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenancy_tenant_membership"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "user"],
                name="uq_tenant_membership_tenant_user",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user", "is_active"],
                name="idx_membership_user_active",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} @ {self.tenant.slug} ({self.role})"

    @classmethod
    def user_has_access(
        cls,
        user,
        tenant: Tenant | None,
        *,
        roles: tuple[str, ...] | None = None,
    ) -> bool:
        if (
            not user
            or not user.is_authenticated
            or not user.is_active
            or tenant is None
            or not tenant.is_active
        ):
            return False
        if user.is_superuser:
            return True

        qs = cls.objects.filter(
            tenant=tenant,
            user=user,
            is_active=True,
            tenant__is_active=True,
        )
        if roles:
            qs = qs.filter(role__in=roles)
        return qs.exists()
