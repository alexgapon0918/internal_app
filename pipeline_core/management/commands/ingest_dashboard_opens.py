"""Catch up dashboard opens from dashboard_access_log into the stage log (GV-04).

    python manage.py ingest_dashboard_opens              # rows above the last one ingested
    python manage.py ingest_dashboard_opens --all        # every row (idempotent)
    python manage.py ingest_dashboard_opens --dry-run    # counts only, writes nothing

The live path is the dashboard Lambda's ping to /pipeline/events/dashboard-opened/;
this is the catch-up for pings that never arrived and for the history before it.
There is no scheduler in this repo, so someone runs it.

shortcut: the default run starts above the highest row already ingested, so a
lost ping BELOW that mark is only picked up by --all; run --all after an outage,
or add a gap scan if pings get lost often.

Prints counts only, never a client value. Not in prod_guard.ALLOWED_ON_PROD:
running it on production is its own reviewed change (ISA-17).
"""

from collections import Counter

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models import BigIntegerField, Max
from django.db.models.functions import Cast, Substr

from pipeline_core import capture
from pipeline_core.models import StageEvent


def highest_ingested_row_id():
    prefix = capture.DASHBOARD_EVENT_PREFIX
    return (
        StageEvent.objects.filter(event_id__startswith=prefix).aggregate(
            top=Max(Cast(Substr("event_id", len(prefix) + 1), BigIntegerField()))
        )["top"]
        or 0
    )


class Command(BaseCommand):
    help = "Record borrower dashboard opens from dashboard_access_log as stage events."

    def add_arguments(self, parser):
        parser.add_argument(
            "--all", action="store_true", help="Rescan every row, not only new ones."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Count only; write nothing."
        )

    def handle(self, *args, **options):
        after = 0 if options["all"] else highest_ingested_row_id()
        with connection.cursor() as cur:
            cur.execute(
                f"SELECT {capture.DASHBOARD_LOG_COLUMNS} FROM dashboard_access_log "
                "WHERE id > %s ORDER BY id",
                [after],
            )
            rows = cur.fetchall()
        outcomes = Counter(
            capture.record_dashboard_row(row, dry_run=options["dry_run"]).outcome
            for row in rows
        )
        counts = {
            "seen": len(rows),
            "borrower opens": len(rows) - outcomes[capture.NOT_BORROWER_OPEN],
            "recorded": outcomes[capture.RECORDED],
            "already recorded": outcomes[capture.ALREADY_RECORDED],
            "staff/failed skipped": outcomes[capture.NOT_BORROWER_OPEN],
            "no opportunity": outcomes[capture.NO_OPEN_OPPORTUNITY],
        }
        self.stdout.write(
            f"Rows after id {after}" + (" (dry run)" * options["dry_run"])
        )
        for name, value in counts.items():
            self.stdout.write(f"  {name.ljust(20)}  {value:>9,}")
