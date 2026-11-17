"""Date the financial_status rows a soft pull already rewrote.

EXSTNGIMPL-330. `data_as_of` is stamped going forward by
update_financial_status_from_soft_pull, but production clients had their
balances rewritten by soft-pull activity BEFORE the column existed. Their row
still carries only `created_at`, which dates the bulk import -- for 749 of them
that date is provably stale, on average by 149 days and at worst by 706.

Sizing, measured read-only on prod 2026-09-10:

    853  clients hold soft_pull_entries
    761  of those have a financial_status row  -> this many rows get dated
     92  have entries but NO financial_status row -> counted and skipped
    749  of the 761 currently carry a demonstrably stale created_at

The other 12 are dated too. Their row is not provably stale, but we still know
when their entries arrived, and that is the honest answer to "when did these
balances come from a bureau".

Their real as-of date is when their soft-pull rows arrived: that is when the
balances currently stored came from a bureau. So this sets
`data_as_of = max(soft_pull_entries.created_at)` for exactly the clients who
hold entries.

Every other row is left NULL on purpose. We do not know a refresh date for a
row that was never refreshed, and defaulting it to `created_at` would assert a
bureau date for an import -- reintroducing the exact confusion the column was
added to remove. NULL is the honest answer and the display path reads it as
"from import".

A row that already carries a `data_as_of` is never overwritten: a live stamp
came from an actual refresh and is better evidence than anything derived here.
That also makes the command idempotent.

WARNING: .env points at production RDS. Use --dry-run first.
"""

from django.core.management.base import BaseCommand
from django.db.models import Max
from django.utils import timezone

from sales_app.models import FinancialStatus, SoftPullEntry


class Command(BaseCommand):
    help = "Set financial_status.data_as_of from each client's newest soft-pull entry."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Report what would be written without writing anything.",
        )
        parser.add_argument(
            "--limit", type=int, default=None,
            help="Stamp at most N rows. Use for a small, inspectable first run.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        limit = options["limit"]

        # One grouped query rather than a per-row subquery: soft_pull_entries is
        # small (hundreds of clients) while financial_status is ~225k rows, so
        # driving from the entries side keeps this to two scans.
        newest_by_user = {
            row["user_id"]: row["newest"]
            for row in SoftPullEntry.objects.values("user_id").annotate(
                newest=Max("created_at")
            )
        }
        if not newest_by_user:
            self.stdout.write("No soft_pull_entries; nothing to date.")
            return

        # Mirrors _soft_pull_entries_for / _resolve_user_fin_id: entries hang
        # off the LOWEST financial_status_id, so that is the row whose balances
        # they rewrote. Dating any other row would date one they never touched.
        lowest_by_user = {}
        for user_id, fin_id in (
            FinancialStatus.objects
            .filter(user_id__in=newest_by_user)
            .order_by("user_id", "financial_status_id")
            .values_list("user_id", "financial_status_id")
            .iterator(chunk_size=2000)
        ):
            lowest_by_user.setdefault(user_id, fin_id)

        already_set = set(
            FinancialStatus.objects
            .filter(financial_status_id__in=lowest_by_user.values())
            .exclude(data_as_of__isnull=True)
            .values_list("financial_status_id", flat=True)
        )

        planned = []
        no_row = 0
        for user_id, newest in newest_by_user.items():
            fin_id = lowest_by_user.get(user_id)
            if fin_id is None:
                # Entries with no financial_status row to hang off. They cannot
                # be reached by the household view either; counted, not fixed.
                no_row += 1
                continue
            if fin_id in already_set:
                continue
            # localtime() first: created_at is a timestamptz and the connection
            # runs in UTC, so a bare .date() is the UTC date -- a day ahead for
            # any pull made between 19:00/20:00 ET (EST/EDT) and midnight.
            planned.append((fin_id, timezone.localtime(newest).date()))

        if limit is not None:
            planned = planned[:limit]

        self.stdout.write(
            f"{len(planned)} rows to date "
            f"({len(already_set)} already stamped, "
            f"{no_row} clients with entries but no financial_status row)"
        )

        if dry_run:
            self.stdout.write("--dry-run: nothing written")
            for fin_id, as_of in planned[:20]:
                self.stdout.write(f"  financial_status {fin_id} -> {as_of}")
            return

        written = 0
        for fin_id, as_of in planned:
            # .update() rather than save(): this must not fire the post_save
            # receiver that recomputes cached savings for every one of these
            # rows, and dating a row is not a change to its money.
            written += FinancialStatus.objects.filter(
                financial_status_id=fin_id
            ).update(data_as_of=as_of)

        self.stdout.write(self.style.SUCCESS(f"Dated {written} rows"))
