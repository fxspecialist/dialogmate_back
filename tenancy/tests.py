# File: tenancy/tests.py
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import SimpleTestCase, TestCase

from tenancy.routers import TenantSchemaRouter
from tenancy.schema import (
    get_current_schema,
    tenant_schema_context,
    validate_tenant_schema_name,
)
from tenancy.services import create_postgres_schema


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
