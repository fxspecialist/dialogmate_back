# File: catalog/models.py
from django.contrib.postgres.fields import DateTimeRangeField
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models import F
from django.utils import timezone


class MenuNode(models.Model):
    class NodeType(models.TextChoices):
        MENU = "menu", "Menu"
        CATALOG = "catalog", "Catalog"
        HELP = "help", "Help"
        FAVORITES = "favorites", "Favorites"
        AUTH = "auth", "Auth"

    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
    )
    code = models.SlugField(max_length=64, unique=True)
    title = models.CharField(max_length=120)
    body = models.TextField(blank=True, default="")
    node_type = models.CharField(
        max_length=20,
        choices=NodeType.choices,
        default=NodeType.MENU,
    )
    category_slug = models.SlugField(max_length=64, blank=True, default="")
    required_capability = models.CharField(max_length=64, blank=True, default="")
    config = models.JSONField(default=dict, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_menu_node"
        ordering = ["sort_order", "id"]
        indexes = [
            models.Index(
                fields=["parent", "is_active", "sort_order"],
                name="idx_menu_parent_active_sort",
            ),
            models.Index(
                fields=["node_type", "category_slug"],
                name="idx_menu_type_category",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} ({self.title})"


class Offering(models.Model):
    class PricingModel(models.TextChoices):
        FIXED = "fixed", "Fixed"
        HOURLY = "hourly", "Hourly"
        STARTING_FROM = "starting_from", "Starting From"
        NEGOTIABLE = "negotiable", "Negotiable"

    class FulfillmentMode(models.TextChoices):
        LEAD = "lead", "Lead"
        BOOKING = "booking", "Booking"
        ORDER = "order", "Order"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        RESERVED = "reserved", "Reserved"
        ARCHIVED = "archived", "Archived"

    category_slug = models.SlugField(max_length=64, db_index=True)
    title = models.CharField(max_length=150)
    summary = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    base_price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
    )
    pricing_model = models.CharField(
        max_length=20,
        choices=PricingModel.choices,
        default=PricingModel.FIXED,
    )
    currency = models.CharField(max_length=8, default="EUR")
    fulfillment_mode = models.CharField(
        max_length=20,
        choices=FulfillmentMode.choices,
        default=FulfillmentMode.LEAD,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    attributes = models.JSONField(default=dict, blank=True)
    media = models.JSONField(default=list, blank=True)
    published_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_offering"
        ordering = ["-published_at", "-id"]
        indexes = [
            models.Index(
                fields=["category_slug", "status", "-published_at", "-id"],
                name="idx_offering_cat_status_pub",
            ),
            models.Index(
                fields=["status", "base_price"],
                name="idx_offering_status_price",
            ),
            GinIndex(
                OpClass(F("attributes"), name="jsonb_path_ops"),
                name="idx_offering_attrs_gin",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.title} [{self.category_slug}]"


class Interaction(models.Model):
    class Kind(models.TextChoices):
        FAVORITE = "favorite", "Favorite"
        LEAD = "lead", "Lead"
        BOOKING = "booking", "Booking"
        ORDER = "order", "Order"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    contact = models.ForeignKey(
        "bot_engine.Contact",
        on_delete=models.CASCADE,
        related_name="interactions",
    )
    offering = models.ForeignKey(
        Offering,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interactions",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    resource_key = models.CharField(max_length=64, default="default")
    slot_range = DateTimeRangeField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "catalog_interaction"
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["contact", "offering"],
                condition=models.Q(kind="favorite", offering__isnull=False),
                name="uq_interaction_contact_offering_favorite",
            ),
        ]
        indexes = [
            models.Index(
                fields=["contact", "kind", "-created_at"],
                name="idx_interaction_contact_kind",
            ),
            models.Index(
                fields=["offering", "kind"],
                name="idx_interaction_offering_kind",
            ),
            models.Index(
                fields=["resource_key", "kind", "status"],
                name="idx_interaction_resource_kind",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} #{self.id} (contact={self.contact_id})"
