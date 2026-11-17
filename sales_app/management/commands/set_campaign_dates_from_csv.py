"""
Set campaign_date on FinancialStatus for users listed in a CSV (user_id column).

Updates the latest FinancialStatus row per user (same ordering as elsewhere:
-created_at, financial_status_id).
"""

import csv
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db.models import OuterRef, Subquery

from sales_app.models import FinancialStatus


class Command(BaseCommand):
    help = (
        "Read user_id values from a CSV and set campaign_date on each user's "
        "latest FinancialStatus row. Default CSV path: input.csv."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--input-csv",
            type=str,
            default="input.csv",
            help="Path to CSV with a user_id column (default: input.csv)",
        )
        parser.add_argument(
            "--campaign-date",
            type=str,
            required=True,
            help="Campaign date string to store (parsed with --date-format)",
        )
        parser.add_argument(
            "--date-format",
            type=str,
            default="%Y-%m-%d",
            help="strptime format for --campaign-date (default: %%Y-%%m-%%d)",
        )
        parser.add_argument(
            "--user-id-column",
            type=str,
            default="user_id",
            help="CSV column name for user id (default: user_id)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Parse CSV and report counts without updating the database",
        )

    def handle(self, *args, **options):
        csv_path = options["input_csv"]
        date_str = options["campaign_date"]
        date_format = options["date_format"]
        col = options["user_id_column"]
        dry_run = options["dry_run"]

        try:
            parsed_date = datetime.strptime(date_str.strip(), date_format).date()
        except ValueError as e:
            raise CommandError(
                f"Could not parse --campaign-date {date_str!r} with "
                f"--date-format {date_format!r}: {e}"
            ) from e

        try:
            with open(csv_path, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames is None:
                    raise CommandError(f"CSV is empty or has no header: {csv_path}")
                if col not in reader.fieldnames:
                    raise CommandError(
                        f"Column {col!r} not found. Columns: {reader.fieldnames}"
                    )
                user_ids = []
                bad_rows = []
                for i, row in enumerate(reader, start=2):
                    raw = row.get(col)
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

        # Preserve order, drop duplicates
        user_ids = list(dict.fromkeys(user_ids))
        if not user_ids:
            self.stdout.write(self.style.WARNING("No user_id values found in CSV."))
            return

        distinct_with_fs = (
            FinancialStatus.objects.filter(user_id__in=user_ids)
            .values_list("user_id", flat=True)
            .distinct()
        )
        users_with_fs = set(distinct_with_fs)
        missing_fs = [uid for uid in user_ids if uid not in users_with_fs]

        latest_row_subq = Subquery(
            FinancialStatus.objects.filter(user_id=OuterRef("user_id"))
            .order_by("-created_at", "financial_status_id")
            .values("financial_status_id")[:1]
        )
        target_qs = FinancialStatus.objects.filter(user_id__in=user_ids).filter(
            financial_status_id=latest_row_subq
        )

        if dry_run:
            n = target_qs.count()
            self.stdout.write(
                f"Dry run: would set campaign_date={parsed_date} on {n} "
                f"FinancialStatus row(s) ({len(user_ids)} user_id(s) in CSV, "
                f"{len(missing_fs)} with no FinancialStatus)."
            )
            if missing_fs:
                self.stdout.write(
                    self.style.WARNING(
                        f"user_ids with no FinancialStatus: {missing_fs[:50]}"
                        + (f" ... (+{len(missing_fs) - 50} more)" if len(missing_fs) > 50 else "")
                    )
                )
            return

        updated = target_qs.update(campaign_date=parsed_date)
        self.stdout.write(
            self.style.SUCCESS(
                f"Updated campaign_date to {parsed_date} on {updated} row(s) "
                f"({len(user_ids)} user_id(s) in CSV)."
            )
        )
        if missing_fs:
            self.stdout.write(
                self.style.WARNING(
                    f"Skipped {len(missing_fs)} user_id(s) with no FinancialStatus: "
                    f"{missing_fs[:50]}"
                    + (f" ... (+{len(missing_fs) - 50} more)" if len(missing_fs) > 50 else "")
                )
            )
