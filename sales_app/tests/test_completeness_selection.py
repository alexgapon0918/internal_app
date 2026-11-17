"""Which financial_status row IS the client.

Owner decision 2026-08-17: the newest one, by ``created_at`` -- matching the
dashboard's own "latest" subquery at ``views.py:1367``/``:1455``. The portal
has been showing the oldest, because `user.financialstatus_set.first()` runs
on an unordered queryset and Django then orders by pk ASC. Confirmed live on
user 97513 (STARR HARRIS), whose displayed row 92817 has a NULL lender while
row 229612 holds "Umc Mortgage".

Two test classes:

- ``LatestFinancialStatusTests`` (SimpleTestCase) uses a stub relation, since
  that's the cheapest way to exercise plain sorting logic and hazards like a
  None created_at or a date/datetime mismatch that the real (managed=False)
  isa_test_db schema won't let you insert (created_at is NOT NULL there --
  see test_household_linking.py).
- ``LatestFinancialStatusRealQuerysetTests`` (TestCase) uses the real ORM
  against isa_test_db. FinancialStatus is managed=False, so Django's test
  runner does not create its table -- but the table already exists in
  isa_test_db, and test_household_linking.py's TestHouseholdModels proves
  real ORM reads/writes against it work fine under TestCase. This class is
  what actually observes the query count, which the stub cannot.

Sorting in Python also matters in production -- callers load users with
prefetch_related, and calling .order_by() on a prefetched relation throws the
cache away and issues a fresh query per user.
"""

from datetime import date, datetime
from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import FinancialStatus, Users


class Row:
    def __init__(self, financial_status_id, created_at=None, lender=None):
        self.financial_status_id = financial_status_id
        self.created_at = created_at
        self.lender = lender


class StubRelation:
    """Stands in for user.financialstatus_set, returning a fixed list."""

    def __init__(self, rows):
        self._rows = rows
        self.all_calls = 0

    def all(self):
        self.all_calls += 1
        return list(self._rows)


class StubUser:
    def __init__(self, rows):
        self.financialstatus_set = StubRelation(rows)


class LatestFinancialStatusTests(SimpleTestCase):
    def test_returns_the_newest_created_at_row(self):
        user = StubUser(
            [
                Row(92817, created_at=date(2026, 1, 1), lender=None),
                Row(229612, created_at=date(2026, 6, 1), lender="Umc Mortgage"),
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 229612)

    def test_highest_id_does_not_win_when_it_is_not_newest(self):
        """The exact 37-client production scenario: id and created_at disagree."""
        user = StubUser(
            [
                Row(999999, created_at=date(2025, 7, 29)),  # highest id, oldest
                Row(1, created_at=date(2026, 1, 22)),  # lowest id, newest
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 1)

    def test_order_of_the_underlying_rows_does_not_matter(self):
        user = StubUser(
            [
                Row(229612, created_at=date(2026, 6, 1)),
                Row(92817, created_at=date(2026, 1, 1)),
                Row(150000, created_at=date(2026, 3, 1)),
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 229612)

    def test_single_row_is_returned(self):
        user = StubUser([Row(5, created_at=date(2026, 1, 1))])
        self.assertEqual(latest_financial_status(user).financial_status_id, 5)

    def test_no_rows_returns_none(self):
        self.assertIsNone(latest_financial_status(StubUser([])))

    def test_null_created_at_sorts_last_and_does_not_raise(self):
        user = StubUser(
            [
                Row(1, created_at=None),
                Row(2, created_at=date(2026, 1, 1)),
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 2)

    def test_datetime_and_date_created_at_do_not_raise(self):
        user = StubUser(
            [
                Row(1, created_at=datetime(2026, 1, 1, 9, 30)),
                Row(2, created_at=date(2026, 1, 2)),
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 2)

    def test_same_day_tie_breaks_on_highest_id(self):
        user = StubUser(
            [
                Row(101, created_at=date(2026, 1, 1)),
                Row(205, created_at=date(2026, 1, 1)),
                Row(50, created_at=date(2026, 1, 1)),
            ]
        )
        self.assertEqual(latest_financial_status(user).financial_status_id, 205)

    def test_relation_is_read_once(self):
        """.all() is called exactly once -- this is a call-count assertion on a
        stub, not a real query count. It checks that latest_financial_status
        does not re-read user.financialstatus_set (e.g. once to check
        emptiness and again to sort), which would double the amount of work
        done per user during a 225k-row census even before considering actual
        SQL. The real query-count assertions live in
        LatestFinancialStatusRealQuerysetTests below.
        """
        user = StubUser(
            [Row(1, created_at=date(2026, 1, 1)), Row(2, created_at=date(2026, 1, 2))]
        )
        latest_financial_status(user)
        self.assertEqual(user.financialstatus_set.all_calls, 1)


def _make_user_with_rows(user_id, rows):
    """Seed one Users row plus the given FinancialStatus rows.

    Mirrors make_client() in test_household_linking.py: created_at,
    new_term_with_goodloan, and level are all NOT NULL at the DB level with
    no default in isa_test_db, so every row supplies them explicitly.
    ``rows`` is a list of ``created_at`` values, one per FinancialStatus row
    to create; financial_status_id is an AutoField and not settable, so the
    created rows (with their assigned ids) are returned for the caller to
    inspect.
    """
    Users.objects.create(
        user_id=user_id,
        first_name="Test",
        last_name=f"User{user_id}",
        address="1 Test St",
        zip_code="92101",
        city="San Diego",
        state="CA",
        email=f"test{user_id}@example.com",
        phone_number="6195550100",
    )
    created = []
    for created_at in rows:
        created.append(
            FinancialStatus.objects.create(
                user_id=user_id,
                created_at=created_at,
                new_term_with_goodloan=180,
                level=1,
                home_market_value=Decimal("300000.00"),
                purchase_price=Decimal("300000.00"),
            )
        )
    return created


class LatestFinancialStatusRealQuerysetTests(TestCase):
    """Real ORM against isa_test_db -- see module docstring for why this works
    despite FinancialStatus being managed=False.
    """

    def test_newest_created_at_wins_even_when_it_is_not_the_highest_id(self):
        """The exact 37-client production scenario (e.g. user 142793): the
        row created FIRST (lower financial_status_id) has the NEWER
        created_at, and the row created SECOND (higher id) has the OLDER
        created_at. This is the most important assertion in this module --
        it is exactly what fails under a max(id) rule.
        """
        Users.objects.create(
            user_id=9101,
            first_name="Test",
            last_name="User9101",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9101@example.com",
            phone_number="6195550100",
        )
        newer_but_lower_id = FinancialStatus.objects.create(
            user_id=9101,
            created_at=date(2026, 1, 22),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )
        older_but_higher_id = FinancialStatus.objects.create(
            user_id=9101,
            created_at=date(2025, 7, 29),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )
        self.assertGreater(
            older_but_higher_id.financial_status_id,
            newer_but_lower_id.financial_status_id,
        )

        user = Users.objects.get(user_id=9101)
        result = latest_financial_status(user)

        self.assertEqual(
            result.financial_status_id, newer_but_lower_id.financial_status_id
        )

    def test_relation_read_once_when_prefetched(self):
        _make_user_with_rows(9102, [date(2026, 1, 1), date(2026, 2, 1)])
        user = Users.objects.prefetch_related("financialstatus_set").get(user_id=9102)
        with self.assertNumQueries(0):
            latest_financial_status(user)

    def test_relation_costs_one_query_when_not_prefetched(self):
        _make_user_with_rows(9103, [date(2026, 1, 1), date(2026, 2, 1)])
        user = Users.objects.get(user_id=9103)
        with self.assertNumQueries(1):
            latest_financial_status(user)

    def test_same_day_tie_breaks_on_highest_id(self):
        rows = _make_user_with_rows(9104, [date(2026, 1, 1), date(2026, 1, 1)])
        user = Users.objects.get(user_id=9104)
        expected_id = max(row.financial_status_id for row in rows)
        result = latest_financial_status(user)
        self.assertEqual(result.financial_status_id, expected_id)
