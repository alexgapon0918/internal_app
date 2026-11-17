"""
EXSTNGIMPL-315: repair mortgage_current_rate rows stored as a decimal fraction.

The column holds a percent -- 3.00 means 3%. One import wrote the fraction
instead (0.03 for 3%): the vendor column is "Current Rate %" and
``transfer_insert_financial_status.format_financial_row`` stores it verbatim,
so a percent-formatted spreadsheet column lands as its raw value. 10,836 of the
affected rows carry created_at 2026-04-21.

Only values <= 0.09 are rewritten, because only those multiply into a credible
1%-9%. The rule first drafted on the ticket (0 < rate < 0.5) would also rewrite
the five rows holding 0.13, 0.13, 0.25, 0.28 and 0.42 into 13%-42% mortgages --
an absurd value wearing a plausible format, which is harder to spot later than
the broken one. Those, the values in [0.5, 1), the 336 zeros and the single NULL
are left to ``services.resolve_unknown_mortgage_rate``.

Writes nothing unless --apply is given, so a bare run is a safe preview.

The rate feeds seven sites in services.py, and where original_loan_amount and
mortgage_term_length are both present it is used to RECOMPUTE the current
mortgage payment (services.py:2348) -- so the stored savings must be recomputed
after applying, not just the display refreshed:

    python manage.py backfill_fraction_mortgage_rate --apply \
        --write-backup-csv rates_before.csv --write-user-csv ids.csv
    python manage.py precompute_savings --input-csv ids.csv

--apply is refused without --write-backup-csv. Nothing in the new value says
where it came from -- a rescaled 0.03 and a genuine 3.00 are the same number --
so a reversal has to read the previous rate back from that file, row by row.
"""

import csv
import logging
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sales_app.models import FinancialStatus

logger = logging.getLogger(__name__)

# Highest fraction that scales into a credible mortgage rate (0.09 -> 9%).
FRACTION_MAX = Decimal("0.09")
FRACTION_MIN = Decimal("0")
PERCENT_SCALE = Decimal("100")
CENTS = Decimal("0.01")


def fraction_rate_updates_for(rows):
    """Decide what to write, given (financial_status_id, rate) rows.

    Returns only rows in (0, FRACTION_MAX]. A real rate, zero, the -1 sentinel,
    NULL and the ambiguous band above 0.09 are all left untouched.
    """
    updates = []
    for financial_status_id, rate in rows:
        if rate is None:
            continue
        rate = Decimal(str(rate))
        if not (FRACTION_MIN < rate <= FRACTION_MAX):
            continue
        updates.append((financial_status_id, (rate * PERCENT_SCALE).quantize(CENTS)))
    return updates


def backup_rows(rows, updates):
    """Pair every row this run will rewrite with its previous value.

    Returned as (financial_status_id, old_rate, new_rate). The old value has to
    be recorded row by row: a reversal derived from the new value alone would
    have to assume "divide by 100 where the rate is 1-9", which would also hit
    every client who legitimately holds a 3% mortgage.
    """
    new_by_id = dict(updates)
    return [
        (financial_status_id, rate, new_by_id[financial_status_id])
        for financial_status_id, rate, _user_id, _created_at in rows
        if financial_status_id in new_by_id
    ]


def batch_counts(rows, in_scope):
    """Count in-scope rows per import batch, keyed by ISO date.

    created_at is a DateField on FinancialStatus but a datetime elsewhere, so
    accept either and ignore rows that carry no date at all.
    """
    counts = {}
    for financial_status_id, _rate, _user_id, created_at in rows:
        if financial_status_id not in in_scope or created_at is None:
            continue
        key = (
            created_at.date() if hasattr(created_at, "date") else created_at
        ).isoformat()
        counts[key] = counts.get(key, 0) + 1
    return counts


class Command(BaseCommand):
    help = (
        "Rescale mortgage_current_rate values stored as a decimal fraction "
        "(0.03 meaning 3%) back to a percent. Previews unless --apply."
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
        parser.add_argument(
            "--write-backup-csv",
            type=str,
            default=None,
            help=(
                "Write financial_status_id, previous rate and new rate to this "
                "path before writing. Required with --apply."
            ),
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        batch_size = options["batch_size"]
        csv_path = options["write_user_csv"]
        backup_path = options["write_backup_csv"]

        if batch_size < 1:
            raise CommandError("--batch-size must be at least 1")

        if apply_changes and not backup_path:
            raise CommandError(
                "--apply rewrites rows in place; pass --write-backup-csv PATH so the "
                "previous rates are recorded. Reversing from the new value alone is "
                "not possible -- a rescaled 0.03 and a genuine 3.00 are the same number."
            )

        rows = list(
            FinancialStatus.objects.filter(
                mortgage_current_rate__gt=FRACTION_MIN,
                mortgage_current_rate__lt=Decimal("1"),
            ).values_list(
                "financial_status_id", "mortgage_current_rate", "user_id", "created_at"
            )
        )
        updates = fraction_rate_updates_for([(r[0], r[1]) for r in rows])
        in_scope = {financial_status_id for financial_status_id, _ in updates}

        skipped = [r for r in rows if r[0] not in in_scope]
        user_ids = [r[2] for r in rows if r[0] in in_scope and r[2] is not None]

        self.stdout.write(f"rows with a rate in (0, 1): {len(rows)}")
        self.stdout.write(f"  in scope, <= {FRACTION_MAX} -> rescaled: {len(updates)}")
        self.stdout.write(f"  left for the unknown-rate fallback: {len(skipped)}")
        for _, rate, _, _ in sorted(skipped, key=lambda r: r[1]):
            self.stdout.write(f"    {rate} left as is")
        self.stdout.write(f"distinct users affected: {len(set(user_ids))}")

        for batch, count in sorted(
            batch_counts(rows, in_scope).items(), key=lambda kv: -kv[1]
        )[:5]:
            self.stdout.write(f"  import batch {batch}: {count}")

        if csv_path:
            with open(csv_path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["user_id"])
                for user_id in dict.fromkeys(user_ids):
                    writer.writerow([user_id])
            self.stdout.write(f"wrote {len(set(user_ids))} user ids to {csv_path}")

        if backup_path:
            recorded = backup_rows(rows, updates)
            with open(backup_path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["financial_status_id", "old_rate", "new_rate"])
                for financial_status_id, old_rate, new_rate in recorded:
                    writer.writerow([financial_status_id, old_rate, new_rate])
            self.stdout.write(f"wrote {len(recorded)} previous rates to {backup_path}")

        if not apply_changes:
            self.stdout.write(
                self.style.WARNING("preview only -- pass --apply to write")
            )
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
                    obj.mortgage_current_rate = by_id[obj.financial_status_id]
                FinancialStatus.objects.bulk_update(
                    objects, ["mortgage_current_rate"], batch_size=batch_size
                )
            written += len(objects)
            self.stdout.write(f"  updated {written}/{len(updates)}")

        remaining = FinancialStatus.objects.filter(
            mortgage_current_rate__gt=FRACTION_MIN,
            mortgage_current_rate__lte=FRACTION_MAX,
        ).count()
        self.stdout.write(
            self.style.SUCCESS(
                f"updated {written} rows; {remaining} fraction rows remain"
            )
        )
        logger.info(
            "backfill_fraction_mortgage_rate: updated %s rows, %s remaining",
            written,
            remaining,
        )
