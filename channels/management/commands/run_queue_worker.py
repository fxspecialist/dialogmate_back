# File: channels/management/commands/run_queue_worker.py
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from channels.worker import reclaim_stale_processing_jobs, run_once


class Command(BaseCommand):
    help = "Run the PostgreSQL SKIP LOCKED queue worker for inbound and outbound messages."

    def add_arguments(self, parser):
        parser.add_argument(
            "--direction",
            choices=["all", "in", "out"],
            default="all",
            help="Queue direction to process.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=20,
            help="Maximum jobs per direction per polling cycle.",
        )
        parser.add_argument(
            "--poll-interval",
            type=float,
            default=0.5,
            help="Sleep interval in seconds when queue is idle.",
        )
        parser.add_argument(
            "--reclaim-interval",
            type=float,
            default=60.0,
            help="Interval in seconds between stale-lock recovery checks.",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process a single batch and exit.",
        )

    def handle(self, *args, **options):
        direction = options["direction"]
        batch_size = options["batch_size"]
        poll_interval = options["poll_interval"]
        reclaim_interval = options["reclaim_interval"]
        run_single = options["once"]

        last_reclaim = 0.0
        self.stdout.write(
            self.style.SUCCESS(
                f"Starting queue worker (direction={direction}, batch_size={batch_size})."
            )
        )

        try:
            while True:
                close_old_connections()
                now = time.monotonic()
                if now - last_reclaim >= reclaim_interval:
                    reclaimed = reclaim_stale_processing_jobs()
                    if reclaimed:
                        self.stdout.write(f"Reclaimed {reclaimed} stale processing job(s).")
                    last_reclaim = now

                in_count, out_count = run_once(
                    direction=direction,
                    batch_size=batch_size,
                )

                if in_count or out_count:
                    self.stdout.write(
                        f"Processed inbound={in_count}, outbound={out_count}."
                    )

                if run_single:
                    break

                if in_count == 0 and out_count == 0:
                    time.sleep(poll_interval)
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Queue worker stopped."))
