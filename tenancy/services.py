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


def configure_tenant_storage_settings(
    schema_name: str,
    *,
    using: str = DEFAULT_DB_ALIAS,
) -> None:
    validate_tenant_schema_name(schema_name)
    conn = connections[using]
    quoted_schema = conn.ops.quote_name(schema_name)
    quoted_table = conn.ops.quote_name("bot_engine_chat_session")

    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s)",
            [f"{schema_name}.bot_engine_chat_session"],
        )
        if cursor.fetchone()[0] is not None:
            # Reserve page space for frequent HOT updates on active chat sessions.
            cursor.execute(
                f"ALTER TABLE {quoted_schema}.{quoted_table} SET (fillfactor = 70)"
            )


def migrate_tenant_schema(
    schema_name: str,
    *,
    using: str = DEFAULT_DB_ALIAS,
    verbosity: int = 1,
) -> None:
    validate_tenant_schema_name(schema_name)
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
