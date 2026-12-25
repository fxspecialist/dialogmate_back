# File: catalog/tests.py
from decimal import Decimal

from django.db import IntegrityError, connection
from django.test import TransactionTestCase

from bot_engine.models import ChatSession, Contact
from catalog.models import Interaction, MenuNode, Offering
from tenancy.blueprints import apply_blueprint
from tenancy.schema import tenant_schema_context
from tenancy.services import provision_tenant

from datetime import datetime, timedelta, timezone as dt_timezone
from catalog.booking import SlotUnavailableError, create_booking


class TenantModelsAndBlueprintTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision(self, slug: str, name: str, blueprint: str | None = None):
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name=name,
            schema_name=schema_name,
            blueprint=blueprint,
            verbosity=0,
        )
        return tenant

    def test_tenant_tables_are_isolated_from_public_and_fillfactor_is_set(self):
        tenant = self._provision("p1-alpha", "Alpha Real Estate", blueprint="real_estate_de_v1")

        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('public.catalog_offering')")
            self.assertIsNone(cursor.fetchone()[0])

            cursor.execute("SELECT to_regclass('public.bot_engine_chat_session')")
            self.assertIsNone(cursor.fetchone()[0])

            cursor.execute(
                """
                SELECT c.reloptions
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = 'bot_engine_chat_session'
                """,
                [tenant.schema_name],
            )
            reloptions = cursor.fetchone()[0]
            self.assertIn("fillfactor=70", reloptions)

            cursor.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = %s AND tablename = 'catalog_offering'
                """,
                [tenant.schema_name],
            )
            index_names = {row[0] for row in cursor.fetchall()}
            self.assertIn("idx_offering_attr_rooms_numeric", index_names)
            self.assertIn("idx_offering_attr_area_sqm_numeric", index_names)

    def test_blueprint_application_is_idempotent_and_preserves_customizations(self):
        tenant = self._provision("p1-bp", "Blueprint Co", blueprint="real_estate_de_v1")

        self.assertIn("catalog_search", tenant.config["capabilities"])
        self.assertIn("lead_capture", tenant.config["capabilities"])
        self.assertIn("favorites", tenant.config["capabilities"])
        self.assertNotIn("membership", tenant.config["capabilities"])
        self.assertEqual(tenant.config["applied_blueprints"], ["real_estate_de_v1"])

        with tenant_schema_context(tenant.schema_name):
            root = MenuNode.objects.get(code="root")
            self.assertGreaterEqual(root.children.count(), 5)

            member_node = MenuNode.objects.get(code="member_login")
            self.assertEqual(member_node.required_capability, "membership")

            invest_node = MenuNode.objects.get(code="invest_apt")
            invest_node.title = "سرمایه‌گذاری ویژه"
            invest_node.save(update_fields=["title"])

        summary_no_overwrite = apply_blueprint(tenant, "real_estate_de_v1", overwrite=False)
        self.assertEqual(summary_no_overwrite["nodes_created"], 0)
        self.assertEqual(summary_no_overwrite["nodes_updated"], 0)

        with tenant_schema_context(tenant.schema_name):
            self.assertEqual(
                MenuNode.objects.get(code="invest_apt").title,
                "سرمایه‌گذاری ویژه",
            )

        summary_overwrite = apply_blueprint(tenant, "real_estate_de_v1", overwrite=True)
        self.assertGreater(summary_overwrite["nodes_updated"], 0)

        with tenant_schema_context(tenant.schema_name):
            self.assertEqual(
                MenuNode.objects.get(code="invest_apt").title,
                "خرید جهت سرمایه‌گذاری",
            )

    def test_cross_tenant_data_isolation_and_favorite_uniqueness(self):
        tenant_a = self._provision("p1-iso-a", "Tenant A")
        tenant_b = self._provision("p1-iso-b", "Tenant B")

        with tenant_schema_context(tenant_a.schema_name):
            contact = Contact.objects.create(full_name="Ali", phone="+49176111111")
            ChatSession.objects.create(
                contact=contact,
                channel="whatsapp",
                external_user_id="49176111111",
                context={"current_node": "root"},
            )
            offering = Offering.objects.create(
                category_slug="re_invest_apt",
                title="آپارتمان بیلک",
                base_price=Decimal("295000.00"),
                attributes={"city": "Düsseldorf", "rooms": 2, "area_sqm": 68},
            )
            Interaction.objects.create(
                contact=contact,
                offering=offering,
                kind=Interaction.Kind.FAVORITE,
            )
            Interaction.objects.create(
                contact=contact,
                offering=offering,
                kind=Interaction.Kind.LEAD,
                payload={"note": "اولین درخواست"},
            )
            Interaction.objects.create(
                contact=contact,
                offering=offering,
                kind=Interaction.Kind.LEAD,
                payload={"note": "دومین درخواست"},
            )

            with self.assertRaises(IntegrityError):
                Interaction.objects.create(
                    contact=contact,
                    offering=offering,
                    kind=Interaction.Kind.FAVORITE,
                )

        with tenant_schema_context(tenant_b.schema_name):
            self.assertEqual(Contact.objects.count(), 0)
            self.assertEqual(Offering.objects.count(), 0)
            self.assertEqual(Interaction.objects.count(), 0)


    def test_booking_gist_exclusion_constraint_blocks_overlap_only_on_same_resource(self):
        tenant = self._provision("p2-gist", "Gist Co", blueprint="services_de_v1")

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.conname
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = %s
                  AND t.relname = 'catalog_interaction'
                  AND c.conname = 'excl_interaction_booking_slot_overlap'
                """,
                [tenant.schema_name],
            )
            self.assertIsNotNone(cursor.fetchone())

        # Fixed future Monday at 09:00 UTC (10:00 Europe/Berlin in winter).
        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        slot_09 = datetime(2027, 1, 4, 9, 0, tzinfo=dt_timezone.utc)
        slot_09_30 = datetime(2027, 1, 4, 9, 30, tzinfo=dt_timezone.utc)
        slot_10 = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(tenant.schema_name):
            c1 = Contact.objects.create(full_name="User 1")
            c2 = Contact.objects.create(full_name="User 2")
            cleaning_a = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت استاندارد",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "team_a", "duration_min": 60},
            )
            cleaning_b = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت تیم دوم",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "team_b", "duration_min": 60},
            )

            first = create_booking(
                contact=c1,
                offering=cleaning_a,
                start_dt=slot_09,
                now=now,
            )

            # Overlapping slot on the same resource must be rejected by PostgreSQL GIST.
            with self.assertRaises(SlotUnavailableError):
                create_booking(
                    contact=c2,
                    offering=cleaning_a,
                    start_dt=slot_09_30,
                    now=now,
                )

            # Back-to-back slot [10:00, 11:00) on the same resource must succeed.
            second = create_booking(
                contact=c2,
                offering=cleaning_a,
                start_dt=slot_10,
                now=now,
            )
            self.assertEqual(second.slot_range.lower, slot_10)

            # Same overlapping slot on a different resource must succeed.
            other_team = create_booking(
                contact=c2,
                offering=cleaning_b,
                start_dt=slot_09,
                now=now,
            )
            self.assertEqual(other_team.resource_key, "team_b")

            # After cancelling the first booking, the original slot becomes bookable again.
            first.status = Interaction.Status.CANCELLED
            first.save(update_fields=["status", "updated_at"])

            rebooked = create_booking(
                contact=c2,
                offering=cleaning_a,
                start_dt=slot_09,
                now=now,
            )
            self.assertEqual(rebooked.status, Interaction.Status.CONFIRMED)
