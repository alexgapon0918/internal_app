"""Score every household with the shared pain-point engine (EXSTNGIMPL-385).

One PainPointProfile per household: a linked Household, or a client in no
household on their own. Dry-run unless --commit, same shape as
backfill_client_list_figures. Reads each client's newest financial_status row,
the one their page renders.

The dry run prints aggregate counts only (how many would be written, and the
top-ranked pain point across them), never a client.
"""

from collections import Counter

from django.core.management.base import BaseCommand
from django.utils import timezone

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import FinancialMetrics, HouseholdMember, PainPointProfile, Users
from sales_app.pain_points import profile_fields, score_client


def active_households():
    """{user_id: household_id} for active members, and the member each household is scored on."""
    member_of, primary = {}, {}
    for user_id, household_id in HouseholdMember.objects.filter(
        unlinked_at__isnull=True
    ).values_list("user_id", "household_id"):
        member_of[user_id] = household_id
        primary[household_id] = min(user_id, primary.get(household_id, user_id))
    return member_of, primary


class Command(BaseCommand):
    help = (
        "Score each household with the pain-point engine and store one "
        "PainPointProfile per household. Dry-run unless --commit is passed."
    )

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true", help="Actually write.")
        parser.add_argument(
            "--user-id", type=int, action="append", dest="user_ids", help="Repeatable."
        )
        parser.add_argument("--batch-size", type=int, default=500)
        parser.add_argument("--limit", type=int, default=None)

    def handle(self, *args, **options):
        member_of, primary = active_households()
        users = Users.objects.order_by("user_id")
        if options["user_ids"]:
            users = users.filter(user_id__in=options["user_ids"])
        if options["limit"]:
            users = users[: options["limit"]]

        written = no_file = 0
        secondary = set()
        leads = Counter()
        now = timezone.now()
        for user in users.prefetch_related("financialstatus_set").iterator(
            chunk_size=options["batch_size"]
        ):
            household_id = member_of.get(user.user_id)
            # shortcut: a linked household is scored on its primary member's file (the
            # engine's own convention); move to the merged household totals once
            # utils/household carries them for every input the engine reads.
            if household_id is not None and primary[household_id] != user.user_id:
                secondary.add(user.user_id)
                continue
            fs = latest_financial_status(user)
            if fs is None:
                no_file += 1
                continue
            metrics = FinancialMetrics.objects.filter(user_id=user.user_id).first()
            fields = profile_fields(score_client(user, fs, metrics))
            leads[fields["impact"][0] if fields["impact"] else "(none)"] += 1
            if options["commit"]:
                owner = (
                    {"household_id": household_id}
                    if household_id is not None
                    else {"user_id": user.user_id}
                )
                PainPointProfile.objects.update_or_create(
                    **owner, defaults={**fields, "computed_at": now}
                )
            written += 1

        stale = PainPointProfile.objects.filter(user_id__in=list(member_of))
        n_stale = stale.count()
        if options["commit"]:
            # A client linked since their last run: the household's row replaces theirs.
            stale.delete()

        verb = "wrote" if options["commit"] else "would write"
        self.stdout.write(
            f"{verb} {written} profiles; skipped {len(secondary)} second household "
            f"members and {no_file} clients with no financial_status row; "
            f"{'removed' if options['commit'] else 'would remove'} {n_stale} "
            "single-client profiles of clients now in a household"
        )
        self.stdout.write("Pain Point Impact 1 across them:")
        for key, n in leads.most_common():
            self.stdout.write(f"  {n:7d}  {key}")
        if not options["commit"]:
            self.stdout.write("Dry run: nothing written. Pass --commit to store.")
