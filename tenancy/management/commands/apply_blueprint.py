# File: tenancy/management/commands/apply_blueprint.py
from django.core.management.base import BaseCommand, CommandError

from tenancy.blueprints import apply_blueprint
from tenancy.models import Tenant


class Command(BaseCommand):
    help = "Apply a composable industry blueprint JSON to an existing tenant schema."

    def add_arguments(self, parser):
        target_group = parser.add_mutually_exclusive_group(required=True)
        target_group.add_argument("--slug", help="Target tenant slug.")
        target_group.add_argument("--schema", help="Target tenant PostgreSQL schema name.")

        parser.add_argument(
            "--blueprint",
            required=True,
            help="Blueprint ID matching blueprints/<id>.json (e.g. real_estate_de_v1).",
        )
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Overwrite existing menu nodes and lexicon keys with blueprint defaults.",
        )

    def handle(self, *args, **options):
        slug = options.get("slug")
        schema = options.get("schema")
        blueprint_id = options["blueprint"]
        overwrite = options["overwrite"]

        if slug:
            tenant = Tenant.objects.filter(slug=slug).first()
        else:
            tenant = Tenant.objects.filter(schema_name=schema).first()

        if tenant is None:
            raise CommandError("Target tenant not found.")

        try:
            summary = apply_blueprint(
                tenant,
                blueprint_id,
                overwrite=overwrite,
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Applied blueprint '{blueprint_id}' to '{tenant.schema_name}' "
                f"(created={summary['nodes_created']}, updated={summary['nodes_updated']}, "
                f"indexes={summary['indexes_ensured']})."
            )
        )
