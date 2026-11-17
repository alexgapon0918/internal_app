"""
Management command to precompute and cache monthly savings for all users.

Populates cached_monthly_savings on each user's latest FinancialStatus row.

Modes:
- Default: full refresh for every user in the database.
- --input-csv PATH: only user_id values listed in the CSV (column user_id by default).
- --only-null: only latest rows where cached_monthly_savings is NULL (can combine with --input-csv).

A product base-rate change marks its clients' rows NULL and recomputes them in
the background (sales_app/savings_refresh.py); run --only-null to finish any
the web process did not reach. Run in full after bulk imports, a rate changed
with raw SQL or a migration, a deploy that changes pricing code, or whenever
the sort cache should match current calculation logic.
"""

import csv
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, OuterRef, Subquery

from sales_app.models import Users, FinancialStatus
from sales_app.savings_refresh import compute_latest_savings

logger = logging.getLogger(__name__)


def _read_user_ids_from_csv(csv_path, column_name):
    """Return ordered unique user_ids from CSV. Raises CommandError on bad input."""
    try:
        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                raise CommandError(f"CSV is empty or has no header: {csv_path}")
            if column_name not in reader.fieldnames:
                raise CommandError(
                    f"Column {column_name!r} not found. Columns: {reader.fieldnames}"
                )
            user_ids = []
            bad_rows = []
            for i, row in enumerate(reader, start=2):
                raw = row.get(column_name)
                if raw is None or str(raw).strip() == "":
                    continue
                try:
                    user_ids.append(int(str(raw).strip()))
                except ValueError:
                    bad_rows.append((i, raw))
    except OSError as e:
        raise CommandError(f"Cannot read {csv_path}: {e}") from e

    if bad_rows:
        sample = ", ".join(f"row {r}: {v!r}" for r, v in bad_rows[:5])
        raise CommandError(f"Non-integer user_id values ({sample})")

    return list(dict.fromkeys(user_ids))


class Command(BaseCommand):
    help = (
        "Recompute cached_monthly_savings on each user's latest financial_status. "
        "Default: all users. Use --input-csv to limit to IDs from a CSV."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
            help="Number of users to process per batch (default: 1000)",
        )
        parser.add_argument(
            "--input-csv",
            type=str,
            default=None,
            help=(
                "Path to CSV with a user id column (default column name: user_id). "
                "Only those users are recomputed. Incompatible with --user-id."
            ),
        )
        parser.add_argument(
            "--user-id-column",
            type=str,
            default="user_id",
            help="CSV column name for user id when using --input-csv (default: user_id)",
        )
        parser.add_argument(
            "--only-null",
            action="store_true",
            help=(
                "Only process users whose latest financial_status has cached_monthly_savings "
                "NULL. With --input-csv, only CSV ids that also have NULL cache are processed."
            ),
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help=(
                "No longer required: full recompute is the default. Kept for backward "
                "compatibility with old scripts."
            ),
        )
        parser.add_argument(
            "--use-cache",
            action="store_true",
            help="Use cached financial data if available (default: False, recompute all)",
        )
        parser.add_argument(
            "--user-id",
            type=int,
            help="Test mode: process only this specific user_id (always recomputes)",
        )

    def handle(self, *args, **options):
        batch_size = options["batch_size"]
        use_cache = options.get("use_cache", False)
        test_user_id = options.get("user_id")
        only_null = options.get("only_null", False)
        input_csv = options.get("input_csv")
        user_id_column = options.get("user_id_column") or "user_id"

        if test_user_id and input_csv:
            raise CommandError("Cannot use --user-id and --input-csv together.")

        processed_count = 0
        updated_count = 0
        skipped_no_fs = 0
        errors = []

        latest_fs_subq = Subquery(
            FinancialStatus.objects.filter(user_id=OuterRef("user_id"))
            .order_by("-created_at", "financial_status_id")
            .values("financial_status_id")[:1]
        )

        def _null_cache_user_ids_set():
            return set(
                FinancialStatus.objects.annotate(_latest_id=latest_fs_subq)
                .filter(
                    financial_status_id=F("_latest_id"),
                    cached_monthly_savings__isnull=True,
                )
                .values_list("user_id", flat=True)
            )

        # Build batches: either a list of ids (csv / test) or queryset slices (full / only-null)
        csv_user_ids = None
        user_ids_queryset = None

        if test_user_id:
            total_users = 1
            logger.info(f"TEST MODE: Processing only user_id {test_user_id}")
        elif input_csv:
            csv_user_ids = _read_user_ids_from_csv(input_csv, user_id_column)
            if not csv_user_ids:
                self.stdout.write(self.style.WARNING("No user_id values found in CSV."))
                return
            if only_null:
                before = len(csv_user_ids)
                null_set = _null_cache_user_ids_set()
                csv_user_ids = [uid for uid in csv_user_ids if uid in null_set]
                logger.info(
                    f"CSV listed {before} user_id(s); after --only-null: {len(csv_user_ids)} "
                    f"with NULL cached_monthly_savings on latest financial_status"
                )
                if not csv_user_ids:
                    self.stdout.write(
                        self.style.WARNING(
                            "No CSV users left after --only-null filter."
                        )
                    )
                    return
            total_users = len(csv_user_ids)
            logger.info(
                f"Starting precompute_savings from CSV {input_csv!r}: {total_users} user_id(s) "
                f"(batch size: {batch_size})"
            )
        elif only_null:
            user_ids_queryset = (
                FinancialStatus.objects.annotate(_latest_id=latest_fs_subq)
                .filter(
                    financial_status_id=F("_latest_id"),
                    cached_monthly_savings__isnull=True,
                )
                .values_list("user_id", flat=True)
                .order_by("user_id")
            )
            total_users = user_ids_queryset.count()
            logger.info(
                f"Starting precompute_savings (--only-null) for {total_users} users with NULL "
                f"cached_monthly_savings (latest financial_status only, batch size: {batch_size})"
            )
        else:
            user_ids_queryset = Users.objects.order_by("user_id").values_list(
                "user_id", flat=True
            )
            total_users = Users.objects.count()
            logger.info(
                f"Starting precompute_savings (full recompute) for ALL {total_users} users "
                f"(batch size: {batch_size})"
            )

        offset = 0
        while offset < total_users:
            if test_user_id:
                batch_user_ids = [test_user_id]
                batch_end = 1
            elif csv_user_ids is not None:
                batch_end = min(offset + batch_size, total_users)
                logger.info(
                    f"Processing batch: rows {offset + 1} to {batch_end} of {total_users}"
                )
                batch_user_ids = csv_user_ids[offset:batch_end]
            else:
                batch_end = min(offset + batch_size, total_users)
                logger.info(
                    f"Processing batch: users {offset + 1} to {batch_end} of {total_users}"
                )
                batch_user_ids = list(user_ids_queryset[offset:batch_end])

            if not batch_user_ids:
                break

            # Same pricing as the background refresh after a base-rate change
            # (sales_app/savings_refresh.py), which shares this function.
            financial_status_to_update, batch_errors, batch_skipped = (
                compute_latest_savings(batch_user_ids, use_cache=use_cache)
            )
            skipped_no_fs += batch_skipped
            errors.extend(batch_errors)
            # Rows that raised are written back as NULL but, as before, not
            # counted as processed.
            priced = len(financial_status_to_update) - len(batch_errors)
            processed_count += priced
            updated_count += priced

            if financial_status_to_update:
                FinancialStatus.objects.bulk_update(
                    financial_status_to_update,
                    ["cached_monthly_savings"],
                    batch_size=500,
                )
                logger.info(
                    f"Batch complete: {len(financial_status_to_update)} updated, "
                    f"{len(errors)} total errors so far, "
                    f"{processed_count}/{total_users} processed"
                )

            if test_user_id:
                break
            else:
                offset = batch_end

        # Summary
        logger.info("=" * 60)
        logger.info("Precompute savings completed!")
        logger.info(f"Total users: {total_users}")
        logger.info(f"Processed users: {processed_count}")
        logger.info(f"Updated records: {updated_count}")
        logger.info(f"Skipped (no financial_status): {skipped_no_fs}")
        logger.info(f"Errors: {len(errors)}")

        # Test mode: verify the saved value
        if test_user_id:
            try:
                fs = (
                    FinancialStatus.objects.filter(user_id=test_user_id)
                    .order_by("-created_at")
                    .first()
                )
                if fs:
                    saved_value = fs.cached_monthly_savings
                    logger.info("=" * 60)
                    logger.info(f"VERIFICATION for user_id {test_user_id}:")
                    logger.info(f"  cached_monthly_savings = {saved_value}")
                    logger.info(f"  Type: {type(saved_value)}")
                    if saved_value is not None:
                        logger.info(f"  Value as float: {float(saved_value)}")
                else:
                    logger.warning(
                        f"No FinancialStatus found for user_id {test_user_id}"
                    )
            except Exception as e:
                logger.error(f"Error verifying saved value: {e}")

        if errors:
            logger.warning("Users with errors (first 20):")
            for user_id, error_message in errors[:20]:
                logger.warning(f"  User ID {user_id}: {error_message}")
            if len(errors) > 20:
                logger.warning(f"  ... and {len(errors) - 20} more errors")

        if test_user_id:
            mode_note = " (--user-id)"
        elif input_csv:
            mode_note = " (--input-csv)"
            if only_null:
                mode_note = " (--input-csv + --only-null)"
        elif only_null:
            mode_note = " (--only-null: only NULL cache on latest financial_status)"
        else:
            mode_note = " (full recompute for all users)"
        self.stdout.write(
            self.style.SUCCESS(
                f"\nSuccessfully processed {processed_count} users, "
                f"updated {updated_count} records. "
                f"Errors: {len(errors)}{mode_note}"
            )
        )
