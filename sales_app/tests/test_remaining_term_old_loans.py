"""ISA-06: a loan more than 30 years old must not take the client's pages down.

``calculate_the_remaining_term`` raised ``ValueError`` whenever more than 360
months had passed since the loan date, whatever the loan's real term.
``UserFinancialStatus`` calls it with no try/except, and so do the profile,
book and letter views that construct the engine, so every such client got a
500. A 40-year loan was refused at year 31 while it still had nine to run.

Now a loan past its term has 0 months left, and a loan date in the future (or
an unknown one) gives None. The book's payoff timeline divided by the years
left, so it is guarded for both.

Real ORM against the test database for the page-level tests -- FinancialStatus
is managed=False but the table exists there (see test_profile_row_selection).
"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from sales_app.models import FinancialStatus, Users
from sales_app.services import (
    calculate_the_remaining_term,
    date_difference_in_months,
)
from sales_app.utils.pdf_utils import prepare_book_context
from sales_app.views import get_user_financial_data, get_user_financial_data_for_book

# The ticket's reference date: 1995-06, measured from 2026-10-16.
TICKET_TODAY = datetime(2026, 10, 16)


def _months_since(date_str):
    with patch("sales_app.services.datetime") as mock_datetime:
        mock_datetime.today.return_value = TICKET_TODAY
        mock_datetime.strptime = datetime.strptime
        return date_difference_in_months(date_str)


class TestRemainingTerm(SimpleTestCase):
    def test_a_loan_from_1995_is_past_a_30_year_term(self):
        """1995-06 to 2026-10 is 376 months: a 360-month loan has 0 left."""
        elapsed = _months_since("19950615")
        self.assertEqual(elapsed, 376)
        self.assertEqual(calculate_the_remaining_term(elapsed, 360), 0)

    def test_a_40_year_loan_from_1995_still_has_104_months(self):
        """480 - 376 = 104. This raised: the old check was a fixed 360."""
        elapsed = _months_since("19950615")
        self.assertEqual(calculate_the_remaining_term(elapsed, 480), 104)

    def test_past_term_never_goes_negative(self):
        for elapsed in (361, 400, 600, 1200):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(calculate_the_remaining_term(elapsed, 360), 0)

    def test_exactly_at_term_is_zero(self):
        self.assertEqual(calculate_the_remaining_term(360, 360), 0)

    def test_a_normal_loan_is_unchanged(self):
        self.assertEqual(calculate_the_remaining_term(12), 348)
        self.assertEqual(calculate_the_remaining_term(0, 360), 360)
        self.assertEqual(calculate_the_remaining_term(100, 180), 80)

    def test_a_future_loan_date_is_none_not_an_error(self):
        """A negative elapsed count is a date in the future: unknown, not a crash."""
        self.assertIsNone(calculate_the_remaining_term(-1, 360))
        self.assertIsNone(calculate_the_remaining_term(-24, 360))

    def test_a_future_date_string_gives_none_end_to_end(self):
        elapsed = _months_since("20300101")
        self.assertIsNone(elapsed)
        self.assertIsNone(calculate_the_remaining_term(elapsed, 360))

    def test_unknown_stays_none(self):
        self.assertIsNone(calculate_the_remaining_term(None, 360))

    def test_an_unknown_term_still_defaults_to_30_years(self):
        self.assertEqual(calculate_the_remaining_term(12, None), 348)
        self.assertEqual(calculate_the_remaining_term(400, None), 0)


def _years_ago(years, today=None):
    today = today or date.today()
    return today.replace(year=today.year - years, day=1).strftime("%Y%m%d")


class OldLoanClientPagesTests(TestCase):
    """A client whose loan date is 31 years old loads their profile and book."""

    UID = 9601

    def _client(self, uid, original_loan_date, term):
        Users.objects.create(
            user_id=uid,
            first_name="Test",
            last_name=f"User{uid}",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email=f"test{uid}@example.com",
            phone_number="6195550101",
        )
        FinancialStatus.objects.create(
            user_id=uid,
            created_at=date(2026, 10, 1),
            new_term_with_goodloan=360,
            level=1,
            home_market_value=Decimal("400000.00"),
            purchase_price=Decimal("150000.00"),
            original_loan_amount=Decimal("120000.00"),
            mortgage_overall_balance=Decimal("15000.00"),
            mortgage_highest_balance=Decimal("15000.00"),
            mortgage_current_rate=Decimal("7.25"),
            mortgage_monthly_payment=Decimal("950.00"),
            mortgage_term_length=term,
            original_loan_date=original_loan_date,
            # The book needs one (CALC-09 input gate); bought when the loan was made.
            purchase_date=_years_ago(31),
            resolving_debt=Decimal("12000.00"),
            resolving_debt_monthly_payment=Decimal("360.00"),
        )

    def _remaining_term(self, uid):
        data = get_user_financial_data(uid)
        return data["calculated_data"]["calculatedData"]["remainingTermCurrentMortgage"]

    def test_profile_loads_for_a_31_year_old_loan(self):
        self._client(self.UID, _years_ago(31), 360)
        self.assertEqual(self._remaining_term(self.UID), 0)

    def test_profile_loads_for_a_31_year_old_40_year_loan(self):
        self._client(self.UID, _years_ago(31), 480)
        # The 1st of this month, 31 years back: exactly 372 months elapsed.
        self.assertEqual(self._remaining_term(self.UID), 480 - 372)

    def test_book_context_builds_for_a_31_year_old_loan(self):
        """The book's payoff timeline divided by the years left -- none left here."""
        self._client(self.UID, _years_ago(31), 360)
        context = prepare_book_context(
            self.UID, get_user_financial_data_for_book, for_pdf_book=True
        )
        self.assertEqual(context["payoff_year"], context["current_year"])
        # main: with no span left the pointer sits at the end of the timeline
        self.assertEqual(context["percent_year"], 100)
        self.assertEqual(context["tick_years_with_positions"], [])

    def test_profile_and_book_load_for_a_future_loan_date(self):
        future = date.today().replace(year=date.today().year + 2).strftime("%Y%m%d")
        self._client(self.UID, future, 360)
        self.assertIsNone(self._remaining_term(self.UID))
        context = prepare_book_context(
            self.UID, get_user_financial_data_for_book, for_pdf_book=True
        )
        # main: with no span left the pointer sits at the end of the timeline
        self.assertEqual(context["percent_year"], 100)
