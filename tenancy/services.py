# File: tenancy/services.py
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, connections

from tenancy.models import Tenant
from tenancy.schema import migration_schema_context, validate_tenant_schema_name


def create_postgres_schema(schema_name: str, using: str = DEFAULT_DB_ALIAS) -> None:
    validate_tenant_schema_name(schema_name)
    conn = connections[using]
    quoted_schema = conn.ops.quote_name(schema_name)
    with conn.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {quoted_schema}")


def ensure_btree_gist_extension(using: str = DEFAULT_DB_ALIAS) -> None:
    conn = connections[using]
    quoted_public = conn.ops.quote_name("public")
    with conn.cursor() as cursor:
        cursor.execute(
            f"CREATE EXTENSION IF NOT EXISTS btree_gist SCHEMA {quoted_public}"
        )


def configure_tenant_storage_settings(
    schema_name: str,
    *,
    using: str = DEFAULT_DB_ALIAS,
) -> None:
    validate_tenant_schema_name(schema_name)
    conn = connections[using]
    quoted_schema = conn.ops.quote_name(schema_name)
    quoted_session_table = conn.ops.quote_name("bot_engine_chat_session")
    quoted_interaction_table = conn.ops.quote_name("catalog_interaction")

    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s)",
            [f"{schema_name}.bot_engine_chat_session"],
        )
        if cursor.fetchone()[0] is not None:
            # Reserve page space for frequent HOT updates on active chat sessions.
            cursor.execute(
                f"ALTER TABLE {quoted_schema}.{quoted_session_table} SET (fillfactor = 70)"
            )

        cursor.execute(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = 'catalog_interaction'
              AND column_name = 'resource_key'
            """,
            [schema_name],
        )
        if cursor.fetchone() is not None:
            cursor.execute(
                """
                SELECT 1
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = %s
                  AND t.relname = 'catalog_interaction'
                  AND c.conname = 'excl_interaction_booking_slot_overlap'
                """,
                [schema_name],
            )
            if cursor.fetchone() is None:
                # Enforced outside migration_schema_context so public.btree_gist operators are in scope.
                cursor.execute(
                    f"""
                    ALTER TABLE {quoted_schema}.{quoted_interaction_table}
                    ADD CONSTRAINT excl_interaction_booking_slot_overlap
                    EXCLUDE USING gist ((resource_key::text) WITH =, slot_range WITH &&)
                    WHERE (
                        kind = 'booking'
                        AND status IN ('pending', 'confirmed')
                        AND slot_range IS NOT NULL
                    )
                    """
                )


def migrate_tenant_schema(
    schema_name: str,
    *,
    using: str = DEFAULT_DB_ALIAS,
    verbosity: int = 1,
) -> None:
    validate_tenant_schema_name(schema_name)
    ensure_btree_gist_extension(using=using)
    with migration_schema_context(schema_name, using=using):
        call_command(
            "migrate",
            database=using,
            verbosity=verbosity,
            interactive=False,
        )
    configure_tenant_storage_settings(schema_name, using=using)


def provision_tenant(
    *,
    slug: str,
    name: str,
    schema_name: str | None = None,
    config: dict | None = None,
    blueprint: str | None = None,
    using: str = DEFAULT_DB_ALIAS,
    verbosity: int = 1,
) -> tuple[Tenant, bool]:
    resolved_schema = schema_name or f"tenant_{slug.replace('-', '_').lower()}"
    validate_tenant_schema_name(resolved_schema)

    tenant, created = Tenant.objects.using(using).get_or_create(
        slug=slug,
        defaults={
            "name": name,
            "schema_name": resolved_schema,
            "config": config or {},
        },
    )
    if not created and tenant.schema_name != resolved_schema:
        raise ValueError(
            f"Tenant '{slug}' already exists with schema '{tenant.schema_name}'."
        )

    create_postgres_schema(tenant.schema_name, using=using)
    migrate_tenant_schema(tenant.schema_name, using=using, verbosity=verbosity)

    if blueprint:
        from tenancy.blueprints import apply_blueprint

        apply_blueprint(tenant, blueprint, using=using)

    return tenant, created
