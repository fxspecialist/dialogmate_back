# File: channels/management/commands/send_booking_reminders.py
from django.core.management.base import BaseCommand, CommandError

from channels.notifications import dispatch_booking_reminders_for_tenant
from tenancy.models import Tenant


class Command(BaseCommand):
    help = "Enqueue upcoming booking reminders across one or all active tenant schemas."

    def add_arguments(self, parser):
        parser.add_argument(
            "--schema",
            default=None,
            help="Process only the specified tenant schema.",
        )
        parser.add_argument(
            "--lookahead-hours",
            type=int,
            default=24,
            help="Hours ahead to scan for confirmed upcoming bookings (default: 24).",
        )
        parser.add_argument(
            "--force-template",
            action="store_true",
            help="Always send WhatsApp reminders as templates even within the 24h window.",
        )

    def handle(self, *args, **options):
        schema_arg = options["schema"]
        lookahead_hours = options["lookahead_hours"]
        force_template = options["force_template"]

        if schema_arg:
            tenants = list(Tenant.objects.filter(schema_name=schema_arg, is_active=True))
            if not tenants:
                raise CommandError(f"Active tenant with schema '{schema_arg}' not found.")
        else:
            tenants = list(Tenant.objects.filter(is_active=True).order_by("id"))

        total_checked = 0
        total_enqueued = 0
        total_skipped = 0

        for tenant in tenants:
            summary = dispatch_booking_reminders_for_tenant(
                tenant,
                lookahead_hours=lookahead_hours,
                force_template=force_template,
            )
            total_checked += summary["checked"]
            total_enqueued += summary["enqueued"]
            total_skipped += summary["skipped"]

        self.stdout.write(
            self.style.SUCCESS(
                f"Booking reminders completed for {len(tenants)} tenant(s): "
                f"checked={total_checked}, enqueued={total_enqueued}, skipped={total_skipped}."
            )
        )
