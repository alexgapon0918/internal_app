"""Record which clients' figures the system filled in itself.

EXSTNGIMPL-315. Two repairs in August 2026 rewrote mortgage_current_rate in
place, and only one of them replaced the client's number with ours:

* The "-1" repair (8,043 clients). The file said the rate was unknown, and
  the system substituted 2.25% or 5.75% from a rule. That value is OURS.
  After the write it is indistinguishable in the column from a reported
  rate, so without this import those clients -- and every savings figure
  built on their rate -- are shown as received data.

* The fraction repair (10,840 rows). A rate stored as 0.03 where 3% was
  meant, corrected per row to its own real number. That is a UNIT
  CONVERSION, not a substitution: the client's own value was always there,
  in the wrong format. Those rows stay ordinary reported data and are
  deliberately NOT imported. Passing that file is refused, so nobody
  mislabels 10,840 real rates as guesses by grabbing the wrong CSV.

Preview by default, matching the backfill_* convention in this repo.
"""

import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from sales_app import provenance
from sales_app.models import FieldProvenance
from sales_app.rate_repair import repaired_row_by_user

RATE_FIELD = "mortgageCurrentRate"
NOTE = "rate filled in by the -1 sentinel repair, Aug 2026"


class Command(BaseCommand):
    help = "Record the clients whose mortgage rate the system estimated."

    def add_arguments(self, parser):
        parser.add_argument(
            "--input-csv",
            required=True,
            help="CSV with a user_id column: the clients whose rate we filled in.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the rows. Without this the command only reports.",
        )

    def handle(self, *args, **options):
        path = Path(options["input_csv"])
        if not path.exists():
            raise CommandError(f"no such file: {path}")

        with path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))

        if not rows:
            raise CommandError(f"{path} has no rows")

        columns = set(rows[0].keys())
        if "old_rate" in columns or "new_rate" in columns:
            raise CommandError(
                f"{path} looks like the FRACTION repair backup (it has "
                f"old_rate/new_rate). That repair was a unit conversion, not "
                f"an estimate -- importing it would label {len(rows):,} real "
                f"reported rates as guesses. See this command's docstring."
            )
        if "user_id" not in columns:
            raise CommandError(
                f"{path} has no user_id column (found: {sorted(columns)})"
            )

        user_ids = []
        for row in rows:
            raw = (row.get("user_id") or "").strip()
            if not raw:
                continue
            try:
                user_ids.append(int(raw))
            except ValueError:
                raise CommandError(f"not a user_id: {raw!r}")

        unique_ids = sorted(set(user_ids))
        existing = set(
            FieldProvenance.objects.filter(
                field_key=RATE_FIELD, user_id__in=unique_ids
            ).values_list("user_id", flat=True)
        )
        to_write = [uid for uid in unique_ids if uid not in existing]

        self.stdout.write(f"file:            {path}")
        self.stdout.write(f"rows:            {len(rows):,}")
        self.stdout.write(f"distinct clients: {len(unique_ids):,}")
        self.stdout.write(f"already recorded: {len(existing):,}")
        self.stdout.write(f"to record:        {len(to_write):,}")
        self.stdout.write(
            f"marking {RATE_FIELD} as '{provenance.ESTIMATED.key}' "
            f"(shows as '{provenance.ESTIMATED.label}')"
        )

        if not options["apply"]:
            self.stdout.write(
                self.style.WARNING("preview only -- pass --apply to write")
            )
            return

        # Name the row each exception describes. A CSV of user_ids cannot say
        # which financial_status row was repaired, and a client can have
        # several -- writing user-scoped rows is what put a yellow dot on 168
        # clients' genuinely reported rates. Unresolved clients stay NULL,
        # which still means "any row"; never guess.
        rows_by_user = repaired_row_by_user(to_write)

        now = timezone.now()
        with transaction.atomic():
            FieldProvenance.objects.bulk_create(
                [
                    FieldProvenance(
                        user_id=uid,
                        field_key=RATE_FIELD,
                        source=provenance.ESTIMATED.key,
                        note=NOTE,
                        recorded_at=now,
                        financial_status_id=rows_by_user.get(uid),
                    )
                    for uid in to_write
                ],
                batch_size=1000,
            )

        self.stdout.write(self.style.SUCCESS(f"recorded {len(to_write):,} clients"))
