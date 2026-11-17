"""Link mutually confirmed spouse pairs into households.

A pair qualifies when both files share a normalised address and ZIP, AND each
file's wife_husband_names equals the other's first_name. That mutual agreement
across two independent fields is what makes the match trustworthy: 15,584
production pairs qualify (verified against prod 2026-08-04; an earlier 17,310
here counted pairs at crowded 3+ addresses that this command never links).

Deliberately NOT linked:
  - single-direction confirmations (only one file names the other)
  - bare address matches with no name corroboration
  - any address with 3+ occupants -- roommates and multi-generational homes
    are where a wrong link is most likely and most confusing
  - two housemates who share a first name -- each file's spouse-name field
    would trivially equal the other's first name for the wrong reason (a
    father and son both named John at one address, say)
  - a file whose wife_husband_names names ITSELF -- 1,710 production rows
    carry the client's own first name there, which confirms nothing
  - addresses that normalise to an empty string (blank or whitespace-only) --
    there is no real address evidence to match on

Idempotent. Never recreates the SAME PAIR a rep has unlinked -- the tombstone
is keyed on the two user_ids together, not on either user alone. A user whose
address changes (a genuine remarriage or a data correction) can still be
auto-linked to a *different* partner; only the exact previously-unlinked pair
is permanently blocked. Widening this to "either user, with anyone" would make
a re-addressed client permanently invisible to the linker with no way for a
rep to tell why.

WARNING: .env points at production RDS. Use --dry-run first, then --limit for
a small, inspectable first batch. --sample (with --dry-run) prints the
evidence behind N candidate pairs so an operator can read the match rather
than trust the aggregate count.

The Household is the dominant profile (2026-10-21). Every household this
command creates has its house figures aligned (household_property) and its
other shared fields seeded (household_sync: the primary's win, the spouse's
fill only what the primary has empty) in the same transaction, and gets its
household_profiles row. Balances and payments are never copied.

--sync-existing seeds ACTIVE households linked before that rule (the 15,584
from the first run), oldest first, honouring --limit and --dry-run; their
house figures are align_household_property's job. It is opt-in because it
writes shared fields onto files that have been left alone since they were
linked. Seeding is idempotent, so a re-run
changes nothing it already changed. Neither path ever calls the credit
vendor: a link is not a pull.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import IntegrityError, transaction
from django.utils import timezone

from sales_app import household_sync
from sales_app.household_property import align_household
from sales_app.models import FinancialStatus, Household, HouseholdMember, Users

SEEDED_BY = "link_households"


def _norm(value):
    if value is None:
        return ""
    return " ".join(str(value).strip().lower().split())


class Command(BaseCommand):
    help = "Link mutually confirmed spouse pairs into households."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be linked without writing anything.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Link at most N households. Use for a small, inspectable first run.",
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=0,
            help="With --dry-run, print N candidate pairs and the evidence behind them.",
        )
        parser.add_argument(
            "--sync-existing",
            action="store_true",
            help=(
                "Instead of linking, seed the shared fields and write the "
                "household profile for active households that have none yet."
            ),
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        limit = options["limit"]
        sample_n = options["sample"]

        if options["sync_existing"]:
            self._sync_existing(dry_run=dry_run, limit=limit)
            return

        # FinancialStatus is not unique per user -- 3,271 production clients
        # have more than one row, so "which row wins" has to be decided
        # explicitly. A per-row correlated subquery (OuterRef/Subquery) would
        # run once per one of ~167,745 financial_status rows against an
        # unmanaged table whose indexes we do not control. Instead: one
        # sequential scan ordered so that, for each user, the last row we see
        # is the newest (by created_at, then id) -- a plain dict overwrite
        # reproduces "latest row wins" with no per-row subquery at all.
        latest_name_by_user = {}
        for user_id, wife_husband_names in (
            FinancialStatus.objects.exclude(user_id__isnull=True)
            .order_by("user_id", "created_at", "financial_status_id")
            .values_list("user_id", "wife_husband_names")
            .iterator(chunk_size=2000)
        ):
            latest_name_by_user[user_id] = wife_husband_names
        spouse_by_user = {
            user_id: name
            for user_id, name in latest_name_by_user.items()
            if name is not None
        }

        user_record = {}
        by_address = defaultdict(list)
        fields = ("user_id", "first_name", "last_name", "address", "zip_code")
        for user_id, first_name, last_name, address, zip_code in (
            Users.objects.exclude(address__isnull=True)
            .exclude(address="")
            .values_list(*fields)
            .iterator(chunk_size=2000)
        ):
            by_address[(_norm(address), _norm(zip_code))].append(
                (user_id, _norm(first_name))
            )
            user_record[user_id] = {
                "first_name": first_name,
                "last_name": last_name,
                "address": address,
                "zip_code": zip_code,
            }

        already_linked = set(
            HouseholdMember.objects.filter(unlinked_at__isnull=True).values_list(
                "user_id", flat=True
            )
        )

        # Tombstone previously-unlinked PAIRS, not users. A household only
        # ever has the two original members, so any household with an
        # unlinked member names the exact pair a rep chose to split; collect
        # both user_ids per such household as one blocked pair.
        unlinked_household_ids = set(
            HouseholdMember.objects.filter(unlinked_at__isnull=False).values_list(
                "household_id", flat=True
            )
        )
        tombstoned_pairs = set()
        if unlinked_household_ids:
            members_by_household = defaultdict(list)
            for household_id, user_id in HouseholdMember.objects.filter(
                household_id__in=unlinked_household_ids
            ).values_list("household_id", "user_id"):
                members_by_household[household_id].append(user_id)
            for user_ids in members_by_household.values():
                if len(user_ids) == 2:
                    tombstoned_pairs.add(tuple(sorted(user_ids)))

        pairs = []
        skipped_crowded = 0
        skipped_already_linked = 0
        skipped_previously_unlinked = 0
        for (address_key, _zip_key), occupants in by_address.items():
            # _norm() turns a whitespace-only address into "", which would
            # otherwise become a shared bucket key and link people who carry
            # no real address evidence at all.
            if not address_key:
                continue

            if len(occupants) != 2:
                if len(occupants) > 2:
                    skipped_crowded += 1
                continue

            (a_id, a_first), (b_id, b_first) = occupants

            # Two housemates sharing a first name cannot mutually confirm:
            # each file's spouse name would match the other's first name for
            # the wrong reason. John Sr. and John Jr. at one address would
            # otherwise link as a married couple.
            if a_first == b_first:
                continue

            a_spouse = _norm(spouse_by_user.get(a_id))
            b_spouse = _norm(spouse_by_user.get(b_id))

            # 1,710 production rows carry the client's OWN first name in
            # wife_husband_names. A self-named file confirms nothing.
            if a_spouse == a_first or b_spouse == b_first:
                continue

            a_names_b = bool(a_spouse == b_first and b_first)
            b_names_a = bool(b_spouse == a_first and a_first)
            if not (a_names_b and b_names_a):
                continue

            if a_id in already_linked or b_id in already_linked:
                skipped_already_linked += 1
                continue

            pair_key = tuple(sorted((a_id, b_id)))
            if pair_key in tombstoned_pairs:
                skipped_previously_unlinked += 1
                continue

            pairs.append(pair_key)

        if limit is not None:
            pairs = pairs[:limit]

        self.stdout.write(
            f"{len(pairs)} households to link "
            f"({skipped_already_linked} already linked, "
            f"{skipped_previously_unlinked} previously unlinked by a rep, "
            f"{skipped_crowded} crowded addresses skipped)"
        )

        if dry_run:
            self.stdout.write("--dry-run: nothing written")
            if sample_n:
                shown = min(sample_n, len(pairs))
                self.stdout.write(f"--- sample of {shown} candidate pair(s) ---")
                for a_id, b_id in pairs[:sample_n]:
                    a = user_record.get(a_id, {})
                    b = user_record.get(b_id, {})
                    self.stdout.write(
                        f"  {a_id} {a.get('first_name')} {a.get('last_name')}"
                        f"  <->  {b_id} {b.get('first_name')} {b.get('last_name')}"
                    )
                    self.stdout.write(
                        f"    address={a.get('address')!r} zip={a.get('zip_code')!r}"
                    )
                    self.stdout.write(
                        f"    {a_id}.wife_husband_names={spouse_by_user.get(a_id)!r}"
                        f"   {b_id}.wife_husband_names={spouse_by_user.get(b_id)!r}"
                    )
            return

        created = 0
        for primary_id, spouse_id in pairs:
            try:
                with transaction.atomic():
                    # EXSTNGIMPL-330 step 1. Linking declares that one loan
                    # appears on two credit files, and those files sit a median
                    # 118 days apart -- which is why the two spouses' mortgage
                    # balances disagree. So record a standing request to put
                    # both files on one date.
                    #
                    # Stamped only on CREATE, so a re-run never resurrects a
                    # request a rep has already satisfied. And it is a request,
                    # not a pull: this command must never buy a credit inquiry
                    # as a side effect. See the module docstring's warning about
                    # what .env points at.
                    household = Household.objects.create(
                        refresh_requested_at=timezone.now()
                    )
                    HouseholdMember.objects.create(
                        household=household,
                        user_id=primary_id,
                        role=HouseholdMember.Role.PRIMARY,
                        link_source=HouseholdMember.LinkSource.AUTO,
                    )
                    HouseholdMember.objects.create(
                        household=household,
                        user_id=spouse_id,
                        role=HouseholdMember.Role.SPOUSE,
                        link_source=HouseholdMember.LinkSource.AUTO,
                    )
                    # One house from here on: fill each file's blank house
                    # figures from the other's, as a manual link does. Never
                    # overwrites a figure either file already holds.
                    pair = list(
                        Users.objects.prefetch_related("financialstatus_set")
                        .filter(user_id__in=(primary_id, spouse_id))
                        .order_by("user_id")
                    )
                    if len(pair) == 2:
                        align_household(
                            *pair,
                            edited_by="link_households",
                            screen="household_link",
                        )
                    # Same transaction: a pair is never linked unseeded.
                    household_sync.seed_household(
                        household, SEEDED_BY, screen="link_households"
                    )
            except IntegrityError as exc:
                # A concurrent writer (another run, a manual link) can race
                # us between the membership check above and this insert.
                # One lost pair must not lose the whole run's summary.
                self.stderr.write(
                    self.style.WARNING(f"Skipped {primary_id}/{spouse_id}: {exc}")
                )
                continue
            except Exception as exc:
                # An align or seed that fails rolls the link back with it
                # (same transaction), and the batch carries on.
                self.stderr.write(
                    self.style.WARNING(
                        f"Skipped {primary_id}/{spouse_id}: seeding failed: {exc}"
                    )
                )
                continue
            created += 1

        self.stdout.write(self.style.SUCCESS(f"Linked {created} households"))

    def _sync_existing(self, *, dry_run, limit):
        """Seed + profile for active pairs that have no profile row yet.

        "No profile row" is the idempotency key: a household this has already
        handled is skipped on the next run, and one whose profile was deleted
        by an unlink is no longer an active pair.
        """
        from sales_app.models import HouseholdProfile

        active = (
            HouseholdMember.objects.filter(unlinked_at__isnull=True)
            .values_list("household_id", flat=True)
            .distinct()
        )
        have_profile = HouseholdProfile.objects.values_list("household_id", flat=True)
        pending = list(
            Household.objects.filter(id__in=active)
            .exclude(id__in=have_profile)
            .order_by("id")
            .values_list("id", flat=True)
        )
        pending = [hid for hid in pending if household_sync.household_pair(hid)]
        if limit is not None:
            pending = pending[:limit]
        self.stdout.write(f"{len(pending)} existing households to seed")
        if dry_run:
            self.stdout.write("--dry-run: nothing written")
            return

        seeded = 0
        for household_id in pending:
            try:
                with transaction.atomic():
                    household_sync.seed_household(
                        household_id, SEEDED_BY, screen="link_households"
                    )
            except Exception as exc:  # one bad file must not stop the batch
                self.stderr.write(
                    self.style.WARNING(f"Skipped household {household_id}: {exc}")
                )
                continue
            seeded += 1
        self.stdout.write(self.style.SUCCESS(f"Seeded {seeded} households"))
