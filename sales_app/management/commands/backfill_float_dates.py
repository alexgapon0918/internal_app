"""Rewrite dates stored as decimals in the form the app reads, on every client file.

A pandas float column on the way in left original_loan_date / va_loan_date as
"20200910.0" and users.birth_date as "196805.0". align_household_property
rewrote these only inside linked households (3,600+ dates); this does the same
for every client file.

- Only a real date loses its float tail: "20200910.0" -> "20200910",
  "196805.0" -> "196805" (household_property.canonical).
- Anything else that is not a date -- "199100" (month 00), "0", "04271216" --
  is counted and listed, never changed. Which date was meant is not knowable.

DRY RUN BY DEFAULT. Nothing is written without --apply. Every value written is
logged on that client's file with its old value (ClientFieldEdit, screen
"date_backfill"). Each financial_status row is saved once and its cached
savings recalculated once. On production, follow
docs/runbooks/prod-management-commands.md: snapshot RDS, run without --apply
first, then --apply --limit for a small first batch.
"""

from collections import Counter, defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.date_formats import date_digits
from sales_app.household_property import canonical, record, unreadable_dates
from sales_app.management.commands.align_household_property import (
    BATCH,
    _refresh_cached_savings,
    _savings_refresh_deferred,
)
from sales_app.models import FinancialStatus, Users

EDITED_BY = "backfill_float_dates"
SCREEN = "date_backfill"
# (model, column, digits the app reads it as)
COLUMNS = (
    (Users, "birth_date", 6),
    (FinancialStatus, "original_loan_date", 8),
    (FinancialStatus, "va_loan_date", 8),
)
SHOW_IMPOSSIBLE = 15


def _write(obj, fixes, financial_status_id):
    """Save `fixes` onto `obj` in one save; return edit-log entries."""
    edits = [
        {
            "field_key": column,
            "old": getattr(obj, column),
            "new": value,
            # The log shows birth months as MM/YYYY, so old and new would read
            # the same there; the note keeps the stored text.
            "note": "Same date, rewritten in the form the app reads "
            f'(was stored as "{getattr(obj, column)}").',
            "financial_status_id": financial_status_id,
        }
        for column, value in fixes.items()
    ]
    for column, value in fixes.items():
        setattr(obj, column, value)
    obj.save(update_fields=list(fixes))
    return edits


class Command(BaseCommand):
    help = (
        "Rewrite dates stored as decimals (20200910.0) in the form the app "
        "reads, on every client file (dry run unless --apply)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the rewrites. Without it nothing is written.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Change at most N client files. Use for a small, inspectable first run.",
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=0,
            help="Print N client files that would be (or were) changed, with the columns.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        limit = options["limit"]
        sample = options["sample"]

        # One pass over the date columns only, to find the clients to change
        # and the values nothing can be done about.
        candidates = set()
        impossible = defaultdict(Counter)
        for model, column, length in COLUMNS:
            rows = model.objects.exclude(**{f"{column}__isnull": True}).exclude(
                **{column: ""}
            )
            for user_id, value in rows.values_list("user_id", column).iterator(
                chunk_size=5000
            ):
                if canonical(column, value) != value:
                    candidates.add(user_id)
                elif value.strip() and not date_digits(value, length):
                    impossible[column][value] += 1

        # A row with no client file has no file to log the change on.
        candidates.discard(None)
        changed_files = 0
        rewritten = Counter()
        refreshed = 0
        printed = 0
        candidates = sorted(candidates)
        done = False
        for start in range(0, len(candidates), BATCH):
            users = Users.objects.prefetch_related("financialstatus_set").filter(
                user_id__in=candidates[start : start + BATCH]
            )
            for user in users.order_by("user_id"):
                # Re-read from the loaded row, not the scan: a rep may have
                # saved this file since.
                changes = [(user, None, unreadable_dates(user))] + [
                    (row, row.pk, unreadable_dates(row))
                    for row in user.financialstatus_set.all()
                ]
                changes = [change for change in changes if change[2]]
                if not changes:
                    continue
                if apply:
                    with transaction.atomic(), _savings_refresh_deferred():
                        edits = []
                        for obj, financial_status_id, fixes in changes:
                            edits += _write(obj, fixes, financial_status_id)
                        record(user.user_id, edits, edited_by=EDITED_BY, screen=SCREEN)
                        # Once per changed row, after every date of the
                        # client's is written.
                        for obj, financial_status_id, _fixes in changes:
                            if financial_status_id is not None:
                                _refresh_cached_savings(obj)
                                refreshed += 1
                changed_files += 1
                for _obj, _id, fixes in changes:
                    rewritten.update(list(fixes))
                if printed < sample:
                    printed += 1
                    self.stdout.write(
                        f"  client {user.user_id}: "
                        + "; ".join(
                            ", ".join(fixes)
                            + (f" (row {fs_id})" if fs_id is not None else "")
                            for _obj, fs_id, fixes in changes
                        )
                    )
                if limit is not None and changed_files >= limit:
                    self.stdout.write(f"Stopped at --limit {limit}.")
                    done = True
                    break
            if done:
                break

        be = "" if apply else "to be "
        self.stdout.write(
            f"{'APPLIED' if apply else 'DRY RUN -- nothing written'}\n"
            f"Client files {be}changed: {changed_files}\n"
            f"Dates {be}rewritten in the form the app reads "
            f"(were stored like 20200910.0 / 196805.0):"
        )
        for column, count in rewritten.most_common():
            self.stdout.write(f"  {column}: {count}")
        if apply:
            self.stdout.write(f"Cached savings recalculated: {refreshed} rows")
        self.stdout.write("Not dates, left as stored (no form of them is a date):")
        for _model, column, _length in COLUMNS:
            values = impossible[column]
            self.stdout.write(f"  {column}: {sum(values.values())}")
            for value, count in values.most_common(SHOW_IMPOSSIBLE):
                self.stdout.write(f"    {value!r}: {count}")
            if len(values) > SHOW_IMPOSSIBLE:
                self.stdout.write(
                    f"    ... and {len(values) - SHOW_IMPOSSIBLE} other values"
                )
