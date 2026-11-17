"""Fill property_records' cross-validation columns and property_liens from stored payloads.

Every PropertyRecord keeps the vendor response whole in `payload`, so the
columns added in 0057 can be derived for every client already pulled without
spending a single vendor call. This command does exactly that and nothing
else: it never calls RealEstateAPI and never writes users or financial_status.

    python manage.py backfill_property_crossval            # rows never extracted, or by an older version
    python manage.py backfill_property_crossval --all      # every row
    python manage.py backfill_property_crossval --dry-run  # count only

Idempotent: a row is rewritten from its own payload, so running twice gives
the same result.
"""

from django.core.management.base import BaseCommand
from django.db.models import Q

from sales_app.completeness.crossval import CROSSVAL_VERSION
from sales_app.completeness.store import refresh_crossval
from sales_app.models import PropertyRecord


class Command(BaseCommand):
    help = "Derive the title cross-validation columns and liens from stored payloads (no vendor calls)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--all",
            action="store_true",
            help="Re-extract every row, not only stale ones.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count the rows that would be rewritten.",
        )
        parser.add_argument("--batch-size", type=int, default=500)

    def handle(self, *args, **options):
        rows = PropertyRecord.objects.exclude(outcome=PropertyRecord.Outcome.ERROR)
        if not options["all"]:
            rows = rows.filter(
                Q(crossval_version__isnull=True)
                | Q(crossval_version__lt=CROSSVAL_VERSION)
            )
        total = rows.count()
        if options["dry_run"]:
            self.stdout.write(
                f"{total} property record(s) would be re-extracted (no vendor calls)."
            )
            return

        done = 0
        for record in rows.order_by("pk").iterator(chunk_size=options["batch_size"]):
            if refresh_crossval(record):
                done += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"Re-extracted {done} of {total} property record(s); no vendor calls."
            )
        )
