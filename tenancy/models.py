# File: tenancy/models.py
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
