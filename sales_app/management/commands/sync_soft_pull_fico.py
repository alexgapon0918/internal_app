"""Copy soft-pull FICO scores into users.fico for clients pulled before the live copy.

Precedence and the reasoning are in sales_app/fico_sync.py. Dry run by
default: prints counts only (no names, no scores). ``--apply`` writes, one
client_field_edits row per copy (screen ``soft_pull_fico``).

The backfill is conservative: a FICO already on file that the pull DISAGREES
with is only replaced when an edit history accounts for it, because an
Edit-page entry made before this shipped left no date to compare with. Those
clients are counted as ``unverified_file_fico`` for a person to review.
"""

from collections import Counter

from django.core.management.base import BaseCommand

from sales_app.completeness.selection import latest_financial_status
from sales_app.fico_sync import sync_soft_pull_fico
from sales_app.models import PreFiPrequalification, Users


class Command(BaseCommand):
    help = "Copy the newest soft-pull FICO into users.fico where it should win."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the copies.")

    def handle(self, *args, **options):
        apply = options["apply"]
        user_ids = (
            PreFiPrequalification.objects.filter(
                status="Success", fico_score__isnull=False
            )
            .values_list("user_id", flat=True)
            .distinct()
        )
        outcomes = Counter()
        for user in Users.objects.filter(user_id__in=list(user_ids)).prefetch_related(
            "financialstatus_set"
        ):
            result = sync_soft_pull_fico(
                user,
                latest_financial_status(user),
                edited_by="sync_soft_pull_fico",
                dry_run=not apply,
                conservative=True,
            )
            outcomes[result.reason] += 1
            if result.changed and result.old is None:
                outcomes["filled_blank"] += 1
        mode = "applied" if apply else "dry run"
        self.stdout.write(
            f"sync_soft_pull_fico ({mode}): "
            + ", ".join(
                f"{reason}={count}" for reason, count in sorted(outcomes.items())
            )
        )
