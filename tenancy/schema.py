# File: tenancy/schema.py
from contextlib import contextmanager
from contextvars import ContextVar
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DEFAULT_DB_ALIAS, connections, transaction

TENANT_SCHEMA_RE = re.compile(r"^tenant_[a-z][a-z0-9_]{1,50}$")

_current_schema: ContextVar[str] = ContextVar(
    "dialogmate_current_schema",
    default=settings.PUBLIC_SCHEMA_NAME,
)


def get_current_schema() -> str:
    return _current_schema.get()


def validate_tenant_schema_name(schema_name: str) -> str:
    if not isinstance(schema_name, str) or not TENANT_SCHEMA_RE.match(schema_name):
        raise ValidationError(
            "Tenant schema name must match '^tenant_[a-z][a-z0-9_]{1,50}$'."
        )
    return schema_name


def validate_schema_name(schema_name: str) -> str:
    if schema_name == settings.PUBLIC_SCHEMA_NAME:
        return schema_name
    return validate_tenant_schema_name(schema_name)


def _build_search_path_sql(conn, schema_name: str, include_public: bool) -> str:
    quoted_target = conn.ops.quote_name(schema_name)
    if not include_public or schema_name == settings.PUBLIC_SCHEMA_NAME:
        return quoted_target
    quoted_public = conn.ops.quote_name(settings.PUBLIC_SCHEMA_NAME)
    return f"{quoted_target}, {quoted_public}"


@contextmanager
def tenant_schema_context(schema_name: str, using: str = DEFAULT_DB_ALIAS):
    validate_schema_name(schema_name)
    conn = connections[using]
    previous_schema = get_current_schema()

    # SET LOCAL requires an active transaction and stays compatible with PgBouncer transaction pooling.
    with transaction.atomic(using=using):
        token = _current_schema.set(schema_name)
        try:
            search_path_sql = _build_search_path_sql(
                conn,
                schema_name,
                include_public=True,
            )
            with conn.cursor() as cursor:
                cursor.execute(f"SET LOCAL search_path TO {search_path_sql}")
            yield schema_name
        finally:
            _current_schema.reset(token)
            # Restore search_path explicitly in case this block is nested inside an outer transaction.
            if not conn.needs_rollback:
                restore_sql = _build_search_path_sql(
                    conn,
                    previous_schema,
                    include_public=(previous_schema != settings.PUBLIC_SCHEMA_NAME),
                )
                with conn.cursor() as cursor:
                    cursor.execute(f"SET LOCAL search_path TO {restore_sql}")


@contextmanager
def migration_schema_context(schema_name: str, using: str = DEFAULT_DB_ALIAS):
    validate_tenant_schema_name(schema_name)
    conn = connections[using]
    if conn.in_atomic_block:
        raise RuntimeError(
            "migration_schema_context cannot run inside an active atomic block."
        )

    token = _current_schema.set(schema_name)
    try:
        # Exclude public during tenant migrations so django_migrations is created inside the tenant schema.
        search_path_sql = _build_search_path_sql(
            conn,
            schema_name,
            include_public=False,
        )
        with conn.cursor() as cursor:
            cursor.execute(f"SET search_path TO {search_path_sql}")
        yield schema_name
    finally:
        _current_schema.reset(token)
        try:
            public_sql = _build_search_path_sql(
                conn,
                settings.PUBLIC_SCHEMA_NAME,
                include_public=False,
            )
            with conn.cursor() as cursor:
                cursor.execute(f"SET search_path TO {public_sql}")
        except Exception:
            conn.close()
