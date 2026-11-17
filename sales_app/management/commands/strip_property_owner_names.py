"""Remove owner/borrower names from stored Pre-Fi property_entries.raw_payload.

New pulls are stripped on write (prefi.properties.strip_names). This cleans the
rows written before that. `owner_names` is not touched, OpenLoans is kept.

    python manage.py strip_property_owner_names           # count only
    python manage.py strip_property_owner_names --apply   # rewrite

Idempotent: a stripped row equals its own strip, so a second run changes 0.
Prints counts only, never names.
"""

from django.core.management.base import BaseCommand

from sales_app.models import PropertyEntry
from sales_app.utils.prefi.properties import strip_names


class Command(BaseCommand):
    help = "Strip owner/borrower names from property_entries.raw_payload. Previews unless --apply."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Rewrite the rows. Without this, only count.",
        )

    def handle(self, *args, **options):
        rows = PropertyEntry.objects.filter(raw_payload__isnull=False).only(
            "pk", "raw_payload"
        )
        total = changed = 0
        for row in rows.iterator(chunk_size=500):
            total += 1
            if not isinstance(row.raw_payload, dict):
                continue
            clean = strip_names(row.raw_payload)
            if clean == row.raw_payload:
                continue
            changed += 1
            if options["apply"]:
                # .update(): no save() side effects, fetched_at stays the pull time.
                PropertyEntry.objects.filter(pk=row.pk).update(raw_payload=clean)
        verb = "Stripped" if options["apply"] else "Would strip"
        self.stdout.write(f"{verb} names from {changed} of {total} raw_payload row(s).")
