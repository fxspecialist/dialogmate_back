# File: tenancy/routers.py
from django.conf import settings

from tenancy.schema import get_current_schema


class TenantSchemaRouter:
    def allow_relation(self, obj1, obj2, **hints):
        app1 = obj1._meta.app_label
        app2 = obj2._meta.app_label
        shared = settings.SHARED_APP_LABELS
        tenant = settings.TENANT_APP_LABELS

        if app1 in shared and app2 in shared:
            return True
        if app1 in tenant and app2 in tenant:
            return True
        if (app1 in shared and app2 in tenant) or (app1 in tenant and app2 in shared):
            return False
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        current_schema = get_current_schema()
        if current_schema == settings.PUBLIC_SCHEMA_NAME:
            return app_label in settings.SHARED_APP_LABELS
        return app_label in settings.TENANT_APP_LABELS
