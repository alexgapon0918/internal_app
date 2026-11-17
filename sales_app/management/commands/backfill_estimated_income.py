"""Populate client_estimated_income for clients whose rows predate the signal.

EXSTNGIMPL-321. The post_save receiver keeps the figure current from now on, but
~225,000 clients already have a financial_status row that nothing will touch
again, and an empty table means the Income filter returns nobody.

Dry-run by default, like the other commands here that touch the whole book: a
run that writes 225,000 rows should be a deliberate second invocation, not the
first thing an unfamiliar flag does.

Reads each client's CURRENT financial_status row -- the same row the drawer's
filters are pinned to and the same one the client's page renders.
"""

import logging

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import ClientEstimatedIncome, FinancialMetrics, Users

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Compute and store estimated annual income for clients. Dry-run unless "
        "--commit is passed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Actually write. Without this the command reports and changes nothing.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Explicit no-op, for scripts that would rather say so than rely on the default.",
        )
        parser.add_argument(
            "--user-id",
            type=int,
            action="append",
            dest="user_ids",
            help="Limit to one client. Repeatable.",
        )
        parser.add_argument(
            "--only-missing",
            action="store_true",
            help="Skip clients that already have a stored figure.",
        )
        parser.add_argument(
            "--skip-computed",
            action="store_true",
            help=(
                "Skip clients that already have a ROW, figure or not -- the "
                "resumable key. See the note on --only-missing's cost below."
            ),
        )
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--limit", type=int, default=None)

    def handle(self, *args, **options):
        commit = options["commit"] and not options["dry_run"]
        user_ids = options.get("user_ids")
        verbosity = options.get("verbosity", 1)

        users = Users.objects.all()
        if user_ids:
            users = users.filter(user_id__in=user_ids)
        if options["skip_computed"]:
            # THE RESUMABLE KEY. --only-missing below keys on
            # `annual_income IS NULL`, which sounds like "the gaps" but is not:
            # ~53,000 clients have a row whose figure is legitimately NULL,
            # meaning "computed, nothing derivable", and that flag recomputes
            # every one of them on every restart -- ~7.6 hours of work that
            # changes no value and that the next restart redoes again. The
            # full-book run died four times (ended session, console Ctrl+C,
            # laptop sleep, deliberate stop) and three of those restarts
            # therefore bought nothing at all.
            #
            # Keying on "has a row" costs nothing in coverage: the figure is a
            # pure function of the client's current financial_status +
            # financial_metrics, and the post_save receiver rewrites the row
            # whenever either changes. Measured on prod 2026-10-09: 150,167
            # clients to process instead of 203,173.
            #
            # Left as a subquery on purpose -- this set is ~75,000 rows and
            # growing, and materialising it into an IN list the way
            # --only-missing does would ship 75,000 bind parameters.
            users = users.exclude(
                user_id__in=ClientEstimatedIncome.objects.values_list(
                    "user_id", flat=True
                )
            )
        elif options["only_missing"]:
            # Still the right flag after a formula change, when the stored
            # NULLs genuinely must be revisited.
            already = ClientEstimatedIncome.objects.exclude(
                annual_income__isnull=True
            ).values_list("user_id", flat=True)
            users = users.exclude(user_id__in=list(already))
        if options["limit"]:
            users = users[: options["limit"]]

        written = skipped = undefined = 0

        for user in users.prefetch_related("financialstatus_set").iterator(
            chunk_size=options["batch_size"]
        ):
            fs = latest_financial_status(user)
            if fs is None:
                skipped += 1
                continue

            metrics = list(
                FinancialMetrics.objects.filter(user_id=user.user_id).order_by("metrics_id")
            )
            fm_dict = {user.user_id: metrics} if metrics else {}

            from sales_app.views import compute_estimated_annual_income_decimal

            income = compute_estimated_annual_income_decimal(
                user, fs, fm_dict, use_cache=False
            )
            if income is None:
                undefined += 1

            if commit:
                with transaction.atomic():
                    ClientEstimatedIncome.objects.update_or_create(
                        user_id=user.user_id,
                        defaults={
                            "annual_income": income,
                            "source_financial_status_id": fs.financial_status_id,
                        },
                    )
            written += 1

            if verbosity >= 2:
                self.stdout.write(f"user {user.user_id}: {income}")

        verb = "wrote" if commit else "would write"
        self.stdout.write(
            f"{verb} {written} rows; {undefined} have no derivable income "
            f"(stored as NULL); skipped {skipped} clients with no financial_status row"
        )
        if not commit:
            self.stdout.write(
                self.style.WARNING("DRY RUN -- nothing was written. Pass --commit.")
            )
