"""EXSTNGIMPL-315: census of every displayed profile field.

Answers "what is most commonly missing" with one row per field, worst first,
and separates MISSING (absent) from SUSPECT (present but not credible) --
because this ticket was caused by the second kind: a lender stored as 0, a rate
stored as -1, a purchase date stored as the string "0".

Read-only. Writes nothing to users or financial_status. --snapshot stores the
counts so progress across months is visible; --write-gap-csv produces the input
fetch_property_data consumes -- its "usable_address" column is "yes" only for
clients fetch_property_data should attempt; "no" rows are gaps this audit
determined a vendor lookup cannot close (no usable street/city/state/ZIP) and
fetch_property_data is expected to filter on usable_address == "yes".

A run against the full book takes roughly three hours. --start-after-user-id
lets an interrupted run resume past a completed user_id instead of restarting
from scratch, but a resumed run's printed counts and any snapshot would cover
only the resumed portion, not the full book -- so --snapshot is refused
together with --start-after-user-id, the same way it is refused together with
--limit.

    python manage.py audit_profile_completeness --snapshot \\
        --write-summary-csv completeness.csv --write-gap-csv gaps.csv
"""

import csv
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils import timezone

from sales_app.completeness.audit import (
    aggregate,
    evaluate_user,
    gap_row_for,
    render_report_rows,
    scan_counts,
)
from sales_app.completeness.budget import remaining_for_backfill
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import CompletenessSnapshot, Users

logger = logging.getLogger(__name__)

CHUNK_SIZE = 2000
PROGRESS_EVERY = 5_000

# Report table column widths, and the summary CSV fieldnames that mirror them.
LABEL_WIDTH = 28
OK_WIDTH = 10
MISSING_WIDTH = 11
SUSPECT_WIDTH = 10
DEED_WIDTH = 8
SEPARATOR_WIDTH = LABEL_WIDTH + OK_WIDTH + MISSING_WIDTH + SUSPECT_WIDTH + DEED_WIDTH

SUMMARY_CSV_FIELDNAMES = ["key", "label", "group", "ok", "missing", "suspect", "deed"]
GAP_CSV_FIELDNAMES = ["user_id", "gaps", "usable_address"]


def _label_cell(label, width=LABEL_WIDTH):
    """Left-justified label cell. A label too long to fit is truncated with a
    trailing "..." marker rather than silently cut -- nothing in the registry
    today is long enough to truncate, but the registry's whole promise is that
    adding a field is all that is needed, and a silent cut would render
    differently in the table than in the CSV for the same run."""
    limit = width - 1
    if len(label) > limit:
        label = label[: limit - 1] + "…"
    return f"{label:<{width}}"


def _check_writable(path):
    """Confirm ``path`` can be opened for writing, before the loop starts.

    A three-hour run must not discover a bad output path only after it
    finishes -- by then the operator has watched the full report table print
    and has every reason to believe the run succeeded, while --snapshot (the
    one durable artifact) would still be unwritten.
    """
    try:
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError as exc:
        raise CommandError(f"cannot write to {path}: {exc}") from exc


class Command(BaseCommand):
    help = (
        "Census of every displayed profile field. Reports what is most commonly "
        "missing, separating absent values from present-but-not-credible ones."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help=(
                "Only examine the OLDEST N clients by user_id (ascending). This "
                "is a biased slice of the book, not a representative sample -- "
                "use it for a quick look at the command itself, not to estimate "
                "book-wide numbers."
            ),
        )
        parser.add_argument(
            "--start-after-user-id",
            type=int,
            default=None,
            help=(
                "Only examine clients with user_id greater than N. Exists so an "
                "interrupted multi-hour run can be resumed from where it stopped "
                "instead of restarting from the beginning. Do not combine with "
                "--snapshot: a resumed run's counts cover only the resumed "
                "portion of the book."
            ),
        )
        parser.add_argument(
            "--write-summary-csv",
            type=str,
            default=None,
            help="Write the per-field counts to this path.",
        )
        parser.add_argument(
            "--write-gap-csv",
            type=str,
            default=None,
            help=(
                "Write per-user deed-fillable gaps here; this is "
                "fetch_property_data's input. Includes rows where "
                "usable_address is 'no' -- clients this audit determined "
                "cannot produce a usable vendor lookup; fetch_property_data is "
                "expected to filter for usable_address == 'yes'."
            ),
        )
        parser.add_argument(
            "--snapshot",
            action="store_true",
            help=(
                "Store this run's counts in completeness_snapshots. Refused "
                "together with --limit or --start-after-user-id, since either "
                "would write partial-book counts indistinguishable from a "
                "full-book run."
            ),
        )

    def handle(self, *args, **options):
        self._verbosity = options["verbosity"]
        limit = options["limit"]
        start_after_user_id = options["start_after_user_id"]
        snapshot = options["snapshot"]
        summary_csv_path = options["write_summary_csv"]
        gap_csv_path = options["write_gap_csv"]

        if limit is not None and limit < 1:
            raise CommandError("--limit must be at least 1")

        if snapshot and limit:
            raise CommandError(
                "--snapshot with --limit would write a completeness_snapshots "
                "row indistinguishable from a full-book run. --limit also takes "
                "the OLDEST N clients by user_id, not a representative sample -- "
                "a chart built from it would misread a biased slice as book-wide "
                "progress. Drop --snapshot for a quick look, or drop --limit for "
                "a snapshot-worthy run."
            )

        if snapshot and start_after_user_id is not None:
            raise CommandError(
                "--snapshot with --start-after-user-id would write partial-book "
                "counts (covering only the resumed portion) indistinguishable "
                "from a full-book run. Drop --snapshot when resuming a run, or "
                "start a fresh full run for the snapshot."
            )

        # Validate both CSV paths before the loop starts, not after it -- a
        # three-hour run must not discover a bad output path only once it is
        # already done and has already printed a report that looks like success.
        if summary_csv_path:
            _check_writable(summary_csv_path)
        if gap_csv_path:
            _check_writable(gap_csv_path)

        queryset = Users.objects.prefetch_related("financialstatus_set").order_by(
            "user_id"
        )
        if start_after_user_id is not None:
            queryset = queryset.filter(user_id__gt=start_after_user_id)
        if limit:
            queryset = queryset[:limit]

        evaluations = []
        gap_rows = []
        clients = 0
        with_any_gap = 0
        deed_fillable_clients = 0
        fetchable_clients = 0
        started_at = time.monotonic()

        for user in queryset.iterator(chunk_size=CHUNK_SIZE):
            clients += 1
            financial_status = latest_financial_status(user)
            statuses = evaluate_user(user, financial_status)
            evaluations.append(statuses)

            counts = scan_counts(user, statuses)
            if counts["has_gap"]:
                with_any_gap += 1
            if counts["deed_fillable"]:
                deed_fillable_clients += 1
                if counts["fetchable"]:
                    fetchable_clients += 1
                row = gap_row_for(user, statuses)
                if row is not None:
                    gap_rows.append(row)

            if clients % PROGRESS_EVERY == 0:
                elapsed = time.monotonic() - started_at
                self._write(f"  examined {clients:,}... ({elapsed:.0f}s elapsed)")

        totals = aggregate(evaluations)
        rows = render_report_rows(totals)

        self._write("")
        self._write(
            f"{'Field':<{LABEL_WIDTH}}{'OK':>{OK_WIDTH}}{'MISSING':>{MISSING_WIDTH}}"
            f"{'SUSPECT':>{SUSPECT_WIDTH}}{'Deed?':>{DEED_WIDTH}}"
        )
        self._write("-" * SEPARATOR_WIDTH)
        for row in rows:
            self._write(
                f"{_label_cell(row['label'])}{row['ok']:>{OK_WIDTH},}"
                f"{row['missing']:>{MISSING_WIDTH},}{row['suspect']:>{SUSPECT_WIDTH},}"
                f"{'yes' if row['deed'] else 'no':>{DEED_WIDTH}}"
            )

        self._write("")
        self._write(f"clients examined: {clients:,}")
        self._write(f"  with at least one gap: {with_any_gap:,}")
        self._write(f"  with a deed-fillable gap: {deed_fillable_clients:,}")
        self._write(f"  ...of those, with a usable address: {fetchable_clients:,}")

        self._write(
            self.style.WARNING(
                "upper bound on FIRST-PASS calls to attempt the deed-fillable "
                f"gaps (before the re-fetch cooldown, before the monthly "
                f"budget): {fetchable_clients:,}"
            )
        )

        # The allowance line is informational, and it is the only thing in this
        # read-only census that touches api_call_ledger. That table arrives with
        # migration 0023, which does NOT run in this repo's deploy pipeline and
        # has to be applied by hand -- so on any database where that has not
        # happened yet, the query raises ProgrammingError. A three-hour census
        # must not lose its report to a missing footnote, so this degrades.
        try:
            remaining = remaining_for_backfill()
        except DatabaseError:
            remaining = None
            self._write(
                self.style.WARNING(
                    "remaining monthly allowance: UNKNOWN -- api_call_ledger is "
                    "absent, so migration 0023 has not been applied to this "
                    "database. The census above is unaffected; the backfill "
                    "cannot run until it is."
                )
            )

        if remaining is not None:
            self._write(f"remaining monthly allowance for backfill: {remaining:,}")
            if fetchable_clients > remaining:
                self._write(
                    self.style.WARNING(
                        f"  exceeds the remaining allowance by "
                        f"{fetchable_clients - remaining:,} -- a full first pass "
                        "cannot fit in this month's budget"
                    )
                )

        # Snapshot first, CSVs second: --snapshot is the durable month-over-month
        # artifact this command exists to produce, and a CSV write failing after
        # a three-hour loop must not be able to suppress it. The CSV paths were
        # already confirmed writable before the loop started, but that check
        # cannot guarantee the disk or permissions stay that way for three hours.
        if snapshot:
            run_at = timezone.now()
            CompletenessSnapshot.objects.bulk_create(
                [
                    CompletenessSnapshot(
                        run_at=run_at,
                        field_key=row["key"],
                        ok=row["ok"],
                        missing=row["missing"],
                        suspect=row["suspect"],
                    )
                    for row in rows
                ]
            )
            self._write(
                self.style.SUCCESS(
                    f"stored a snapshot of {len(rows)} fields at {run_at}"
                )
            )

        if summary_csv_path:
            csv_rows = [{**row, "deed": "yes" if row["deed"] else "no"} for row in rows]
            self._write_csv(summary_csv_path, SUMMARY_CSV_FIELDNAMES, csv_rows)
            self._write(f"wrote {len(rows)} field rows to {summary_csv_path}")

        if gap_csv_path:
            self._write_csv(gap_csv_path, GAP_CSV_FIELDNAMES, gap_rows)
            self._write(f"wrote {len(gap_rows)} client rows to {gap_csv_path}")

        logger.info(
            "audit_profile_completeness: %s clients, %s with a gap, %s fetchable",
            clients,
            with_any_gap,
            fetchable_clients,
        )

    def _write(self, message=""):
        """Write to stdout unless --verbosity 0 asked for silence."""
        if self._verbosity > 0:
            self.stdout.write(message)

    def _write_csv(self, path, fieldnames, rows):
        """Write ``rows`` to ``path`` as CSV with a header. De-duplicates the
        summary and gap CSV blocks, which were otherwise near-identical."""
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
