# File: tenancy/tests.py
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection
from django.http import HttpResponse
from django.test import (
    Client,
    RequestFactory,
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)

from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
import json

from django.contrib import admin as django_admin

from bot_engine.models import ChatSession, Contact
from catalog.booking import create_booking
from catalog.models import Interaction, MenuNode, Offering
from tenancy.admin_site import tenant_admin_site
from tenancy.middleware import TenantSubdomainMiddleware, extract_tenant_subdomain
from tenancy.models import Tenant, TenantMembership
from tenancy.routers import TenantSchemaRouter
from tenancy.schema import (
    get_current_schema,
    tenant_schema_context,
    validate_tenant_schema_name,
)
from tenancy.services import create_postgres_schema, provision_tenant


class SchemaValidationTests(SimpleTestCase):
    def test_accepts_valid_tenant_schema(self):
        self.assertEqual(validate_tenant_schema_name("tenant_acme_01"), "tenant_acme_01")

    def test_rejects_public_and_invalid_names(self):
        invalid_names = [
            "public",
            "acme",
            "tenant_1abc",
            "tenant_Upper",
            "tenant_a;DROP TABLE users;",
            "tenant_a-b",
        ]
        for name in invalid_names:
            with self.subTest(name=name):
                with self.assertRaises(ValidationError):
                    validate_tenant_schema_name(name)


class TenantSchemaRouterTests(SimpleTestCase):
    def setUp(self):
        self.router = TenantSchemaRouter()

    def test_public_schema_only_migrates_shared_apps(self):
        self.assertEqual(get_current_schema(), "public")
        self.assertTrue(self.router.allow_migrate("default", "tenancy"))
        self.assertTrue(self.router.allow_migrate("default", "channels"))
        self.assertFalse(self.router.allow_migrate("default", "catalog"))
        self.assertFalse(self.router.allow_migrate("default", "bot_engine"))


class TenantSchemaContextTests(TestCase):
    def _current_pg_search_path(self) -> str:
        with connection.cursor() as cursor:
            cursor.execute("SHOW search_path")
            return cursor.fetchone()[0]

    def test_switches_and_restores_search_path(self):
        create_postgres_schema("tenant_ctx_a")
        create_postgres_schema("tenant_ctx_b")

        with tenant_schema_context("tenant_ctx_a"):
            self.assertEqual(get_current_schema(), "tenant_ctx_a")
            self.assertIn("tenant_ctx_a", self._current_pg_search_path())

            with tenant_schema_context("tenant_ctx_b"):
                self.assertEqual(get_current_schema(), "tenant_ctx_b")
                self.assertIn("tenant_ctx_b", self._current_pg_search_path())

            self.assertEqual(get_current_schema(), "tenant_ctx_a")
            self.assertIn("tenant_ctx_a", self._current_pg_search_path())

        self.assertEqual(get_current_schema(), "public")
        self.assertNotIn("tenant_ctx_a", self._current_pg_search_path())

    def test_restores_search_path_after_exception(self):
        create_postgres_schema("tenant_ctx_err")

        with self.assertRaises(RuntimeError):
            with tenant_schema_context("tenant_ctx_err"):
                self.assertIn("tenant_ctx_err", self._current_pg_search_path())
                raise RuntimeError("boom")

        self.assertEqual(get_current_schema(), "public")
        self.assertNotIn("tenant_ctx_err", self._current_pg_search_path())


class SubdomainExtractionTests(SimpleTestCase):
    def test_extracts_platform_tenant_and_invalid_subdomains(self):
        base_domains = ["localhost", "dialogmate.de"]
        reserved = {"www", "api", "admin", "platform"}

        self.assertEqual(
            extract_tenant_subdomain("localhost:8000", base_domains, reserved),
            (None, False),
        )
        self.assertEqual(
            extract_tenant_subdomain("127.0.0.1:8000", base_domains, reserved),
            (None, False),
        )
        self.assertEqual(
            extract_tenant_subdomain("api.dialogmate.de", base_domains, reserved),
            (None, False),
        )
        self.assertEqual(
            extract_tenant_subdomain("www.localhost:8000", base_domains, reserved),
            (None, False),
        )
        self.assertEqual(
            extract_tenant_subdomain("bord-bord.localhost:8000", base_domains, reserved),
            ("bord-bord", False),
        )
        self.assertEqual(
            extract_tenant_subdomain("DEMO.dialogmate.de", base_domains, reserved),
            ("demo", False),
        )
        self.assertEqual(
            extract_tenant_subdomain("a.b.localhost:8000", base_domains, reserved),
            (None, True),
        )
        self.assertEqual(
            extract_tenant_subdomain("-bad.localhost", base_domains, reserved),
            (None, True),
        )


@override_settings(
    ALLOWED_HOSTS=["localhost", ".localhost", "127.0.0.1", "testserver"],
    TENANT_BASE_DOMAINS=["localhost"],
    TENANT_RESERVED_SUBDOMAINS={"www", "api", "admin", "platform"},
)
class TenantMembershipAndSubdomainMiddlewareTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.client = Client()
        self.factory = RequestFactory()
        self.User = get_user_model()

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision(self, slug: str, name: str) -> Tenant:
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name=name,
            schema_name=schema_name,
            verbosity=0,
        )
        return tenant

    def test_membership_uniqueness_and_access_checks(self):
        tenant_a = self._provision("p5-mem-a", "Tenant A")
        tenant_b = self._provision("p5-mem-b", "Tenant B")

        superuser = self.User.objects.create_superuser(
            username="root_admin",
            email="root@example.de",
            password="StrongPass123!",
        )
        manager = self.User.objects.create_user(
            username="manager_a",
            email="manager@example.de",
            password="StrongPass123!",
            is_staff=True,
        )

        membership = TenantMembership.objects.create(
            tenant=tenant_a,
            user=manager,
            role=TenantMembership.Role.MANAGER,
        )
        with self.assertRaises(IntegrityError):
            TenantMembership.objects.create(
                tenant=tenant_a,
                user=manager,
                role=TenantMembership.Role.AGENT,
            )

        self.assertTrue(TenantMembership.user_has_access(superuser, tenant_a))
        self.assertTrue(TenantMembership.user_has_access(superuser, tenant_b))
        self.assertTrue(TenantMembership.user_has_access(manager, tenant_a))
        self.assertFalse(TenantMembership.user_has_access(manager, tenant_b))
        self.assertTrue(
            TenantMembership.user_has_access(
                manager,
                tenant_a,
                roles=(TenantMembership.Role.MANAGER, TenantMembership.Role.OWNER),
            )
        )
        self.assertFalse(
            TenantMembership.user_has_access(
                manager,
                tenant_a,
                roles=(TenantMembership.Role.OWNER,),
            )
        )

        membership.is_active = False
        membership.save(update_fields=["is_active"])
        self.assertFalse(TenantMembership.user_has_access(manager, tenant_a))

    def test_subdomain_routing_isolates_tenant_schema_and_restores_public(self):
        tenant_a = self._provision("p5-alpha", "Alpha")
        tenant_b = self._provision("p5-beta", "Beta")

        with tenant_schema_context(tenant_a.schema_name):
            Offering.objects.create(category_slug="re_invest_apt", title="Alpha Offering")
        with tenant_schema_context(tenant_b.schema_name):
            Offering.objects.create(category_slug="re_invest_apt", title="Beta Offering")

        ok_resp = self.client.get("/health/", HTTP_HOST="p5-alpha.localhost")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.json(), {"status": "ok", "tenant": "p5-alpha"})
        self.assertEqual(get_current_schema(), "public")

        # Tenant subdomain uses tenant_urls and must not expose platform webhook routes.
        webhook_on_tenant = self.client.get(
            "/webhooks/whatsapp/",
            HTTP_HOST="p5-alpha.localhost",
        )
        self.assertEqual(webhook_on_tenant.status_code, 404)

        # Unknown, nested, and inactive tenant subdomains must return 404.
        self.assertEqual(
            self.client.get("/health/", HTTP_HOST="missing.localhost").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/health/", HTTP_HOST="a.b.localhost").status_code,
            404,
        )

        tenant_b.is_active = False
        tenant_b.save(update_fields=["is_active"])
        self.assertEqual(
            self.client.get("/health/", HTTP_HOST="p5-beta.localhost").status_code,
            404,
        )

        # Verify SET LOCAL search_path isolation and restoration after exception.
        observed: list[tuple[str, list[str]]] = []

        def inspect_view(request):
            titles = list(Offering.objects.values_list("title", flat=True))
            observed.append((get_current_schema(), titles))
            return HttpResponse("ok")

        middleware = TenantSubdomainMiddleware(inspect_view)
        req = self.factory.get("/health/", HTTP_HOST="p5-alpha.localhost")
        res = middleware(req)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(observed, [(tenant_a.schema_name, ["Alpha Offering"])])
        self.assertEqual(get_current_schema(), "public")

        def failing_view(request):
            self.assertEqual(get_current_schema(), tenant_a.schema_name)
            raise RuntimeError("simulated view error")

        failing_middleware = TenantSubdomainMiddleware(failing_view)
        with self.assertRaises(RuntimeError):
            failing_middleware(self.factory.get("/health/", HTTP_HOST="p5-alpha.localhost"))

        self.assertEqual(get_current_schema(), "public")
        with connection.cursor() as cursor:
            cursor.execute("SHOW search_path")
            self.assertNotIn(tenant_a.schema_name, cursor.fetchone()[0])

    def test_public_platform_admin_is_restricted_to_superusers_only(self):
        tenant_a = self._provision("p5-adm", "Admin Test Tenant")
        superuser = self.User.objects.create_superuser(
            username="platform_super",
            email="super@example.de",
            password="StrongPass123!",
        )
        tenant_staff = self.User.objects.create_user(
            username="tenant_mgr",
            email="mgr@example.de",
            password="StrongPass123!",
            is_staff=True,
        )
        TenantMembership.objects.create(
            tenant=tenant_a,
            user=tenant_staff,
            role=TenantMembership.Role.OWNER,
        )

        # Staff user with TenantMembership cannot log in to the public platform admin.
        login_resp = self.client.post(
            "/admin/login/",
            {"username": "tenant_mgr", "password": "StrongPass123!"},
            HTTP_HOST="localhost",
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

        # Even if authenticated via force_login, public /admin/ redirects away and blocks access.
        self.client.force_login(tenant_staff)
        blocked_resp = self.client.get("/admin/", HTTP_HOST="localhost")
        self.assertEqual(blocked_resp.status_code, 302)
        self.assertIn("/admin/login/", blocked_resp["Location"])

        # Superuser has full access to the public platform admin.
        self.client.force_login(superuser)
        allowed_resp = self.client.get("/admin/", HTTP_HOST="localhost")
        self.assertEqual(allowed_resp.status_code, 200)


@override_settings(
    ALLOWED_HOSTS=["localhost", ".localhost", "127.0.0.1", "testserver"],
    TENANT_BASE_DOMAINS=["localhost"],
    TENANT_RESERVED_SUBDOMAINS={"www", "api", "admin", "platform"},
)
class TenantAdminSiteIsolationAndActionsTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.User = get_user_model()
        self.tenant_a = self._provision("p5-ta", "Alpha Real Estate")
        self.tenant_b = self._provision("p5-tb", "Beta Services")

        self.superuser = self.User.objects.create_superuser(
            username="p5_super",
            email="super@example.de",
            password="StrongPass123!",
        )
        self.manager_a = self.User.objects.create_user(
            username="p5_mgr_a",
            email="mgr_a@example.de",
            password="StrongPass123!",
            is_staff=False,
        )
        self.agent_a = self.User.objects.create_user(
            username="p5_agent_a",
            email="agent_a@example.de",
            password="StrongPass123!",
            is_staff=False,
        )
        TenantMembership.objects.create(
            tenant=self.tenant_a,
            user=self.manager_a,
            role=TenantMembership.Role.MANAGER,
        )
        TenantMembership.objects.create(
            tenant=self.tenant_a,
            user=self.agent_a,
            role=TenantMembership.Role.AGENT,
        )

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision(self, slug: str, name: str) -> Tenant:
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name=name,
            schema_name=schema_name,
            blueprint="real_estate_de_v1",
            verbosity=0,
        )
        return tenant

    def test_model_registration_separation_between_public_and_tenant_admins(self):
        tenant_models = set(tenant_admin_site._registry.keys())
        public_models = set(django_admin.site._registry.keys())

        expected_tenant_models = {Offering, MenuNode, Interaction, Contact, ChatSession}
        self.assertEqual(tenant_models, expected_tenant_models)
        self.assertEqual(public_models.intersection(expected_tenant_models), set())
        self.assertIn(Tenant, public_models)
        self.assertIn(TenantMembership, public_models)
        self.assertNotIn(Tenant, tenant_models)
        self.assertNotIn(TenantMembership, tenant_models)

    def test_cross_tenant_login_and_access_control(self):
        client_a = Client()

        # Manager of tenant_a can log in on tenant_a even without is_staff=True.
        login_ok = client_a.post(
            "/admin/login/",
            {"username": "p5_mgr_a", "password": "StrongPass123!"},
            HTTP_HOST="p5-ta.localhost",
        )
        self.assertEqual(login_ok.status_code, 302)
        self.assertEqual(login_ok["Location"], "/admin/")

        index_a = client_a.get("/admin/", HTTP_HOST="p5-ta.localhost")
        self.assertEqual(index_a.status_code, 200)
        self.assertIn("Alpha Real Estate", index_a.content.decode("utf-8"))

        # Manager of tenant_a cannot log in on tenant_b.
        client_b = Client()
        login_cross = client_b.post(
            "/admin/login/",
            {"username": "p5_mgr_a", "password": "StrongPass123!"},
            HTTP_HOST="p5-tb.localhost",
        )
        self.assertEqual(login_cross.status_code, 200)
        self.assertNotIn("_auth_user_id", client_b.session)

        # Even if pre-authenticated, accessing tenant_b admin redirects to login.
        client_b.force_login(self.manager_a)
        blocked_index = client_b.get("/admin/", HTTP_HOST="p5-tb.localhost")
        self.assertEqual(blocked_index.status_code, 302)
        self.assertIn("/admin/login/", blocked_index["Location"])

        blocked_list = client_b.get(
            "/admin/catalog/offering/",
            HTTP_HOST="p5-tb.localhost",
        )
        self.assertEqual(blocked_list.status_code, 302)
        self.assertIn("/admin/login/", blocked_list["Location"])

        # Superuser sees isolated tenant data on each subdomain.
        with tenant_schema_context(self.tenant_a.schema_name):
            Offering.objects.create(category_slug="re_invest_apt", title="ملک انحصاری آلفا")
        with tenant_schema_context(self.tenant_b.schema_name):
            Offering.objects.create(category_slug="re_invest_apt", title="ملک انحصاری بتا")

        super_client = Client()
        super_client.force_login(self.superuser)

        list_a = super_client.get("/admin/catalog/offering/", HTTP_HOST="p5-ta.localhost")
        list_b = super_client.get("/admin/catalog/offering/", HTTP_HOST="p5-tb.localhost")
        self.assertEqual(list_a.status_code, 200)
        self.assertEqual(list_b.status_code, 200)
        self.assertIn("ملک انحصاری آلفا", list_a.content.decode("utf-8"))
        self.assertNotIn("ملک انحصاری بتا", list_a.content.decode("utf-8"))
        self.assertIn("ملک انحصاری بتا", list_b.content.decode("utf-8"))
        self.assertNotIn("ملک انحصاری آلفا", list_b.content.decode("utf-8"))

    def test_agent_role_permissions_restrict_catalog_writes_but_allow_handoff(self):
        agent_client = Client()
        agent_client.force_login(self.agent_a)

        self.assertEqual(
            agent_client.get("/admin/catalog/offering/", HTTP_HOST="p5-ta.localhost").status_code,
            200,
        )
        self.assertEqual(
            agent_client.get("/admin/catalog/offering/add/", HTTP_HOST="p5-ta.localhost").status_code,
            403,
        )
        self.assertEqual(
            agent_client.get("/admin/catalog/menunode/add/", HTTP_HOST="p5-ta.localhost").status_code,
            403,
        )

        with tenant_schema_context(self.tenant_a.schema_name):
            contact = Contact.objects.create(full_name="Agent Managed User")
            contact_id = contact.id

        pause_resp = agent_client.post(
            "/admin/bot_engine/contact/",
            {
                "action": "pause_bot_1h",
                "_selected_action": [str(contact_id)],
            },
            HTTP_HOST="p5-ta.localhost",
        )
        self.assertEqual(pause_resp.status_code, 302)

        with tenant_schema_context(self.tenant_a.schema_name):
            contact = Contact.objects.get(pk=contact_id)
            self.assertTrue(contact.is_bot_paused)

    def test_offering_crud_media_validation_and_menu_node_actions(self):
        client = Client()
        client.force_login(self.manager_a)

        # Invalid media JSON structure must fail form validation without creating a record.
        bad_media_resp = client.post(
            "/admin/catalog/offering/add/",
            {
                "category_slug": "re_invest_apt",
                "title": "آپارتمان نامعتبر",
                "summary": "",
                "description": "",
                "base_price": "250000.00",
                "pricing_model": "fixed",
                "currency": "EUR",
                "fulfillment_mode": "lead",
                "status": "active",
                "attributes": '{"city": "Düsseldorf"}',
                "media": '[{"type": "image"}]',
                "published_at_0": "2026-12-25",
                "published_at_1": "12:00:00",
            },
            HTTP_HOST="p5-ta.localhost",
        )
        self.assertEqual(bad_media_resp.status_code, 200)
        with tenant_schema_context(self.tenant_a.schema_name):
            self.assertEqual(Offering.objects.count(), 0)

        # Valid Offering creation persists strictly in tenant_a.
        create_resp = client.post(
            "/admin/catalog/offering/add/",
            {
                "category_slug": "re_invest_apt",
                "title": "آپارتمان جدید پنل",
                "summary": "تست ایجاد از پنل",
                "description": "توضیحات",
                "base_price": "315000.00",
                "pricing_model": "fixed",
                "currency": "EUR",
                "fulfillment_mode": "lead",
                "status": "active",
                "attributes": '{"city": "Düsseldorf", "rooms": 2, "area_sqm": 70}',
                "media": '[{"type": "image", "url": "https://example.com/a.jpg"}]',
                "published_at_0": "2026-12-25",
                "published_at_1": "12:00:00",
            },
            HTTP_HOST="p5-ta.localhost",
        )
        self.assertEqual(create_resp.status_code, 302)

        with tenant_schema_context(self.tenant_a.schema_name):
            created = Offering.objects.get(title="آپارتمان جدید پنل")
            self.assertEqual(created.base_price, Decimal("315000.00"))
            offering_id = created.id
            node_id = MenuNode.objects.get(code="invest_apt").id

        with tenant_schema_context(self.tenant_b.schema_name):
            self.assertEqual(Offering.objects.count(), 0)

        # Bulk archive offering and deactivate menu node.
        client.post(
            "/admin/catalog/offering/",
            {"action": "archive_offerings", "_selected_action": [str(offering_id)]},
            HTTP_HOST="p5-ta.localhost",
        )
        client.post(
            "/admin/catalog/menunode/",
            {"action": "deactivate_nodes", "_selected_action": [str(node_id)]},
            HTTP_HOST="p5-ta.localhost",
        )

        with tenant_schema_context(self.tenant_a.schema_name):
            self.assertEqual(Offering.objects.get(pk=offering_id).status, Offering.Status.ARCHIVED)
            self.assertFalse(MenuNode.objects.get(pk=node_id).is_active)

    def test_booking_cancel_frees_gist_slot_and_reconfirm_conflict_is_handled_gracefully(self):
        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        slot = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant_a.schema_name):
            c1 = Contact.objects.create(full_name="Customer 1")
            c2 = Contact.objects.create(full_name="Customer 2")
            svc = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت پنل",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "admin_team_1", "duration_min": 60},
            )
            booking_1 = create_booking(contact=c1, offering=svc, start_dt=slot, now=now)
            booking_1_id = booking_1.id
            c2_id = c2.id
            svc_id = svc.id

        client = Client()
        client.force_login(self.manager_a)

        # Cancel booking_1 via admin action -> releases the GIST exclusion lock.
        cancel_resp = client.post(
            "/admin/catalog/interaction/",
            {"action": "cancel_bookings", "_selected_action": [str(booking_1_id)]},
            HTTP_HOST="p5-ta.localhost",
        )
        self.assertEqual(cancel_resp.status_code, 302)

        with tenant_schema_context(self.tenant_a.schema_name):
            self.assertEqual(
                Interaction.objects.get(pk=booking_1_id).status,
                Interaction.Status.CANCELLED,
            )
            # Customer 2 can now book the freed slot.
            booking_2 = create_booking(
                contact=Contact.objects.get(pk=c2_id),
                offering=Offering.objects.get(pk=svc_id),
                start_dt=slot,
                now=now,
            )
            self.assertEqual(booking_2.status, Interaction.Status.CONFIRMED)

        # Attempting to re-confirm booking_1 must not crash with 500; status remains CANCELLED.
        reconfirm_resp = client.post(
            "/admin/catalog/interaction/",
            {"action": "confirm_bookings", "_selected_action": [str(booking_1_id)]},
            HTTP_HOST="p5-ta.localhost",
            follow=True,
        )
        self.assertEqual(reconfirm_resp.status_code, 200)
        self.assertIn("تداخل زمانی", reconfirm_resp.content.decode("utf-8"))

        with tenant_schema_context(self.tenant_a.schema_name):
            self.assertEqual(
                Interaction.objects.get(pk=booking_1_id).status,
                Interaction.Status.CANCELLED,
            )


@override_settings(
    ALLOWED_HOSTS=["localhost", ".localhost", "127.0.0.1", "testserver"],
    TENANT_BASE_DOMAINS=["localhost"],
    TENANT_RESERVED_SUBDOMAINS={"www", "api", "admin", "platform"},
)
class TenantManageApiTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.User = get_user_model()
        self.tenant_a = self._provision("p5-api-a", "Alpha API")
        self.tenant_b = self._provision("p5-api-b", "Beta API")

        self.manager_a = self.User.objects.create_user(
            username="api_mgr_a",
            email="api_mgr_a@example.de",
            password="StrongPass123!",
        )
        self.agent_a = self.User.objects.create_user(
            username="api_agent_a",
            email="api_agent_a@example.de",
            password="StrongPass123!",
        )
        TenantMembership.objects.create(
            tenant=self.tenant_a,
            user=self.manager_a,
            role=TenantMembership.Role.MANAGER,
        )
        TenantMembership.objects.create(
            tenant=self.tenant_a,
            user=self.agent_a,
            role=TenantMembership.Role.AGENT,
        )

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision(self, slug: str, name: str) -> Tenant:
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name=name,
            schema_name=schema_name,
            blueprint="real_estate_de_v1",
            verbosity=0,
        )
        return tenant

    def _login_client(self, username: str, host: str = "p5-api-a.localhost") -> tuple[Client, str]:
        client = Client(enforce_csrf_checks=True)
        me_resp = client.get("/api/v1/manage/auth/me/", HTTP_HOST=host)
        self.assertEqual(me_resp.status_code, 200)
        csrf_token = client.cookies["csrftoken"].value

        login_resp = client.post(
            "/api/v1/manage/auth/login/",
            data=json.dumps({"username": username, "password": "StrongPass123!"}),
            content_type="application/json",
            HTTP_HOST=host,
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(login_resp.status_code, 200)
        # Refresh token after session rotation on login.
        csrf_after = client.cookies["csrftoken"].value
        return client, csrf_after

    def test_auth_csrf_enforcement_and_cross_tenant_blocking(self):
        client = Client(enforce_csrf_checks=True)

        # Platform host must not expose tenant management API routes.
        self.assertEqual(
            client.get("/api/v1/manage/offerings/", HTTP_HOST="localhost").status_code,
            404,
        )

        # Unauthenticated request returns 401 JSON (never redirects).
        unauth = client.get("/api/v1/manage/offerings/", HTTP_HOST="p5-api-a.localhost")
        self.assertEqual(unauth.status_code, 401)

        me_anon = client.get("/api/v1/manage/auth/me/", HTTP_HOST="p5-api-a.localhost")
        self.assertEqual(me_anon.status_code, 200)
        self.assertFalse(me_anon.json()["authenticated"])
        csrf_token = client.cookies["csrftoken"].value

        # Missing CSRF header on POST must be rejected with 403.
        no_csrf = client.post(
            "/api/v1/manage/auth/login/",
            data=json.dumps({"username": "api_mgr_a", "password": "StrongPass123!"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(no_csrf.status_code, 403)

        # Cross-tenant login attempt by tenant_a manager on tenant_b must fail with 401.
        me_b = client.get("/api/v1/manage/auth/me/", HTTP_HOST="p5-api-b.localhost")
        csrf_b = me_b.cookies["csrftoken"].value
        cross_login = client.post(
            "/api/v1/manage/auth/login/",
            data=json.dumps({"username": "api_mgr_a", "password": "StrongPass123!"}),
            content_type="application/json",
            HTTP_HOST="p5-api-b.localhost",
            HTTP_X_CSRFTOKEN=csrf_b,
        )
        self.assertEqual(cross_login.status_code, 401)

        # Valid login on tenant_a succeeds and exposes role & capabilities.
        login_ok = client.post(
            "/api/v1/manage/auth/login/",
            data=json.dumps({"username": "api_mgr_a", "password": "StrongPass123!"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(login_ok.status_code, 200)
        self.assertTrue(login_ok.json()["authenticated"])
        self.assertEqual(login_ok.json()["user"]["role"], "manager")

        # Even if authenticated session is reused against tenant_b, access is blocked with 403.
        blocked_me = client.get("/api/v1/manage/auth/me/", HTTP_HOST="p5-api-b.localhost")
        self.assertEqual(blocked_me.status_code, 403)
        blocked_list = client.get("/api/v1/manage/offerings/", HTTP_HOST="p5-api-b.localhost")
        self.assertEqual(blocked_list.status_code, 403)

        # Logout clears session.
        csrf_logged = client.cookies["csrftoken"].value
        logout_resp = client.post(
            "/api/v1/manage/auth/logout/",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=csrf_logged,
        )
        self.assertEqual(logout_resp.status_code, 200)
        self.assertEqual(
            client.get("/api/v1/manage/offerings/", HTTP_HOST="p5-api-a.localhost").status_code,
            401,
        )

    def test_offerings_crud_validation_isolation_and_agent_read_only(self):
        mgr_client, mgr_csrf = self._login_client("api_mgr_a")
        agent_client, agent_csrf = self._login_client("api_agent_a")

        # Invalid media payload fails with 400.
        bad_media = mgr_client.post(
            "/api/v1/manage/offerings/",
            data=json.dumps(
                {
                    "category_slug": "re_invest_apt",
                    "title": "ملک نامعتبر",
                    "media": [{"type": "image"}],
                }
            ),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(bad_media.status_code, 400)

        # Manager creates valid offering.
        create_resp = mgr_client.post(
            "/api/v1/manage/offerings/",
            data=json.dumps(
                {
                    "category_slug": "re_invest_apt",
                    "title": "آپارتمان API بیلک",
                    "summary": "سرمایه‌گذاری در دوسلدورف",
                    "base_price": "325000.00",
                    "attributes": {"city": "Düsseldorf", "rooms": 2, "area_sqm": 68},
                    "media": [{"type": "image", "url": "https://example.com/1.jpg"}],
                }
            ),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(create_resp.status_code, 201)
        created = create_resp.json()
        offering_id = created["id"]
        self.assertEqual(created["base_price"], "325000.00")

        # Tenant B schema remains completely isolated.
        with tenant_schema_context(self.tenant_b.schema_name):
            self.assertEqual(Offering.objects.count(), 0)

        # Agent can read & filter offerings, but cannot create/patch/delete.
        list_resp = agent_client.get(
            "/api/v1/manage/offerings/?category_slug=re_invest_apt&q=بیلک",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.json()["count"], 1)

        agent_post = agent_client.post(
            "/api/v1/manage/offerings/",
            data=json.dumps({"category_slug": "re_invest_apt", "title": "ممنوع"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(agent_post.status_code, 403)

        agent_patch = agent_client.patch(
            f"/api/v1/manage/offerings/{offering_id}/",
            data=json.dumps({"status": "archived"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(agent_patch.status_code, 403)

        # Manager patches and deletes offering.
        patch_resp = mgr_client.patch(
            f"/api/v1/manage/offerings/{offering_id}/",
            data=json.dumps({"status": "reserved", "base_price": "330000"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["status"], "reserved")
        self.assertEqual(patch_resp.json()["base_price"], "330000.00")

        del_resp = mgr_client.delete(
            f"/api/v1/manage/offerings/{offering_id}/",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(del_resp.status_code, 204)
        self.assertEqual(
            mgr_client.get(
                f"/api/v1/manage/offerings/{offering_id}/",
                HTTP_HOST="p5-api-a.localhost",
            ).status_code,
            404,
        )

    def test_menu_nodes_patch_and_protected_capability_rejection(self):
        mgr_client, mgr_csrf = self._login_client("api_mgr_a")
        agent_client, agent_csrf = self._login_client("api_agent_a")

        list_resp = mgr_client.get(
            "/api/v1/manage/menu-nodes/?parent_code=root",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(list_resp.status_code, 200)
        member_node = next(
            n for n in list_resp.json()["results"] if n["code"] == "member_login"
        )
        node_id = member_node["id"]

        # Manager cannot tamper with required_capability or code via API.
        tamper = mgr_client.patch(
            f"/api/v1/manage/menu-nodes/{node_id}/",
            data=json.dumps({"required_capability": ""}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(tamper.status_code, 400)

        # Agent cannot patch menu nodes.
        agent_patch = agent_client.patch(
            f"/api/v1/manage/menu-nodes/{node_id}/",
            data=json.dumps({"is_active": False}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(agent_patch.status_code, 403)

        # Manager updates allowed fields.
        ok_patch = mgr_client.patch(
            f"/api/v1/manage/menu-nodes/{node_id}/",
            data=json.dumps({"title": "ورود ویژه اعضا", "sort_order": 55, "is_active": False}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(ok_patch.status_code, 200)
        self.assertEqual(ok_patch.json()["title"], "ورود ویژه اعضا")
        self.assertEqual(ok_patch.json()["sort_order"], 55)
        self.assertFalse(ok_patch.json()["is_active"])
        self.assertEqual(ok_patch.json()["required_capability"], "membership")

    def test_interactions_booking_cancel_and_gist_conflict_returns_409(self):
        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        slot = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant_a.schema_name):
            c1 = Contact.objects.create(full_name="API User 1")
            c2 = Contact.objects.create(full_name="API User 2")
            svc = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت API",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "api_team_1", "duration_min": 60},
            )
            b1 = create_booking(contact=c1, offering=svc, start_dt=slot, now=now)
            fav = Interaction.objects.create(
                contact=c1,
                offering=svc,
                kind=Interaction.Kind.FAVORITE,
            )
            b1_id, fav_id, c2_id, svc_id = b1.id, fav.id, c2.id, svc.id

        agent_client, agent_csrf = self._login_client("api_agent_a")

        list_resp = agent_client.get(
            "/api/v1/manage/interactions/?kind=booking",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.json()["count"], 1)
        self.assertIsNotNone(list_resp.json()["results"][0]["formatted_slot"])

        # Mutating favorite status is disallowed.
        fav_patch = agent_client.patch(
            f"/api/v1/manage/interactions/{fav_id}/",
            data=json.dumps({"status": "cancelled"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(fav_patch.status_code, 400)

        # Agent cancels booking -> frees GIST slot and persists staff_note.
        cancel_resp = agent_client.patch(
            f"/api/v1/manage/interactions/{b1_id}/",
            data=json.dumps({"status": "cancelled", "staff_note": "درخواست تلفنی مشتری"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(cancel_resp.status_code, 200)
        self.assertEqual(cancel_resp.json()["status"], "cancelled")
        self.assertEqual(cancel_resp.json()["payload"]["staff_note"], "درخواست تلفنی مشتری")

        # Another customer books the freed slot.
        with tenant_schema_context(self.tenant_a.schema_name):
            create_booking(
                contact=Contact.objects.get(pk=c2_id),
                offering=Offering.objects.get(pk=svc_id),
                start_dt=slot,
                now=now,
            )

        # Attempting to re-confirm b1 must return 409 Conflict cleanly.
        conflict_resp = agent_client.patch(
            f"/api/v1/manage/interactions/{b1_id}/",
            data=json.dumps({"status": "confirmed"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(conflict_resp.status_code, 409)
        with tenant_schema_context(self.tenant_a.schema_name):
            self.assertEqual(
                Interaction.objects.get(pk=b1_id).status,
                Interaction.Status.CANCELLED,
            )

    def test_contacts_and_handoff_pause_resume(self):
        with tenant_schema_context(self.tenant_a.schema_name):
            contact = Contact.objects.create(
                full_name="Handoff User",
                email="handoff@example.de",
                is_member=True,
            )
            ChatSession.objects.create(
                contact=contact,
                channel="whatsapp",
                external_user_id="49176999111",
            )
            contact_id = contact.id

        agent_client, agent_csrf = self._login_client("api_agent_a")

        pause_resp = agent_client.post(
            f"/api/v1/manage/contacts/{contact_id}/handoff/",
            data=json.dumps({"action": "pause", "minutes": 45}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(pause_resp.status_code, 200)
        self.assertTrue(pause_resp.json()["is_bot_paused"])
        self.assertEqual(pause_resp.json()["connected_channels"], ["whatsapp"])

        paused_list = agent_client.get(
            "/api/v1/manage/contacts/?paused=true&q=Handoff",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(paused_list.status_code, 200)
        self.assertEqual(paused_list.json()["count"], 1)

        resume_resp = agent_client.post(
            f"/api/v1/manage/contacts/{contact_id}/handoff/",
            data=json.dumps({"action": "resume"}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(resume_resp.status_code, 200)
        self.assertFalse(resume_resp.json()["is_bot_paused"])
        self.assertIsNone(resume_resp.json()["bot_paused_until"])

    def test_tenant_settings_read_patch_and_capability_protection(self):
        mgr_client, mgr_csrf = self._login_client("api_mgr_a")
        agent_client, agent_csrf = self._login_client("api_agent_a")

        get_resp = agent_client.get(
            "/api/v1/manage/settings/",
            HTTP_HOST="p5-api-a.localhost",
        )
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn("catalog_search", get_resp.json()["capabilities"])

        # Agent cannot modify tenant settings.
        agent_patch = agent_client.patch(
            "/api/v1/manage/settings/",
            data=json.dumps({"lead_handoff_minutes": 30}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=agent_csrf,
        )
        self.assertEqual(agent_patch.status_code, 403)

        # Manager cannot tamper with paid capabilities or applied_blueprints.
        cap_tamper = mgr_client.patch(
            "/api/v1/manage/settings/",
            data=json.dumps({"capabilities": ["membership", "appointment_booking"]}),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(cap_tamper.status_code, 400)

        # Manager updates whitelisted settings and merges/clears lexicon keys.
        ok_patch = mgr_client.patch(
            "/api/v1/manage/settings/",
            data=json.dumps(
                {
                    "privacy_policy_url": "https://bordbord.de/datenschutz",
                    "lead_handoff_minutes": 90,
                    "lexicon": {
                        "more_items_btn": "واحدهای بیشتر",
                        "empty_results": "",
                    },
                }
            ),
            content_type="application/json",
            HTTP_HOST="p5-api-a.localhost",
            HTTP_X_CSRFTOKEN=mgr_csrf,
        )
        self.assertEqual(ok_patch.status_code, 200)
        body = ok_patch.json()
        self.assertEqual(body["settings"]["privacy_policy_url"], "https://bordbord.de/datenschutz")
        self.assertEqual(body["settings"]["lead_handoff_minutes"], 90)
        self.assertEqual(body["settings"]["lexicon"]["more_items_btn"], "واحدهای بیشتر")
        self.assertNotIn("empty_results", body["settings"]["lexicon"])

        self.tenant_a.refresh_from_db()
        self.assertNotIn("membership", self.tenant_a.config["capabilities"])
