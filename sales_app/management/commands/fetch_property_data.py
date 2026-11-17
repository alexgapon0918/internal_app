"""EXSTNGIMPL-315: fill display gaps from public deed records, on a budget.

Reads the gap CSV that ``audit_profile_completeness --write-gap-csv`` writes
(or recomputes the same candidates directly, slower) and spends RealEstateAPI
PropertyDetail calls to fill in the deed-fillable fields for clients who have
a usable address. Results land only in ``property_records`` -- nothing here
writes to ``users`` or ``financial_status``, and nothing reaches a
calculation; the deed lender/rate are display-only public-record facts that
legitimately differ from the bureau's.

The vendor allowance is shared with live rep page-view traffic (see
``completeness/budget.py``), so this command previews by default and only
spends a call with ``--apply``. Even with ``--apply`` it re-checks the
remaining budget every ``--recheck-every`` calls and stops cleanly rather than
overspending, because ``remaining_for_backfill`` at the start of a long run is
only a snapshot -- live traffic during the run, or a second concurrent run,
is invisible to that starting figure.

Typical usage:

    python manage.py audit_profile_completeness --write-gap-csv gaps.csv
    python manage.py fetch_property_data --input-csv gaps.csv --apply
"""

import csv
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sales_app.completeness.audit import (
    deed_fillable_gaps,
    evaluate_user,
    has_usable_address,
)
from sales_app.completeness.budget import (
    LIVE_TRAFFIC_RESERVE,
    MONTHLY_ALLOWANCE,
    calls_this_month,
    remaining_for_backfill,
)
from sales_app.completeness.fetch import plan_fetch
from sales_app.completeness.selection import latest_financial_status
from sales_app.completeness.store import fetch_and_store
from sales_app.models import PropertyRecord, Users

logger = logging.getLogger(__name__)


def candidates_from_csv(path):
    """User ids with a usable address, from an audit_profile_completeness gap CSV."""
    rows = []
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if row.get("usable_address") == "yes":
                rows.append(int(row["user_id"]))
    if not rows:
        raise CommandError(f"{path} has no rows with usable_address == 'yes'")
    return rows


def candidates_from_queryset():
    """Recompute the same candidates directly, without a gap CSV.

    Slower than --input-csv: it streams and evaluates every client instead of
    reading a previously computed list.
    """
    candidates = []
    users = (
        Users.objects.prefetch_related("financialstatus_set")
        .order_by("user_id")
        .iterator(chunk_size=2000)
    )
    for user in users:
        financial_status = latest_financial_status(user)
        statuses = evaluate_user(user, financial_status)
        if deed_fillable_gaps(statuses) and has_usable_address(user):
            candidates.append(user.user_id)
    return candidates


class Command(BaseCommand):
    help = (
        "Fetch RealEstateAPI PropertyDetail records to fill deed-fillable display "
        "gaps, within the shared monthly allowance. Previews unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually spend calls. Without this the command only reports.",
        )
        parser.add_argument(
            "--input-csv",
            type=str,
            default=None,
            help=(
                "Gap CSV from audit_profile_completeness --write-gap-csv. Without "
                "this, candidates are recomputed directly (slower)."
            ),
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=None,
            help="Only consider the first N candidates.",
        )
        parser.add_argument(
            "--max-calls",
            type=int,
            default=None,
            help="Cap this run at N calls, even if more budget remains.",
        )
        parser.add_argument(
            "--refresh",
            action="store_true",
            help="Ignore the cooldown and refetch every candidate.",
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=0.2,
            help="Seconds to sleep between calls (default: 0.2).",
        )
        parser.add_argument(
            "--recheck-every",
            type=int,
            default=250,
            help="Re-poll the remaining budget every N calls (default: 250).",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        input_csv = options["input_csv"]
        sample = options["sample"]
        max_calls = options["max_calls"]
        refresh = options["refresh"]
        sleep_seconds = options["sleep"]
        recheck_every = options["recheck_every"]

        if recheck_every < 1:
            raise CommandError("--recheck-every must be at least 1")

        now = timezone.now()
        remaining = remaining_for_backfill(now)
        self.stdout.write("allowance this month:")
        self.stdout.write(f"  monthly allowance: {MONTHLY_ALLOWANCE}")
        self.stdout.write(f"  used so far: {calls_this_month(now)}")
        self.stdout.write(f"  live traffic reserve: {LIVE_TRAFFIC_RESERVE}")
        self.stdout.write(f"  available to this run: {remaining}")

        if input_csv:
            candidates = candidates_from_csv(input_csv)
        else:
            self.stdout.write(
                self.style.WARNING(
                    "no --input-csv given -- recomputing candidates directly "
                    "(slower than reading a gap CSV)"
                )
            )
            candidates = candidates_from_queryset()

        if sample is not None:
            candidates = candidates[:sample]

        plan = plan_fetch(
            candidates,
            remaining=remaining,
            max_calls=max_calls,
            now=now,
            refresh=refresh,
        )

        self.stdout.write("candidates:")
        self.stdout.write(f"  total: {len(candidates)}")
        self.stdout.write(f"  skipped, on cooldown: {plan.skipped_for_cooldown}")
        self.stdout.write(f"  skipped, over budget: {plan.skipped_for_budget}")
        self.stdout.write(f"  will call: {len(plan.to_call)}")

        if not apply_changes:
            self.stdout.write(
                self.style.WARNING("preview only -- pass --apply to spend calls")
            )
            return

        outcome_counts = {}
        lender_count = 0
        rate_count = 0
        confirmed_count = 0
        called = 0

        for user_id in plan.to_call:
            if called and called % recheck_every == 0:
                if remaining_for_backfill(timezone.now()) <= 0:
                    self.stdout.write(
                        self.style.WARNING(
                            f"budget exhausted mid-run -- completed {called}, "
                            f"{len(plan.to_call) - called} remain unfetched"
                        )
                    )
                    break

            try:
                user = Users.objects.get(user_id=user_id)
            except Users.DoesNotExist:
                logger.warning(
                    "fetch_property_data: user %s no longer exists, skipping", user_id
                )
                continue

            record = fetch_and_store(user, caller="backfill")
            outcome = record.outcome
            confirmed = record.name_confirmed

            outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
            if record.lender_name:
                lender_count += 1
            if record.interest_rate is not None:
                rate_count += 1
            if confirmed:
                confirmed_count += 1

            called += 1
            if called % 100 == 0:
                self.stdout.write(f"  ... {called}/{len(plan.to_call)}")

            time.sleep(sleep_seconds)

        self.stdout.write(self.style.SUCCESS(f"called: {called}"))
        for outcome_key, count in sorted(outcome_counts.items()):
            pct = (count / called * 100) if called else 0
            self.stdout.write(f"  {outcome_key}: {count} ({pct:.1f}%)")
        self.stdout.write(f"  returned a lender name: {lender_count}")
        self.stdout.write(f"  returned an interest rate: {rate_count}")
        self.stdout.write(f"  name confirmed (displayable): {confirmed_count}")

        logger.info(
            "fetch_property_data: called %s, outcomes=%s, lender=%s, rate=%s, "
            "confirmed=%s",
            called,
            outcome_counts,
            lender_count,
            rate_count,
            confirmed_count,
        )
