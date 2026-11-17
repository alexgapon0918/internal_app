"""The three-state vocabulary the completeness census is built on.

MISSING is absent. SUSPECT is present but not credible -- the class of value
that caused EXSTNGIMPL-315 in the first place (lender 0, rate -1, date "0",
rates stored as a fraction). A boolean is_missing() scores all of those as OK,
which is exactly how they survived a year on the profile.

SimpleTestCase: pure value-in/enum-out, no models, no database.
"""

from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.completeness.status import (
    RATE_MIN,
    Status,
    date_string_status,
    money_status,
    months_status,
    rate_status,
    text_status,
)


class TextStatusTests(SimpleTestCase):
    def test_a_real_name_is_ok(self):
        self.assertEqual(text_status("ROCKET MORTGAGE"), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(text_status(None), Status.MISSING)

    def test_empty_and_whitespace_are_missing(self):
        self.assertEqual(text_status(""), Status.MISSING)
        self.assertEqual(text_status("   "), Status.MISSING)

    def test_zero_string_is_suspect_not_missing(self):
        """The exact symptom jane reported: a 0 where a lender name belongs."""
        self.assertEqual(text_status("0"), Status.SUSPECT)

    def test_placeholder_words_are_suspect(self):
        for value in ("None", "N/A", "null", "-1"):
            with self.subTest(value=value):
                self.assertEqual(text_status(value), Status.SUSPECT)

    def test_near_spellings_of_sentinels_are_suspect(self):
        """Fix 6: Decimal('0') and Decimal('0.00') are the same value."""
        for value in ("0.00", "00", "-1.0", "nan"):
            with self.subTest(value=value):
                self.assertEqual(text_status(value), Status.SUSPECT)


class MoneyStatusTests(SimpleTestCase):
    def test_a_positive_balance_is_ok(self):
        self.assertEqual(money_status(Decimal("254000.00")), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(money_status(None), Status.MISSING)

    def test_negative_is_suspect(self):
        self.assertEqual(money_status(Decimal("-1")), Status.SUSPECT)

    def test_zero_is_suspect_by_default(self):
        self.assertEqual(money_status(Decimal("0")), Status.SUSPECT)

    def test_zero_is_ok_where_zero_is_a_real_answer(self):
        self.assertEqual(money_status(Decimal("0"), zero_is_real=True), Status.OK)

    def test_nan_is_suspect_not_a_raise(self):
        """Fix 1: NaN must not raise InvalidOperation -- it must be SUSPECT."""
        for value in (float("nan"), Decimal("NaN"), "nan"):
            with self.subTest(value=value):
                self.assertEqual(money_status(value), Status.SUSPECT)

    def test_infinity_is_suspect(self):
        for value in (
            float("inf"),
            float("-inf"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
        ):
            with self.subTest(value=value):
                self.assertEqual(money_status(value), Status.SUSPECT)

    def test_empty_string_is_missing_not_suspect(self):
        """Fix 3: an absent value, not a present-and-incredible one."""
        self.assertEqual(money_status(""), Status.MISSING)
        self.assertEqual(money_status("   "), Status.MISSING)

    def test_non_decimal_inputs_still_work(self):
        self.assertEqual(money_status("254000.00"), Status.OK)
        self.assertEqual(money_status(254000.0), Status.OK)
        self.assertEqual(money_status(254000), Status.OK)

    def test_unparseable_string_is_suspect(self):
        self.assertEqual(money_status("abc"), Status.SUSPECT)


class RateStatusTests(SimpleTestCase):
    def test_a_normal_rate_is_ok(self):
        self.assertEqual(rate_status(Decimal("5.75")), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(rate_status(None), Status.MISSING)

    def test_minus_one_sentinel_is_suspect(self):
        self.assertEqual(rate_status(Decimal("-1")), Status.SUSPECT)

    def test_fraction_is_suspect(self):
        """The PR #267 class: 0.03 meaning 3%, stored unconverted."""
        self.assertEqual(rate_status(Decimal("0.03")), Status.SUSPECT)

    def test_absurdly_high_is_suspect(self):
        self.assertEqual(rate_status(Decimal("42")), Status.SUSPECT)

    def test_nan_is_suspect_not_a_raise(self):
        """Fix 1: NaN must not raise InvalidOperation -- it must be SUSPECT."""
        for value in (float("nan"), Decimal("NaN"), "nan"):
            with self.subTest(value=value):
                self.assertEqual(rate_status(value), Status.SUSPECT)

    def test_infinity_is_suspect(self):
        for value in (
            float("inf"),
            float("-inf"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
        ):
            with self.subTest(value=value):
                self.assertEqual(rate_status(value), Status.SUSPECT)

    def test_empty_string_is_missing_not_suspect(self):
        """Fix 3: an absent value, not a present-and-incredible one."""
        self.assertEqual(rate_status(""), Status.MISSING)
        self.assertEqual(rate_status("   "), Status.MISSING)

    def test_non_decimal_inputs_still_work(self):
        self.assertEqual(rate_status("5.75"), Status.OK)
        self.assertEqual(rate_status(5.75), Status.OK)

    def test_boundaries_are_ok(self):
        """A later `<` -> `<=` slip should break these."""
        self.assertEqual(rate_status(Decimal("1")), Status.OK)
        self.assertEqual(rate_status(Decimal("20")), Status.OK)

    def test_sub_one_percent_rates_are_suspect(self):
        """EXSTNGIMPL-160: the floor was 0.5, so these 26 rendered green.

        These are the real surviving values on prod (latest row per user,
        2026-09-17) -- nine clients sit at 0.78. None is a rate anyone was
        charged; the dot has to show that.
        """
        for value in (
            Decimal("0.13"),
            Decimal("0.5"),
            Decimal("0.78"),
            Decimal("0.99"),
        ):
            with self.subTest(value=value):
                self.assertEqual(rate_status(value), Status.SUSPECT)

    def test_zero_is_suspect(self):
        """335 clients store a flat 0 -- impossible, and it was never flagged."""
        self.assertEqual(rate_status(Decimal("0")), Status.SUSPECT)

    def test_the_floor_agrees_with_the_calculation_engine(self):
        """One definition of "believable", not two that can drift apart.

        ``services.resolve_unknown_mortgage_rate`` substitutes a fallback below
        this floor. If the two disagree, a rate is either silently replaced
        while showing a green dot, or flagged while still being used.
        """
        from sales_app.services import MIN_PLAUSIBLE_MORTGAGE_RATE

        self.assertEqual(Decimal(str(MIN_PLAUSIBLE_MORTGAGE_RATE)), RATE_MIN)


class DateStringStatusTests(SimpleTestCase):
    TODAY = date(2026, 8, 17)

    def test_year_month_is_ok(self):
        self.assertEqual(date_string_status("202004", today=self.TODAY), Status.OK)

    def test_year_month_day_is_ok(self):
        self.assertEqual(date_string_status("20200415", today=self.TODAY), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(date_string_status(None, today=self.TODAY), Status.MISSING)

    def test_zero_is_suspect(self):
        """purchase_date renders literally as 0 today."""
        self.assertEqual(date_string_status("0", today=self.TODAY), Status.SUSPECT)

    def test_a_future_date_is_suspect(self):
        self.assertEqual(date_string_status("209912", today=self.TODAY), Status.SUSPECT)

    def test_a_date_before_1950_is_suspect(self):
        self.assertEqual(date_string_status("190001", today=self.TODAY), Status.SUSPECT)

    def test_unparseable_text_is_suspect(self):
        self.assertEqual(date_string_status("soon", today=self.TODAY), Status.SUSPECT)

    def test_non_ascii_digits_are_suspect_not_a_raise(self):
        """Fix 4: str.isdigit() accepts unicode digits that crash int()."""
        self.assertEqual(date_string_status("²" * 6, today=self.TODAY), Status.SUSPECT)
        self.assertEqual(date_string_status("①" * 6, today=self.TODAY), Status.SUSPECT)

    def test_fullwidth_digits_are_suspect(self):
        """Fix 4: fullwidth '202004' must not silently parse as a real date."""
        self.assertEqual(
            date_string_status("２０２００４", today=self.TODAY),
            Status.SUSPECT,
        )

    def test_eight_digit_invalid_day_is_suspect(self):
        """Fix 5: YYYYMMDD must validate DD, not just MM."""
        for value in ("20200231", "20200199", "20200100"):
            with self.subTest(value=value):
                self.assertEqual(
                    date_string_status(value, today=self.TODAY), Status.SUSPECT
                )

    def test_leap_day_is_ok(self):
        self.assertEqual(date_string_status("20200229", today=self.TODAY), Status.OK)

    def test_year_month_without_today_still_works(self):
        """Fix 8: today stays optional -- registry.py calls this without it."""
        self.assertEqual(date_string_status("195001"), Status.OK)


class MonthsStatusTests(SimpleTestCase):
    def test_a_normal_360_month_term_is_ok(self):
        self.assertEqual(months_status(360), Status.OK)

    def test_thirty_is_suspect_not_ok(self):
        """The years-not-months case: a vendor term of 30 (years) mistakenly
        stored as-is reads as a 30-month mortgage, which is not a real term."""
        self.assertEqual(months_status(30), Status.SUSPECT)

    def test_none_is_missing(self):
        self.assertEqual(months_status(None), Status.MISSING)

    def test_empty_string_is_missing(self):
        self.assertEqual(months_status(""), Status.MISSING)
        self.assertEqual(months_status("   "), Status.MISSING)

    def test_unparseable_string_is_suspect(self):
        self.assertEqual(months_status("abc"), Status.SUSPECT)

    def test_nan_is_suspect_not_a_raise(self):
        self.assertEqual(months_status(float("nan")), Status.SUSPECT)

    def test_boundaries_are_ok(self):
        self.assertEqual(months_status(60), Status.OK)
        self.assertEqual(months_status(480), Status.OK)

    def test_just_outside_boundaries_is_suspect(self):
        self.assertEqual(months_status(59), Status.SUSPECT)
        self.assertEqual(months_status(481), Status.SUSPECT)


class StatusStrTests(SimpleTestCase):
    """Fix 2: Status must render its value in string contexts, not `Status.OK`."""

    def test_str_returns_the_value(self):
        self.assertEqual(str(Status.OK), "ok")

    def test_fstring_returns_the_value(self):
        self.assertEqual(f"{Status.MISSING}", "missing")

    def test_equality_to_the_raw_string_still_holds(self):
        self.assertEqual(Status.SUSPECT, "suspect")
