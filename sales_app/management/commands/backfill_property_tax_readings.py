"""Load the county tax readings we already hold into PropertyTaxReading.

EXSTNGIMPL-312. Every PropertyDetail response we have ever bought was stored
whole in PropertyRecord.payload ("so a new field is a migration, not a
re-fetch") and every one of them carries a taxInfo block we never read. This
command reads them. It spends NO vendor calls and touches no other table.

Measured on the live database 2026-09-24: 1,083 property_records rows, of
which 1,039 carry a tax amount and 1,069 a tax year -- so roughly a thousand
clients get their county tax figure the moment this runs, instead of waiting
for someone to open their property page.

Safe to run repeatedly. Readings are keyed on (user_id, tax_year), so a
second run updates the same rows rather than creating new ones; that is the
same idempotency that stops rep page views from manufacturing a fake trend.

    manage.py backfill_property_tax_readings --dry-run
    manage.py backfill_property_tax_readings
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import PropertyRecord, PropertyTaxReading
from django.db.models import Count

from sales_app.property_tax import record_reading, tax_snapshot


class Command(BaseCommand):
    help = "Populate PropertyTaxReading from already-stored PropertyDetail payloads."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be written without writing anything.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Stop after this many property_records rows.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        limit = options["limit"]

        # An ERROR row's payload is whatever came back from a failed call and
        # is not a county answer -- store.py excludes it from the deed columns
        # for the same reason, and it must not become a tax reading either.
        records = (
            PropertyRecord.objects.exclude(payload=None)
            .exclude(outcome=PropertyRecord.Outcome.ERROR)
            .order_by("user_id")
        )
        if limit:
            records = records[:limit]

        seen = written = no_amount = no_year = 0
        years = {}

        with transaction.atomic():
            for record in records.iterator(chunk_size=200):
                seen += 1
                snapshot = tax_snapshot(record.payload)
                if snapshot.annual_amount is None:
                    no_amount += 1
                    continue
                if snapshot.tax_year is None:
                    # An amount we cannot date is unusable: it would render as
                    # this year's bill, and readings on file span 2019-2026.
                    # It also has no key, since identity here IS the tax year.
                    no_year += 1
                    continue

                years[snapshot.tax_year] = years.get(snapshot.tax_year, 0) + 1
                written += 1
                if not dry_run:
                    record_reading(record)

            if dry_run:
                transaction.set_rollback(True)

        self.stdout.write(f"property_records scanned : {seen}")
        self.stdout.write(f"readings written         : {written}")
        self.stdout.write(f"skipped, no tax amount   : {no_amount}")
        self.stdout.write(f"skipped, no tax year     : {no_year}")
        for year in sorted(years):
            self.stdout.write(f"  tax year {year}: {years[year]}")

        if dry_run:
            self.stdout.write(self.style.WARNING("dry run -- nothing written"))
        else:
            total = PropertyTaxReading.objects.count()
            clients = PropertyTaxReading.objects.values("user_id").distinct().count()
            self.stdout.write(
                self.style.SUCCESS(f"rows now: {total} across {clients} clients")
            )
            # The number that matters for the ticket: a client needs two
            # readings in two different tax years before any increase can be
            # reported. Expect zero for about a year.
            # Clients holding two or more DISTINCT tax years AT ONE HOUSE --
            # not total - clients, which counts extra rows (review of #405).
            # A client with three readings in one year is comparable with
            # nothing, and neither is one whose two years sit either side of
            # a move: tax_for_client only ever compares within an address, so
            # counting across addresses here would promise trends that the
            # Portal will not show.
            per_house = (
                PropertyTaxReading.objects.values("user_id", "address_used")
                .annotate(years=Count("tax_year", distinct=True))
                .filter(years__gte=2)
            )
            comparable = len({row["user_id"] for row in per_house})
            self.stdout.write(
                f"clients with a second tax year (comparable): {comparable}"
            )
