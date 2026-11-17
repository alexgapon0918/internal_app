"""Back-fill the God View entity graph from legacy rows. DRY RUN BY DEFAULT.

    python manage.py backfill_pipeline_graph                  # counts only, reads only
    python manage.py backfill_pipeline_graph --apply          # writes what is missing
    python manage.py backfill_pipeline_graph --broker-company "OM Mortgage LLC" --apply

The dry run reads and never writes: no transaction is opened for writing, so
it is safe on a read replica. Re-running after --apply plans nothing.

Counts only, never client values: the output names no person, address or
balance, so it can be pasted into a ticket.

Not in prod_guard.ALLOWED_ON_PROD. Running it on production is a separate,
reviewed change (ISA-17).
"""

import json

from django.core.management.base import BaseCommand
from django.db import connections

from pipeline_core.backfill import apply_plan, build_plan


class Command(BaseCommand):
    help = "Back-fill persons, households, properties, liens and opportunities (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write. Without it, nothing is written.",
        )
        parser.add_argument(
            "--broker-company",
            metavar="NAME",
            help="Broker company for opportunities whose owner gives none.",
        )
        parser.add_argument(
            "--json", metavar="PATH", help="Also write the counts to this file."
        )

    def handle(self, *args, **options):
        db = connections["default"].settings_dict
        self.stdout.write(
            f"Target database: {db.get('NAME')} on {db.get('HOST') or 'localhost'}"
        )
        plan = build_plan(default_company_name=options["broker_company"])
        counts = dict(sorted(plan.counts.items()))
        width = max(map(len, counts), default=0)
        for name, value in counts.items():
            self.stdout.write(f"  {name.ljust(width)}  {value:>9,}")
        if options["json"]:
            with open(options["json"], "w") as fh:
                json.dump(counts, fh, indent=2)
        if not options["apply"]:
            self.stdout.write(
                self.style.WARNING(
                    "Dry run. Nothing written. Re-run with --apply to write."
                )
            )
            return
        created = apply_plan(plan)
        self.stdout.write(
            self.style.SUCCESS(f"Applied. {created:,} opportunities created.")
        )
