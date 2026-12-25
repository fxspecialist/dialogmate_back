# File: tenancy/management/commands/provision_tenant.py
from django.core.management.base import BaseCommand, CommandError

from tenancy.services import provision_tenant


class Command(BaseCommand):
    help = "Create a tenant record, its PostgreSQL schema, and apply tenant migrations."

    def add_arguments(self, parser):
        parser.add_argument("--slug", required=True, help="Unique tenant slug.")
        parser.add_argument("--name", required=True, help="Tenant display name.")
        parser.add_argument(
            "--schema",
            default=None,
            help="Optional PostgreSQL schema name (defaults to tenant_<slug>).",
        )
        parser.add_argument(
            "--blueprint",
            default=None,
            help="Optional blueprint ID to apply after migration (e.g. real_estate_de_v1).",
        )

    def handle(self, *args, **options):
        try:
            tenant, created = provision_tenant(
                slug=options["slug"],
                name=options["name"],
                schema_name=options["schema"],
                blueprint=options["blueprint"],
                verbosity=options["verbosity"],
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        action = "Created and migrated" if created else "Verified and migrated"
        suffix = f" with blueprint '{options['blueprint']}'" if options["blueprint"] else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{action} tenant '{tenant.slug}' on schema '{tenant.schema_name}'{suffix}."
            )
        )
