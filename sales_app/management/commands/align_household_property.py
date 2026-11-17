"""Put every linked household's two files on one set of house figures.

Linking now does this at link time (household_property.align_household). This
is the same alignment for households linked before it did. The dry run of
2026-10-22 found the two files disagreeing on at least one house figure in
15,571 of 15,616 linked pairs -- the home value in 15,488 -- because each file's
figures came from its own import and its own credit and property pulls. That
is why households looked unsynced even where the sync worked: it only carries
changes forward.

- A figure only one file holds is copied to the other.
- Where both hold one and they differ, the household keeps a rep-typed home
  value, otherwise the newer file's figure (data_as_of), otherwise the
  primary's; the other file is overwritten. Home values more than 15% apart
  are left for a rep (household_property.HOME_VALUE_SETTLE_MAX_GAP).

Balances and payments are never touched -- see household_property.

DRY RUN BY DEFAULT. Nothing is written without --apply. Every value written is
logged on that client's file with its old value (ClientFieldEdit, screen
"household_backfill"). On production, follow
docs/runbooks/prod-management-commands.md: snapshot RDS, run without --apply
first, then --apply --limit for a small first batch.
"""

from collections import Counter, defaultdict
from contextlib import contextmanager

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models.signals import post_save

from sales_app.household_property import (
    HOME_VALUE_SETTLE_MAX_GAP,
    align_household,
    home_value_gap,
)
from sales_app.models import FinancialStatus, HouseholdMember, Users
from sales_app.signals import financial_status_refresh_cached_savings

EDITED_BY = "align_household_property"
BATCH = 2000

# (low, high, label) as a fraction of the larger home value.
GAP_BUCKETS = (
    (0, 0.05, "under 5%"),
    (0.05, 0.15, "5-15%"),
    (0.15, 0.30, "15-30%"),
    (0.30, 0.60, "30-60%"),
    (0.60, None, "60% or more"),
)


@contextmanager
def _savings_refresh_deferred():
    """Hold back the per-save cached-savings recalculation.

    The receiver recomputes the client's savings on every financial_status
    save; align_household can save a client's rows several times. The
    command recalculates once per changed client instead (_refresh_cached_savings).
    """
    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        yield
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )


def _refresh_cached_savings(row):
    """What the post_save receiver does after a save, run once for `row`."""
    financial_status_refresh_cached_savings(sender=FinancialStatus, instance=row)


def _gap_bucket(a, b):
    """Which GAP_BUCKETS label the gap between two home values falls in."""
    gap = home_value_gap(a, b)
    for low, high, label in GAP_BUCKETS:
        if high is None or gap < high:
            return label


class Command(BaseCommand):
    help = (
        "Put linked households' two files on one set of house figures "
        "(dry run unless --apply)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the fills. Without it nothing is written.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Fill at most N households. Use for a small, inspectable first run.",
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=0,
            help="Print N households that would be (or were) filled, with the columns.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        limit = options["limit"]
        sample = options["sample"]

        households = 0
        skipped = Counter()
        changed_households = 0
        filled_files = 0
        filled_columns = Counter()
        settled_households = 0
        settled_files = 0
        settled_columns = Counter()
        decided_home_value = Counter()
        decided_other = Counter()
        home_value_gaps = Counter()
        home_values_left = 0
        tidied_files = 0
        tidied_columns = Counter()
        printed = 0

        # Loaded up front in a few large queries. One household at a time was
        # five round trips each -- membership, the two files, their rows, and
        # a transaction -- which from a laptop to RDS is over an hour for
        # ~15,000 households, almost all of it waiting on the network.
        members_by_household = defaultdict(list)
        for household_id, user_id in (
            HouseholdMember.objects.filter(unlinked_at__isnull=True)
            .order_by("household_id", "user_id")
            .values_list("household_id", "user_id")
        ):
            members_by_household[household_id].append(user_id)
        user_ids = [u for ids in members_by_household.values() for u in ids]
        users = {}
        for start in range(0, len(user_ids), BATCH):
            for user in Users.objects.prefetch_related("financialstatus_set").filter(
                user_id__in=user_ids[start : start + BATCH]
            ):
                users[user.user_id] = user

        for household_id in sorted(members_by_household):
            member_ids = members_by_household[household_id]
            if len(member_ids) != 2:
                skipped["not exactly two active members"] += 1
                continue
            pair = [users[u] for u in member_ids if u in users]
            if len(pair) != 2:
                skipped["a member has no client file"] += 1
                continue
            if not all(user.financialstatus_set.all() for user in pair):
                skipped["a member has no financial record"] += 1
                continue
            households += 1

            # A dry run reads only the rows loaded above, so it needs no
            # transaction; --apply writes each household atomically.
            kwargs = dict(edited_by=EDITED_BY, screen="household_backfill", apply=apply)
            if apply:
                with transaction.atomic(), _savings_refresh_deferred():
                    result = align_household(*pair, **kwargs)
                    # Once per row that changed, instead of on every save --
                    # the recalculation is the slow part of a write.
                    for row in result["written_rows"]:
                        _refresh_cached_savings(row)
            else:
                result = align_household(*pair, **kwargs)

            for column, reason in result["decided_by"].items():
                if column == "home_market_value":
                    decided_home_value[reason] += 1
                else:
                    decided_other[reason] += 1
            if result["home_values"]:
                home_value_gaps[_gap_bucket(*result["home_values"])] += 1
            if "home_market_value" in result["unsettled"]:
                home_values_left += 1
            for columns in result["tidied"].values():
                tidied_files += 1
                tidied_columns.update(columns)
            if not (result["filled"] or result["settled"] or result["tidied"]):
                continue
            changed_households += 1
            for columns in result["filled"].values():
                filled_files += 1
                filled_columns.update(columns)
            if result["settled"]:
                settled_households += 1
            for columns in result["settled"].values():
                settled_files += 1
                settled_columns.update(columns)
            if printed < sample:
                printed += 1
                parts = (
                    [
                        f"client {user_id} fill {', '.join(columns)}"
                        for user_id, columns in sorted(result["filled"].items())
                    ]
                    + [
                        f"client {user_id} match {', '.join(columns)}"
                        for user_id, columns in sorted(result["settled"].items())
                    ]
                    + [
                        f"client {user_id} reformat {', '.join(columns)}"
                        for user_id, columns in sorted(result["tidied"].items())
                    ]
                )
                self.stdout.write(f"  household {household_id}: " + "; ".join(parts))
            if limit is not None and changed_households >= limit:
                self.stdout.write(f"Stopped at --limit {limit}.")
                break

        be = "" if apply else "to be "
        self.stdout.write(
            f"{'APPLIED' if apply else 'DRY RUN -- nothing written'}\n"
            f"Linked pairs checked: {households}\n"
            f"Households changed: {changed_households}\n"
            f"Blanks {be}filled: {filled_files} client files"
        )
        for column, count in filled_columns.most_common():
            self.stdout.write(f"  {column}: {count}")
        self.stdout.write(
            f"Disagreements {be}settled: {settled_households} households, "
            f"{settled_files} client files {'overwritten' if apply else 'to overwrite'}"
        )
        for column, count in settled_columns.most_common():
            self.stdout.write(f"  {column}: {count}")
        self.stdout.write(
            f"Dates {be}rewritten in the form the app reads "
            f"(were stored like 20200910.0): {tidied_files} client files"
        )
        for column, count in tidied_columns.most_common():
            self.stdout.write(f"  {column}: {count}")
        labels = {
            "typed": "a rep typed it",
            "newer": "that file's data is newer",
            "primary": "neither is newer, so the primary's",
        }
        for title, counter in (
            ("Home values kept because", decided_home_value),
            ("Other figures kept because", decided_other),
        ):
            self.stdout.write(title + ":")
            for reason in ("typed", "newer", "primary"):
                if counter[reason]:
                    self.stdout.write(f"  {labels[reason]}: {counter[reason]}")
        self.stdout.write(
            "How far apart the two home values are (difference / larger value):"
        )
        for bucket in GAP_BUCKETS:
            self.stdout.write(f"  {bucket[2]}: {home_value_gaps[bucket[2]]}")
        self.stdout.write(
            f"Home values left for a rep (more than "
            f"{HOME_VALUE_SETTLE_MAX_GAP:.0%} apart): {home_values_left}"
        )
        for reason, count in skipped.most_common():
            self.stdout.write(f"Skipped, {reason}: {count}")
