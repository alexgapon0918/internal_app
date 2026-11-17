"""Spending the 30,000-call monthly allowance deliberately.

The allowance is shared with live rep traffic, so a backfill cannot claim all
of it: the reserve is what stops a bulk run from leaving reps unable to open a
Property Data page for the rest of the month.

TestCase: ApiCallLedger is managed=True. Times are passed in rather than read
from a clock, so the month boundary is testable.
"""

from datetime import datetime, timezone as dt_timezone

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from sales_app.completeness.budget import (
    LIVE_TRAFFIC_RESERVE,
    MONTHLY_ALLOWANCE,
    calls_this_month,
    month_start,
    remaining_for_backfill,
    remaining_for_live,
)
from sales_app.models import ApiCallLedger

AUGUST = datetime(2026, 8, 17, 12, 0, tzinfo=dt_timezone.utc)
JULY = datetime(2026, 7, 30, 12, 0, tzinfo=dt_timezone.utc)


class MonthStartTests(SimpleTestCase):
    def test_is_the_first_of_the_month_at_midnight(self):
        start = month_start(AUGUST)
        self.assertEqual((start.year, start.month, start.day), (2026, 8, 1))
        self.assertEqual((start.hour, start.minute, start.second), (0, 0, 0))


class CallsThisMonthTests(TestCase):
    def make(self, when, endpoint="PropertyDetail"):
        ApiCallLedger.objects.create(
            called_at=when, endpoint=endpoint, caller="page_view"
        )

    def test_counts_calls_inside_the_month(self):
        self.make(AUGUST)
        self.make(AUGUST)
        self.assertEqual(calls_this_month(AUGUST), 2)

    def test_ignores_last_month(self):
        self.make(JULY)
        self.assertEqual(calls_this_month(AUGUST), 0)

    def test_counts_page_views_and_backfill_alike(self):
        """Both come out of the same allowance."""
        self.make(AUGUST)
        ApiCallLedger.objects.create(
            called_at=AUGUST, endpoint="PropertyDetail", caller="backfill"
        )
        self.assertEqual(calls_this_month(AUGUST), 2)

    def test_ignores_a_different_endpoint(self):
        self.make(AUGUST, endpoint="SomethingElse")
        self.assertEqual(calls_this_month(AUGUST), 0)


class RemainingForBackfillTests(TestCase):
    def test_a_fresh_month_leaves_allowance_minus_reserve(self):
        self.assertEqual(
            remaining_for_backfill(AUGUST), MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE
        )

    def test_spend_reduces_what_is_left(self):
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(
                    called_at=AUGUST, endpoint="PropertyDetail", caller="backfill"
                )
                for _ in range(1000)
            ]
        )
        self.assertEqual(
            remaining_for_backfill(AUGUST),
            MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE - 1000,
        )

    def test_never_goes_negative(self):
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(
                    called_at=AUGUST, endpoint="PropertyDetail", caller="backfill"
                )
                for _ in range(MONTHLY_ALLOWANCE + 10)
            ]
        )
        self.assertEqual(remaining_for_backfill(AUGUST), 0)

    def test_the_reserve_is_protected(self):
        """With only the reserve left, a backfill gets nothing."""
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(
                    called_at=AUGUST, endpoint="PropertyDetail", caller="page_view"
                )
                for _ in range(MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE)
            ]
        )
        self.assertEqual(remaining_for_backfill(AUGUST), 0)


class RemainingForLiveTests(TestCase):
    """Rep page views may spend the reserve; a backfill may not."""

    def setUp(self):
        self.now = timezone.now().replace(day=15, hour=12)

    def _record(self, count):
        # bulk_create rather than the individual .create() loop the plan
        # sketches: at up to 30,050 rows, one-at-a-time creation is slow
        # enough to make the test suite unpleasant. The arithmetic under
        # test is unaffected by how the rows got there.
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(
                    called_at=self.now - timezone.timedelta(hours=1),
                    endpoint="PropertyDetail",
                    caller=ApiCallLedger.Caller.PAGE_VIEW,
                )
                for _ in range(count)
            ]
        )

    def test_an_unused_month_offers_the_whole_allowance(self):
        self.assertEqual(remaining_for_live(self.now), MONTHLY_ALLOWANCE)

    def test_live_traffic_may_use_the_reserve_a_backfill_may_not(self):
        self._record(MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE)
        self.assertEqual(remaining_for_backfill(self.now), 0)
        self.assertEqual(remaining_for_live(self.now), LIVE_TRAFFIC_RESERVE)

    def test_it_never_goes_negative(self):
        self._record(MONTHLY_ALLOWANCE + 50)
        self.assertEqual(remaining_for_live(self.now), 0)
