"""EXSTNGIMPL-330: financial_status.data_as_of -- when the numbers came from a bureau.

`created_at` answers "when was this row inserted", which is not the same
question, and the two diverge the moment a soft pull rewrites the balances
underneath a row. Measured on production 2026-09-10: 761 clients hold
soft_pull_entries and 749 of them (98.4%) already carry a `created_at` that
predates their own soft-pull data -- mean 149 days stale, worst 706.

So the date shown next to a mortgage balance was, for those clients, the date
of an import that no longer describes the number beside it. George asked for
exactly this field in comment 17079 ("We need the date the data was pulled from
the bureau to reconcile the household data").

NULL means "never refreshed since import": read `created_at` as the import
vintage. A date means a soft pull put these balances here, on that day.
"""

import datetime
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from sales_app.models import (
    FinancialStatus, SoftPullEntry, Users, today_us_eastern,
)
from sales_app.views import update_financial_status_from_soft_pull


def make_user(user_id, first_name="Rebecca"):
    return Users.objects.create(
        user_id=user_id, first_name=first_name, last_name="Tester",
        address="14 COPPER LOOP", zip_code=27332,
    )


def make_fin(user_id, created_at="2024-09-05"):
    """A FinancialStatus row. See test_household_soft_pull.make_fin for why the
    post_save receiver is disconnected around the insert."""
    from django.db.models.signals import post_save
    from sales_app.signals import financial_status_refresh_cached_savings

    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        return FinancialStatus.objects.create(
            user_id=user_id, level=1, created_at=created_at,
            new_term_with_goodloan=360, home_market_value=400000,
            purchase_price=400000,
        )
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )


class TestDataAsOfIsStamped(TestCase):
    """The stamp belongs on the save that rewrites the balances, nowhere else.

    Expected dates here are `today_us_eastern()`, never `datetime.date.today()`.
    The stamp is written with `timezone.localdate()` under
    TIME_ZONE="America/New_York", so it is the Eastern date; `date.today()` is
    whatever local date the machine running the test happens to be on. Those
    two disagree for four hours every day on a UTC CI runner (20:00-24:00 ET)
    and for the 23:00 hour on a Central dev box -- which is how these tests
    failed on 2026-09-25 with nothing whatever wrong in the code under test.

    Asserting `today_us_eastern()` rather than re-calling `timezone.localdate()`
    keeps the check independent: it still fails if the stamp is ever moved to a
    UTC clock, which mirroring the implementation would hide.
    """

    def setUp(self):
        make_user(270845)
        self.fin = make_fin(270845)

    def test_a_soft_pull_recompute_stamps_todays_date(self):
        SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.fin.financial_status_id,
            category="revolving", lender="AMEX",
            balance_amount=100, payment_amount=25, source="prefi",
        )
        update_financial_status_from_soft_pull(
            270845, self.fin.financial_status_id,
            touched_categories={"revolving"},
        )
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.data_as_of, today_us_eastern())

    def test_created_at_is_left_alone(self):
        """The import vintage is a separate fact and must survive the refresh.

        Overwriting created_at would destroy the only record of how old the
        original purchase was, and the linker and the household comparison both
        read it.
        """
        SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.fin.financial_status_id,
            category="revolving", lender="AMEX",
            balance_amount=100, payment_amount=25, source="prefi",
        )
        update_financial_status_from_soft_pull(
            270845, self.fin.financial_status_id,
            touched_categories={"revolving"},
        )
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.created_at, datetime.date(2024, 9, 5))

    def test_a_report_with_no_accounts_still_stamps(self):
        """The stamp records that we looked, not that anything changed.

        A client who genuinely carries no debt is a real, current answer. If
        only a balance change stamped the date, the cleanest files would look
        like the stalest ones.
        """
        update_financial_status_from_soft_pull(
            270845, self.fin.financial_status_id, touched_categories=set(),
        )
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.data_as_of, today_us_eastern())

    def test_an_untouched_row_keeps_a_null_data_as_of(self):
        """225k rows have never been refreshed and must not claim otherwise."""
        self.fin.refresh_from_db()
        self.assertIsNone(self.fin.data_as_of)


class TestDataAsOfBackfill(TestCase):
    """Backfill the 749 rows whose balances were already rewritten.

    Their real as-of date is when their soft-pull rows arrived -- that is when
    the numbers currently on the row came from a bureau. Every other row stays
    NULL: we do not know a refresh date for them, and inventing one from
    created_at would reintroduce the exact lie the column exists to remove.
    """

    def setUp(self):
        # Refreshed: has soft-pull entries.
        make_user(270845)
        self.refreshed = make_fin(270845)
        SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.refreshed.financial_status_id,
            category="revolving", lender="AMEX",
            balance_amount=100, payment_amount=25, source="prefi",
        )
        # Never refreshed: no entries at all.
        make_user(98866, "James")
        self.untouched = make_fin(98866)

    def test_a_refreshed_row_is_dated_from_its_newest_entry(self):
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        newest = SoftPullEntry.objects.filter(user_id=270845).first()
        # localtime() for the same reason the command uses it -- a bare .date()
        # here is the UTC date and would disagree every evening.
        self.assertEqual(self.refreshed.data_as_of,
                         timezone.localtime(newest.created_at).date())

    def test_an_evening_entry_is_dated_in_eastern_not_utc(self):
        """A pull after 7-8pm ET is stored with the NEXT day's UTC timestamp.

        `created_at` is a timestamptz and the connection runs in UTC, so
        `created_at.date()` is the UTC date -- one day ahead for any pull made
        between 19:00/20:00 ET (EST/EDT) and midnight. The as-of date a rep
        reads must be the Eastern day the pull actually happened on.

        Measured on production 2026-09-25: 10 of the 768 stamped rows carry a
        date one day late for exactly this reason.

        Fixed to an explicit timestamp rather than "now" so this pins the
        conversion at every hour of the day, not only in the evening.
        """
        SoftPullEntry.objects.filter(user_id=270845).update(
            # 02:30 UTC == 22:30 the previous evening in Eastern (EDT).
            created_at=datetime.datetime(2026, 7, 31, 2, 30,
                                         tzinfo=datetime.timezone.utc)
        )
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        self.assertEqual(self.refreshed.data_as_of, datetime.date(2026, 7, 30))

    def test_the_newest_entry_wins_when_there_are_several(self):
        old = SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.refreshed.financial_status_id,
            category="auto_loan", lender="FORD CREDIT",
            balance_amount=9000, payment_amount=300, source="prefi",
        )
        SoftPullEntry.objects.filter(pk=old.pk).update(
            created_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        )
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        self.assertNotEqual(self.refreshed.data_as_of, datetime.date(2025, 1, 1))

    def test_a_row_with_no_entries_stays_null(self):
        call_command("backfill_financial_status_data_as_of")
        self.untouched.refresh_from_db()
        self.assertIsNone(self.untouched.data_as_of)

    def test_dry_run_writes_nothing(self):
        call_command("backfill_financial_status_data_as_of", "--dry-run")
        self.refreshed.refresh_from_db()
        self.assertIsNone(self.refreshed.data_as_of)

    def test_running_twice_changes_nothing_the_second_time(self):
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        first = self.refreshed.data_as_of
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        self.assertEqual(self.refreshed.data_as_of, first)

    def test_a_date_already_set_is_never_overwritten(self):
        """A live stamp is better evidence than a backfilled guess.

        Once update_financial_status_from_soft_pull has stamped a row, that
        date came from an actual refresh. Re-running the backfill later must
        not push it back to whenever the rows happen to be dated.
        """
        FinancialStatus.objects.filter(pk=self.refreshed.pk).update(
            data_as_of=datetime.date(2026, 9, 9)
        )
        call_command("backfill_financial_status_data_as_of")
        self.refreshed.refresh_from_db()
        self.assertEqual(self.refreshed.data_as_of, datetime.date(2026, 9, 9))
