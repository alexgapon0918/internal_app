"""Apply every stored title record to its client's Spouse Name (EXSTNGIMPL-395).

New title fetches sync as they are stored (completeness/store.py). This catches
up the records stored before that existed. It makes no vendor calls: it reads
the payload already in property_records.

The rules are sales_app/title_spouse.decide_sync. In short: the title's
co-owner fills a blank Spouse Name, replaces one that only repeats the client's
own first name, and replaces values nobody has hand-edited since the sync
existed. Clients not named on their own title are skipped.

Spouse Name is half of what link_households matches on, so a run here can
make more households linkable. That command still needs its own run.

WARNING: .env points at production RDS. Use --dry-run first (with --sample to
read individual changes; the sample shows only rows whose name changes), then
--limit for a small, inspectable first batch.
"""

from collections import Counter

from django.core.management.base import BaseCommand

from sales_app import title_spouse
from sales_app.completeness.selection import latest_financial_status
from sales_app.completeness.spouse_sync import USABLE_OUTCOMES, sync_spouse_from_title
from sales_app.models import PropertyRecord, Users

CHUNK = 500


class Command(BaseCommand):
    help = "Sync Spouse Name from each client's stored title record."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Report what would change without writing anything.",
        )
        parser.add_argument(
            "--limit", type=int, default=None,
            help="Process at most N title records.",
        )
        parser.add_argument(
            "--sample", type=int, default=0,
            help="Print N of the changes (stored value -> new value).",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        sample_left = options["sample"]

        records = PropertyRecord.objects.filter(outcome__in=USABLE_OUTCOMES).order_by(
            "user_id"
        )
        if options["limit"]:
            records = records[: options["limit"]]

        tally = Counter()
        batch = []
        for record in records.iterator(chunk_size=CHUNK):
            batch.append(record)
            if len(batch) >= CHUNK:
                sample_left = self._run(batch, dry_run, tally, sample_left)
                batch = []
        if batch:
            self._run(batch, dry_run, tally, sample_left)

        verb = "Would" if dry_run else "Did"
        self.stdout.write(f"{verb}:")
        for (action, reason), count in sorted(tally.items()):
            self.stdout.write(f"  {action:<6} {reason:<45} {count}")

    def _run(self, records, dry_run, tally, sample_left):
        users = Users.objects.filter(
            user_id__in=[record.user_id for record in records]
        ).prefetch_related("financialstatus_set")
        by_id = {user.user_id: user for user in users}

        for record in records:
            user = by_id.get(record.user_id)
            if user is None:
                tally[(title_spouse.KEEP, "no client")] += 1
                continue
            before = getattr(latest_financial_status(user), "wife_husband_names", None)
            decision = sync_spouse_from_title(
                user, record.outcome, record.payload, dry_run=dry_run
            )
            change = title_spouse.describe_change(decision, before, user.first_name)
            tally[(decision.action, change)] += 1
            # Only a sample that changes what a rep sees is worth reading;
            # "already matches" rows are most of a run and say nothing.
            visible = decision.action == title_spouse.CLEAR or (
                decision.action == title_spouse.WRITE
                and not change.startswith("already matches")
            )
            if sample_left and visible:
                self.stdout.write(
                    f"  user {user.user_id}: {before!r} -> {decision.value!r}"
                )
                sample_left -= 1
        return sample_left
