"""Populate client_list_figures for clients whose rows predate the signal.

The post_save receiver keeps the Clients list's non-mortgage balance current
from now on (sales_app/signals.py); this fills everyone else. Until a client
has a row the list shows the live engine figure for the page and sorts the
client last. Same shape as backfill_estimated_income: dry-run unless
--commit, --skip-computed is the resumable key, and it reads each client's
newest financial_status row -- the one their page renders.
"""

from django.core.management.base import BaseCommand

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import ClientListFigures, FinancialMetrics, Users


class Command(BaseCommand):
    help = (
        "Compute and store the Clients list's engine figures (non-mortgage "
        "balance). Dry-run unless --commit is passed."
    )

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true", help="Actually write.")
        parser.add_argument(
            "--user-id", type=int, action="append", dest="user_ids", help="Repeatable."
        )
        parser.add_argument(
            "--skip-computed",
            action="store_true",
            help="Skip clients that already have a row (resumable).",
        )
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--limit", type=int, default=None)

    def handle(self, *args, **options):
        from sales_app.views import client_calculated_data, figure_decimal

        users = Users.objects.all()
        if options["user_ids"]:
            users = users.filter(user_id__in=options["user_ids"])
        if options["skip_computed"]:
            users = users.exclude(
                user_id__in=ClientListFigures.objects.values_list("user_id", flat=True)
            )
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
                FinancialMetrics.objects.filter(user_id=user.user_id).order_by(
                    "metrics_id"
                )
            )
            fm_dict = {user.user_id: metrics} if metrics else {}
            balance = figure_decimal(
                client_calculated_data(user, fs, fm_dict), "nonMortgageBalance"
            )
            undefined += balance is None
            if options["commit"]:
                ClientListFigures.objects.update_or_create(
                    user_id=user.user_id,
                    defaults={
                        "non_mortgage_balance": balance,
                        "source_financial_status_id": fs.financial_status_id,
                    },
                )
            written += 1

        verb = "wrote" if options["commit"] else "would write"
        self.stdout.write(
            f"{verb} {written} rows; {undefined} with no figure (NULL); "
            f"skipped {skipped} clients with no financial_status row"
        )
        if not options["commit"]:
            self.stdout.write(self.style.WARNING("DRY RUN -- pass --commit."))
