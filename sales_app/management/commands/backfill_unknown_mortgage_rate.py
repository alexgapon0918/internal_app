"""
EXSTNGIMPL-315: replace the -1 "rate not available" sentinel in
financial_status.mortgage_current_rate with an era-appropriate assumed rate.

    originated Apr 2020 - Feb 2022 -> 2.25%
    everything else, no date included -> 5.75%

Writes nothing unless --apply is given, so a bare run is a safe preview.

This is a command rather than a data migration on purpose: the vendor keeps
writing -1 on every import, so the column refills and this has to be runnable
again. ``services.resolve_unknown_mortgage_rate`` guards the engine in between.

After applying, recompute the stored savings for the rows that moved -- the
command prints the user ids and can write them straight to a CSV:

    python manage.py backfill_unknown_mortgage_rate --apply --write-user-csv ids.csv
    python manage.py precompute_savings --input-csv ids.csv
"""

import csv
import logging
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sales_app.models import FinancialStatus
from sales_app.services import (
    UNKNOWN_RATE_FALLBACK_DEFAULT,
    UNKNOWN_RATE_FALLBACK_LOW_ERA,
    UNKNOWN_RATE_SENTINEL,
    resolve_unknown_mortgage_rate,
)

logger = logging.getLogger(__name__)


def rate_updates_for(rows):
    """Decide what to write, given (financial_status_id, rate, loan_date) rows.

    Only sentinel rows are returned, so a row whose rate is real, zero or NULL
    is never rewritten.
    """
    updates = []
    for financial_status_id, rate, original_loan_date in rows:
        if rate is None or float(rate) != UNKNOWN_RATE_SENTINEL:
            continue
        updates.append(
            (financial_status_id, resolve_unknown_mortgage_rate(rate, original_loan_date))
        )
    return updates


class Command(BaseCommand):
    help = (
        "Replace the -1 mortgage_current_rate sentinel with 2.25 (loans originated "
        "Apr 2020 - Feb 2022) or 5.75 (everything else). Previews unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually write. Without this the command only reports.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
            help="Rows per bulk_update batch (default: 1000).",
        )
        parser.add_argument(
            "--write-user-csv",
            type=str,
            default=None,
            help="Write the affected user ids to this path, for precompute_savings.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        batch_size = options["batch_size"]
        csv_path = options["write_user_csv"]

        if batch_size < 1:
            raise CommandError("--batch-size must be at least 1")

        rows = list(
            FinancialStatus.objects.filter(
                mortgage_current_rate=UNKNOWN_RATE_SENTINEL
            ).values_list(
                "financial_status_id", "mortgage_current_rate", "original_loan_date", "user_id"
            )
        )
        updates = rate_updates_for([(r[0], r[1], r[2]) for r in rows])
        user_ids = [r[3] for r in rows if r[3] is not None]

        low_era = sum(1 for _, rate in updates if rate == UNKNOWN_RATE_FALLBACK_LOW_ERA)
        default = len(updates) - low_era

        self.stdout.write(f"sentinel rows found: {len(rows)}")
        self.stdout.write(
            f"  Apr 2020 - Feb 2022 -> {UNKNOWN_RATE_FALLBACK_LOW_ERA}: {low_era}"
        )
        self.stdout.write(
            f"  everything else     -> {UNKNOWN_RATE_FALLBACK_DEFAULT}: {default}"
        )
        self.stdout.write(f"distinct users affected: {len(set(user_ids))}")

        if csv_path:
            with open(csv_path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["user_id"])
                for user_id in dict.fromkeys(user_ids):
                    writer.writerow([user_id])
            self.stdout.write(f"wrote {len(set(user_ids))} user ids to {csv_path}")

        if not apply_changes:
            self.stdout.write(self.style.WARNING("preview only -- pass --apply to write"))
            return

        by_id = dict(updates)
        written = 0
        for start in range(0, len(updates), batch_size):
            chunk_ids = [fs_id for fs_id, _ in updates[start : start + batch_size]]
            with transaction.atomic():
                objects = list(
                    FinancialStatus.objects.filter(financial_status_id__in=chunk_ids)
                )
                for obj in objects:
                    obj.mortgage_current_rate = Decimal(
                        str(by_id[obj.financial_status_id])
                    )
                FinancialStatus.objects.bulk_update(
                    objects, ["mortgage_current_rate"], batch_size=batch_size
                )
            written += len(objects)
            self.stdout.write(f"  updated {written}/{len(updates)}")

        remaining = FinancialStatus.objects.filter(
            mortgage_current_rate=UNKNOWN_RATE_SENTINEL
        ).count()
        self.stdout.write(
            self.style.SUCCESS(f"updated {written} rows; {remaining} sentinel rows remain")
        )
        logger.info(
            "backfill_unknown_mortgage_rate: updated %s rows, %s remaining",
            written,
            remaining,
        )
