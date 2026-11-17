"""
cognito_username coverage per client level (EXSTNGIMPL-316 investigation).

EXSTNGIMPL-316 removed the level allowlist that hid the Dashboard block from FHA
(level 3) and level-NULL clients. Un-hiding raises a second question the ticket
asks to answer before shipping: for the newly-exposed cohorts, is there actually
a Cognito account to show? Where cognito_username is NULL/empty the portal has
no real login, and printing the bare firstnamelastname guess is what produced
~11K broken logins in EXSTNGIMPL-201.

This command answers ticket investigation items 1 and 4 (confirm the per-level
counts and the fill rate) against whatever database it is pointed at. The figures
in the ticket are production figures — run this with prod credentials to confirm
them. Read-only: SELECTs only, no writes.

Usage:
  python manage.py audit_cognito_coverage
  python manage.py audit_cognito_coverage --sample 5
  python manage.py audit_cognito_coverage --csv coverage.csv

"Level" is read from each user's NEWEST financial_status row, ordered the same
way the portal orders it (created_at DESC, financial_status_id DESC — see
views._latest_client_level), so the buckets match what a rep actually sees.
"""
import csv
import logging

from django.core.management.base import BaseCommand
from django.db import connections

from sales_app.client_types import LEVEL_TO_DISPLAY

logger = logging.getLogger(__name__)

# One row per user, level taken from that user's newest financial_status row.
# DISTINCT ON mirrors views._latest_client_level's ordering.
PER_LEVEL_SQL = """
WITH latest AS (
    SELECT DISTINCT ON (fs.user_id)
           fs.user_id,
           fs.level
      FROM financial_status fs
     WHERE fs.user_id IS NOT NULL
     ORDER BY fs.user_id, fs.created_at DESC, fs.financial_status_id DESC
)
SELECT latest.level,
       COUNT(*) AS users,
       COUNT(*) FILTER (
           WHERE u.cognito_username IS NOT NULL AND u.cognito_username <> ''
       ) AS populated,
       COUNT(*) FILTER (WHERE u.cognito_username IS NULL) AS null_column,
       COUNT(*) FILTER (WHERE u.cognito_username = '') AS empty_column
  FROM latest
  JOIN users u ON u.user_id = latest.user_id
 GROUP BY latest.level
 ORDER BY latest.level NULLS LAST
"""

# Users with no financial_status row at all. The portal gives them
# client_level = None too, so they land in the same bucket as level IS NULL
# on the user detail page even though they are a different data problem.
NO_STATUS_SQL = """
SELECT COUNT(*) AS users,
       COUNT(*) FILTER (
           WHERE u.cognito_username IS NOT NULL AND u.cognito_username <> ''
       ) AS populated,
       COUNT(*) FILTER (WHERE u.cognito_username IS NULL) AS null_column,
       COUNT(*) FILTER (WHERE u.cognito_username = '') AS empty_column
  FROM users u
 WHERE NOT EXISTS (
           SELECT 1 FROM financial_status fs WHERE fs.user_id = u.user_id
       )
"""

# Example user_ids in a cohort with no usable cognito_username, for spot-checking
# a handful of user detail pages by hand.
SAMPLE_SQL = """
WITH latest AS (
    SELECT DISTINCT ON (fs.user_id)
           fs.user_id,
           fs.level
      FROM financial_status fs
     WHERE fs.user_id IS NOT NULL
     ORDER BY fs.user_id, fs.created_at DESC, fs.financial_status_id DESC
)
SELECT latest.user_id
  FROM latest
  JOIN users u ON u.user_id = latest.user_id
 WHERE (u.cognito_username IS NULL OR u.cognito_username = '')
   AND latest.level IS NOT DISTINCT FROM %s
 ORDER BY latest.user_id
 LIMIT %s
"""

CSV_FIELDNAMES = [
    "level",
    "level_name",
    "users",
    "populated",
    "null_column",
    "empty_column",
    "no_account",
    "fill_rate_pct",
]


def level_name(level):
    if level is None:
        return "NULL"
    return LEVEL_TO_DISPLAY.get(level, f"level {level}")


class Command(BaseCommand):
    help = (
        "Report cognito_username coverage per client level (EXSTNGIMPL-316). "
        "Read-only. Run against prod to confirm the figures in the ticket."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv",
            type=str,
            default=None,
            help="Also write the per-level table to this CSV path.",
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=0,
            help=(
                "Print up to N example user_ids per level that have no usable "
                "cognito_username (default 0 = none)."
            ),
        )

    def handle(self, *args, **options):
        connection = connections["default"]

        # Which database this ran against decides whether the numbers mean
        # anything: the ticket's figures are production figures.
        params = connection.get_connection_params()
        self.stdout.write(
            "Database: {name} on {host}:{port}".format(
                name=params.get("dbname") or params.get("database") or "?",
                host=params.get("host") or "?",
                port=params.get("port") or "?",
            )
        )
        self.stdout.write("")

        rows = []
        with connection.cursor() as cursor:
            cursor.execute(PER_LEVEL_SQL)
            for level, users, populated, null_column, empty_column in cursor.fetchall():
                rows.append(
                    self._row(level, users, populated, null_column, empty_column)
                )

            cursor.execute(NO_STATUS_SQL)
            users, populated, null_column, empty_column = cursor.fetchone()
            if users:
                rows.append(
                    self._row(
                        "no financial_status row",
                        users,
                        populated,
                        null_column,
                        empty_column,
                    )
                )

        self._write_table(rows)

        if options["csv"]:
            self._write_csv(options["csv"], rows)

        if options["sample"] > 0:
            self._write_samples(connection, rows, options["sample"])

    def _row(self, level, users, populated, null_column, empty_column):
        no_account = null_column + empty_column
        return {
            "level": level,
            "level_name": level_name(level) if not isinstance(level, str) else level,
            "users": users,
            "populated": populated,
            "null_column": null_column,
            "empty_column": empty_column,
            "no_account": no_account,
            "fill_rate_pct": round(100.0 * populated / users, 2) if users else 0.0,
        }

    def _write_table(self, rows):
        header = (
            f"{'LEVEL':<24}{'USERS':>10}{'POPULATED':>12}"
            f"{'NULL':>10}{'EMPTY':>8}{'NO ACCOUNT':>13}{'FILL %':>9}"
        )
        self.stdout.write(header)
        self.stdout.write("-" * len(header))
        for row in rows:
            self.stdout.write(
                f"{row['level_name']:<24}{row['users']:>10,}{row['populated']:>12,}"
                f"{row['null_column']:>10,}{row['empty_column']:>8,}"
                f"{row['no_account']:>13,}{row['fill_rate_pct']:>9.2f}"
            )
        self.stdout.write("-" * len(header))

        users = sum(r["users"] for r in rows)
        populated = sum(r["populated"] for r in rows)
        no_account = sum(r["no_account"] for r in rows)
        fill = round(100.0 * populated / users, 2) if users else 0.0
        self.stdout.write(
            f"{'TOTAL':<24}{users:>10,}{populated:>12,}"
            f"{'':>10}{'':>8}{no_account:>13,}{fill:>9.2f}"
        )
        self.stdout.write("")

        # NO ACCOUNT is the number of user detail pages that now render the
        # "no dashboard account" marker instead of a login.
        if no_account:
            self.stdout.write(
                self.style.WARNING(
                    f"{no_account:,} users have no usable cognito_username. Their "
                    "user detail page shows the NO DASHBOARD ACCOUNT marker; the "
                    "book/letter templates still print the bare-name fallback "
                    "(EXSTNGIMPL-318)."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "Every user has a cognito_username — no portal page falls back."
                )
            )

    def _write_csv(self, path, rows):
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDNAMES)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        self.stdout.write(self.style.SUCCESS(f"Wrote {path}"))

    def _write_samples(self, connection, rows, limit):
        self.stdout.write("")
        self.stdout.write(f"Sample user_ids with no usable cognito_username (max {limit}/level):")
        with connection.cursor() as cursor:
            for row in rows:
                # The no-financial_status bucket has no level to filter on.
                if isinstance(row["level"], str) or not row["no_account"]:
                    continue
                cursor.execute(SAMPLE_SQL, [row["level"], limit])
                sampled = [str(r[0]) for r in cursor.fetchall()]
                self.stdout.write(f"  {row['level_name']:<16} {', '.join(sampled)}")
