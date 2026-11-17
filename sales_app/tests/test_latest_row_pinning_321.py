"""EXSTNGIMPL-321 PR1: a filter reads the client's CURRENT financial_status row.

`financial_status` is not unique per client -- 3,271 of them have more than one
row. The Type filter joins the relation and matches if ANY row carries the
level, so a client whose level changed years ago still qualifies under their old
product. `.distinct()` hides the duplicate rows that join produces, which is why
the defect reads as "wrong clients" rather than "repeated clients".

That is survivable for one filter. PR2 puts ~30 filters on this table, and two
filters matching on any two DIFFERENT rows of the same client is not a thing a
rep can be asked to reason about. So the join is pinned to one row -- the same
row the client's own page shows, via `latest_financial_status` -- and
`.distinct()` comes out.

WHICH row is "latest" is not obvious: there are three disagreeing rules in the
tree (see the design doc). `latest_fs_id_subquery` deliberately matches
`completeness.selection._recency_key`, because the criterion that matters is
that a rep who filters Type = FHA and opens a result sees an FHA client.
`created_at` is a DateField, so that rule is: created_at DESC with NULLs last,
then financial_status_id DESC.
"""

from datetime import date
from decimal import Decimal

from django.test import RequestFactory, TestCase

from sales_app.completeness.selection import latest_financial_status
from django.contrib.auth.models import AnonymousUser

from sales_app.models import FinancialStatus, Users
from sales_app.utils.dedupe import live_users
from sales_app.views import _apply_filters_to_queryset


def _make_user(user_id, **extra):
    fields = {
        "user_id": user_id,
        "first_name": "Pin",
        "last_name": f"User{user_id}",
        "address": "1 Test St",
        "zip_code": "92101",
        "city": "San Diego",
        "state": "CA",
        "email": f"pin{user_id}@example.com",
        "phone_number": "6195550100",
    }
    fields.update(extra)
    return Users.objects.create(**fields)


def _make_row(user_id, created_at, level, **extra):
    fields = {
        "user_id": user_id,
        "created_at": created_at,
        "level": level,
        "new_term_with_goodloan": 180,
        "home_market_value": Decimal("300000.00"),
        "purchase_price": Decimal("300000.00"),
    }
    fields.update(extra)
    return FinancialStatus.objects.create(**fields)


class LevelFilterReadsTheCurrentRowTests(TestCase):
    """The behaviour change. A level carried only by a superseded row must not
    qualify a client, and the level on their current row must."""

    def setUp(self):
        _make_user(9301)
        # The client WAS level 3 (FHA) and IS now level 1 (cash-out).
        self.old_row = _make_row(9301, date(2024, 5, 1), level=3)
        self.new_row = _make_row(9301, date(2026, 5, 1), level=1)

    def _ids_for_level(self, level):
        """Through the real view seam. EXSTNGIMPL-321 moved `level` into the
        client_filters registry, so the filter now arrives as a GET parameter --
        the parameter name is unchanged, and the toolbar's Type dropdown writes
        exactly this."""
        request = RequestFactory().get("/", {"level": str(level)})
        request.user = AnonymousUser()
        qs = _apply_filters_to_queryset(live_users(), request)
        return set(qs.values_list("user_id", flat=True))

    def test_a_level_only_an_older_row_carries_does_not_match(self):
        self.assertNotIn(9301, self._ids_for_level(3))

    def test_the_current_rows_level_matches(self):
        self.assertIn(9301, self._ids_for_level(1))

    def test_the_client_appears_once_without_distinct(self):
        request = RequestFactory().get("/", {"level": "1"})
        request.user = AnonymousUser()
        qs = _apply_filters_to_queryset(live_users(), request)
        ids = list(qs.values_list("user_id", flat=True))
        self.assertEqual(ids.count(9301), 1)


class LatestRowSubqueryMatchesTheClientPageTests(TestCase):
    """`latest_fs_id_subquery` must pick the same row `latest_financial_status`
    does, or the drawer disagrees with the file a rep opens. Both tiebreaks are
    covered because the existing sort subqueries get the second one backwards.
    """

    def _pinned_id(self, user_id):
        from sales_app.views import latest_fs_id_subquery

        return (
            Users.objects.filter(pk=user_id)
            .annotate(_latest=latest_fs_id_subquery())
            .values_list("_latest", flat=True)[0]
        )

    def test_newer_date_wins_over_a_higher_id(self):
        _make_user(9302)
        newer_lower_id = _make_row(9302, date(2026, 1, 22), level=1)
        older_higher_id = _make_row(9302, date(2025, 7, 29), level=3)
        self.assertGreater(
            older_higher_id.financial_status_id, newer_lower_id.financial_status_id
        )

        user = Users.objects.get(pk=9302)
        self.assertEqual(
            self._pinned_id(9302),
            latest_financial_status(user).financial_status_id,
        )
        self.assertEqual(self._pinned_id(9302), newer_lower_id.financial_status_id)

    def test_identical_dates_break_to_the_highest_id(self):
        """The tiebreak the existing sort subqueries get backwards: they order
        by `financial_status_id` ascending, so an exact tie there selects the
        LOWEST id while the client page selects the highest."""
        _make_user(9303)
        same_day = date(2026, 3, 3)
        first = _make_row(9303, same_day, level=3)
        second = _make_row(9303, same_day, level=1)
        self.assertGreater(second.financial_status_id, first.financial_status_id)

        user = Users.objects.get(pk=9303)
        self.assertEqual(
            self._pinned_id(9303),
            latest_financial_status(user).financial_status_id,
        )
        self.assertEqual(self._pinned_id(9303), second.financial_status_id)

    # A NULL `created_at` is deliberately NOT tested. `financial_status.created_at`
    # is NOT NULL in isa_test_db, so the row cannot be inserted to assert against
    # -- an attempt raises IntegrityError rather than exercising the ordering.
    #
    # The subquery still orders `nulls_last`, because `_recency_key` maps a NULL
    # to `date.min` (a NULL loses) while Postgres sorts NULLs FIRST on a DESC
    # order (a NULL would win). That default is the wrong one, and the tables
    # here are `managed = False` and known to drift between prod and test, so
    # relying on the constraint existing in prod is not a thing worth doing for
    # the sake of one ORDER BY clause. It is untested defence, named as such.
