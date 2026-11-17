"""Point each provenance exception at the financial_status row it describes.

EXSTNGIMPL-315 follow-up. ``import_field_provenance`` was fed a CSV of distinct
user_ids, so every row it wrote names a client and not a row. The rate it
describes lives per ``financial_status`` row, and the profile renders only the
newest one -- so for a client whose repaired row is not the newest, the page
shows a yellow "Estimated" dot on a rate their file genuinely reported. Measured
on production 2026-08-19: 168 of 8,043.

The repaired rows are still identifiable. The "-1" repair substituted one of
exactly two values, and 8,042 of the 8,043 clients own exactly one row carrying
one of them.

**Anything ambiguous is left alone.** A NULL ``financial_status_id`` still means
"any row", which is exactly today's behaviour, so a client this command cannot
resolve is no worse off. Guessing could mark the wrong row, and there is no
evidence left to settle it -- the repair overwrote the originals in place.

Preview by default, matching the backfill_* convention in this repo.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import FieldProvenance, FinancialStatus
from sales_app.rate_repair import REPAIR_RATES, repaired_row_by_user

RATE_FIELD = "mortgageCurrentRate"


class Command(BaseCommand):
    help = "Scope each rate provenance exception to the row it describes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the ids. Without this the command only reports.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
            help="Rows per bulk_update batch (default: 1000).",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        batch_size = options["batch_size"]

        unscoped = list(
            FieldProvenance.objects.filter(
                field_key=RATE_FIELD, financial_status_id__isnull=True
            )
        )
        if not unscoped:
            self.stdout.write("nothing to do: every rate exception already names a row")
            return

        user_ids = {row.user_id for row in unscoped}

        resolved = repaired_row_by_user(user_ids)
        # Anything repaired_row_by_user declined to answer -- no repaired row,
        # or more than one -- stays NULL. Counted separately so the two reasons
        # are visible in the preview rather than lumped together.
        with_any = set(
            FinancialStatus.objects.filter(
                user_id__in=user_ids, mortgage_current_rate__in=REPAIR_RATES
            ).values_list("user_id", flat=True)
        )

        claimed, ambiguous, missing = [], 0, 0
        for row in unscoped:
            if row.user_id in resolved:
                row.financial_status_id = resolved[row.user_id]
                claimed.append(row)
            elif row.user_id in with_any:
                ambiguous += 1
            else:
                missing += 1

        self.stdout.write(f"rate exceptions naming no row: {len(unscoped):,}")
        self.stdout.write(f"  exactly one repaired row -> claimed : {len(claimed):,}")
        self.stdout.write(f"  several repaired rows    -> left NULL: {ambiguous:,}")
        self.stdout.write(f"  no repaired row          -> left NULL: {missing:,}")

        if not apply_changes:
            self.stdout.write(
                self.style.WARNING("preview only -- pass --apply to write")
            )
            return

        written = 0
        for start in range(0, len(claimed), batch_size):
            chunk = claimed[start : start + batch_size]
            with transaction.atomic():
                FieldProvenance.objects.bulk_update(
                    chunk, ["financial_status_id"], batch_size=batch_size
                )
            written += len(chunk)
            self.stdout.write(f"  updated {written}/{len(claimed)}")

        self.stdout.write(
            self.style.SUCCESS(
                f"scoped {written:,} exceptions; "
                f"{ambiguous + missing:,} left unchanged"
            )
        )
