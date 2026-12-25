# File: tenancy/management/commands/migrate_tenants.py
from django.core.management.base import BaseCommand, CommandError

from tenancy.models import Tenant
from tenancy.services import migrate_tenant_schema


class Command(BaseCommand):
    help = "Apply tenant-app migrations across one or all active tenant schemas."

    def add_arguments(self, parser):
        parser.add_argument(
            "--schema",
            default=None,
            help="Migrate only the specified tenant schema.",
        )

    def handle(self, *args, **options):
        schema_arg = options["schema"]
        if schema_arg:
            tenants = Tenant.objects.filter(schema_name=schema_arg)
            if not tenants.exists():
                raise CommandError(f"Tenant with schema '{schema_arg}' not found.")
        else:
            tenants = Tenant.objects.filter(is_active=True)

        count = 0
        for tenant in tenants:
            self.stdout.write(f"Migrating schema '{tenant.schema_name}'...")
            migrate_tenant_schema(
                tenant.schema_name,
                verbosity=options["verbosity"],
            )
            count += 1

        self.stdout.write(
            self.style.SUCCESS(f"Completed migrations for {count} tenant schema(s).")
        )
