"""
EXSTNGIMPL-315: the ``-1`` "rate not available" sentinel in
``financial_status.mortgage_current_rate``.

Background
----------
From January 2026 the vendor began writing ``-1`` where earlier files left the
cell blank, and the ingest stores it verbatim. 8,043 rows carry it. The portal
rendered it as ``-1.00%``, and because the rate feeds seven calculation sites --
including ``calculate_payment_without_escrow``, which recomputes the *current*
mortgage payment whenever the original amount and term are both present -- it
also inflated the headline savings figure reps quote.

The owner's rule (2026-08-13): where the rate is unknown, assume the client
took their loan at the prevailing rate of its era.

* originated **Apr 2020 - Feb 2022** (inclusive) -> **2.25%**
* everything else, including loans with no usable date -> **5.75%**

Scope is the ``-1`` sentinel only. A stored ``0`` (336 rows) and the fraction
class (10,845 rows written as 0.03 for 3%) are separate defects and are
deliberately left untouched here.

``original_loan_date`` is a CharField, so these tests pin every shape actually
seen in the column -- 8 digits, a float-style ``.0`` tail, and the ``0`` that
``combined_data_list`` substitutes for a NULL before the engine ever sees it.
"""

from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales_app.management.commands.backfill_unknown_mortgage_rate import (
    rate_updates_for,
)
from sales_app.services import (
    UNKNOWN_RATE_FALLBACK_DEFAULT,
    UNKNOWN_RATE_FALLBACK_LOW_ERA,
    UNKNOWN_RATE_SENTINEL,
    resolve_unknown_mortgage_rate,
)
from sales_app.tests.test_services import (
    _level2_combined_data_list,
    _mock_user_financial_status_db_dependencies,
)


class ResolveUnknownMortgageRateTests(SimpleTestCase):
    """The rule itself, as a pure function."""

    def test_a_real_rate_is_returned_untouched(self):
        self.assertEqual(resolve_unknown_mortgage_rate(3.73, "20180115"), 3.73)

    def test_sentinel_inside_the_low_rate_era_becomes_2_25(self):
        self.assertEqual(
            resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, "20210415"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )

    def test_era_boundaries_are_inclusive_at_both_ends(self):
        for date in ("20200401", "20200430", "20220201", "20220228"):
            with self.subTest(date=date):
                self.assertEqual(
                    resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, date),
                    UNKNOWN_RATE_FALLBACK_LOW_ERA,
                )

    def test_the_month_either_side_of_the_era_gets_the_default(self):
        for date in ("20200331", "20220301"):
            with self.subTest(date=date):
                self.assertEqual(
                    resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, date),
                    UNKNOWN_RATE_FALLBACK_DEFAULT,
                )

    def test_sentinel_outside_the_era_becomes_5_75(self):
        self.assertEqual(
            resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, "20240122"),
            UNKNOWN_RATE_FALLBACK_DEFAULT,
        )

    def test_float_style_date_from_the_database_is_understood(self):
        """The column holds values like '20210415.0'; the era must still key off it."""
        self.assertEqual(
            resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, "20210415.0"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )

    def test_hyphenated_date_is_understood(self):
        """services.py normalises the same value to YYYY-MM-DD before display."""
        self.assertEqual(
            resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, "2021-04-15"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )

    def test_no_usable_date_falls_back_to_the_default_rate(self):
        """3,653 of the 8,043 rows have no date at all -- they are not left as -1."""
        for missing in (None, "", 0, "0", "not a date", "2021"):
            with self.subTest(value=missing):
                self.assertEqual(
                    resolve_unknown_mortgage_rate(UNKNOWN_RATE_SENTINEL, missing),
                    UNKNOWN_RATE_FALLBACK_DEFAULT,
                )

    def test_decimal_input_is_accepted(self):
        """The DB column is numeric(15,2), so the backfill hands over Decimals."""
        self.assertEqual(
            resolve_unknown_mortgage_rate(Decimal("-1.00"), "20210415"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )
        self.assertEqual(
            resolve_unknown_mortgage_rate(Decimal("3.73"), "20210415"), Decimal("3.73")
        )


class ImplausibleMortgageRateTests(SimpleTestCase):
    """EXSTNGIMPL-160: 0, NULL and sub-1% rates are unknown rates too.

    The -1 work in EXSTNGIMPL-315 deliberately left these alone as "a separate
    defect", on the understanding that something else guarded them. Nothing
    did. Measured on prod 2026-09-17, latest row per user: 335 clients stored
    at 0, 26 between 0 and 1, one NULL.

    A 0 rate does not read as "unknown" downstream -- it reads as "this client
    pays no mortgage interest", which zeroes their *current* tax deduction and
    inflates the savings delta we quote them. So the same era fallback that
    covers -1 has to cover these.

    The floor is 1.0%: no US mortgage in this book was written below it, and
    the fraction class (0.78 and friends) sits underneath it.
    """

    def test_a_stored_zero_is_treated_as_unknown(self):
        self.assertEqual(
            resolve_unknown_mortgage_rate(0, "20210415"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )

    def test_a_null_rate_is_treated_as_unknown(self):
        self.assertEqual(
            resolve_unknown_mortgage_rate(None, "20240122"),
            UNKNOWN_RATE_FALLBACK_DEFAULT,
        )

    def test_a_sub_one_percent_rate_is_treated_as_unknown(self):
        """The fraction leftovers: 0.13 .. 0.99, nine of them at 0.78."""
        for rate in (Decimal("0.13"), Decimal("0.78"), Decimal("0.99"), 0.5):
            with self.subTest(rate=rate):
                self.assertEqual(
                    resolve_unknown_mortgage_rate(rate, "20240122"),
                    UNKNOWN_RATE_FALLBACK_DEFAULT,
                )

    def test_exactly_one_percent_is_plausible_and_kept(self):
        """The floor is inclusive -- 1.00% is a real rate, not a defect."""
        self.assertEqual(
            resolve_unknown_mortgage_rate(Decimal("1.00"), "20210415"),
            Decimal("1.00"),
        )

    def test_a_zero_rate_with_no_usable_date_still_gets_the_default(self):
        self.assertEqual(
            resolve_unknown_mortgage_rate(0, None),
            UNKNOWN_RATE_FALLBACK_DEFAULT,
        )

    def test_a_low_rate_era_zero_gets_the_era_rate_not_the_default(self):
        """The date still decides which fallback applies -- 0 is not special."""
        self.assertEqual(
            resolve_unknown_mortgage_rate(Decimal("0.00"), "20200401"),
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )


class RateUpdatesForTests(SimpleTestCase):
    """What the backfill command decides to write, without touching a database."""

    def test_only_sentinel_rows_are_scheduled_for_update(self):
        rows = [
            (1, Decimal("-1.00"), "20210415"),
            (2, Decimal("3.73"), "20210415"),
            (3, Decimal("0.00"), "20210415"),
            (4, None, "20210415"),
        ]
        self.assertEqual([fs_id for fs_id, _ in rate_updates_for(rows)], [1])

    def test_each_row_carries_the_rate_its_era_earns(self):
        rows = [
            (10, Decimal("-1.00"), "20210415"),
            (11, Decimal("-1.00"), "20240122"),
            (12, Decimal("-1.00"), None),
        ]
        self.assertEqual(
            rate_updates_for(rows),
            [
                (10, UNKNOWN_RATE_FALLBACK_LOW_ERA),
                (11, UNKNOWN_RATE_FALLBACK_DEFAULT),
                (12, UNKNOWN_RATE_FALLBACK_DEFAULT),
            ],
        )

    def test_no_sentinel_rows_means_nothing_to_write(self):
        self.assertEqual(rate_updates_for([(1, Decimal("6.50"), "20240122")]), [])


class EngineResolvesTheSentinelTests(TestCase):
    """The engine must never hand a -1 downstream, whatever the column holds.

    This is the half that survives the next ingest: the vendor keeps writing -1,
    so the backfilled column will fill up again and the guard has to hold.
    """

    def _financial_data(self, rate, loan_date):
        from sales_app.services import UserFinancialStatus

        data = _level2_combined_data_list()
        data[29] = loan_date  # original_loan_date
        data[31] = rate  # mortgage_current_rate
        with _mock_user_financial_status_db_dependencies():
            return UserFinancialStatus(data).financial_data

    def test_sentinel_in_the_low_rate_era_is_exported_as_2_25(self):
        self.assertEqual(
            self._financial_data(-1, "20210415")["mortgageCurrentRate"],
            UNKNOWN_RATE_FALLBACK_LOW_ERA,
        )

    def test_sentinel_outside_the_era_is_exported_as_5_75(self):
        self.assertEqual(
            self._financial_data(-1, "20180115")["mortgageCurrentRate"],
            UNKNOWN_RATE_FALLBACK_DEFAULT,
        )

    def test_sentinel_with_a_null_date_is_exported_as_5_75(self):
        """combined_data_list turns a NULL date into the integer 0 before we see it."""
        self.assertEqual(
            self._financial_data(-1, 0)["mortgageCurrentRate"],
            UNKNOWN_RATE_FALLBACK_DEFAULT,
        )

    def test_a_real_rate_still_passes_straight_through(self):
        self.assertEqual(
            self._financial_data(2.80, "20180115")["mortgageCurrentRate"], 2.80
        )


class TaxSavingsUsesTheResolvedRateTests(TestCase):
    """EXSTNGIMPL-160: the tax-savings call read the rate column raw.

    ``mortgageCurrentRate`` was resolved for export, but
    ``current_monthly_tax_savings`` indexed ``data[31]`` directly, so every
    other site saw the sanitised rate and this one saw the 0. That is the site
    that reaches the client: it feeds monthly_tax_savings_delta ->
    monthly_savings_with_taxes -> extra_payment -> the quoted payoff term.

    Measured on prod 2026-09-17 before the fix: across the 91 zero-rate clients
    carrying a positive cached quote, the artifact was worth more than a
    quarter of the whole quoted number for 37 of them.
    """

    def _status(self, rate, loan_date):
        from sales_app.services import UserFinancialStatus

        data = _level2_combined_data_list()
        data[29] = loan_date
        data[31] = rate
        with _mock_user_financial_status_db_dependencies():
            return UserFinancialStatus(data)

    def test_a_zero_rate_is_taxed_as_if_it_were_the_fallback(self):
        """A 0 must produce the same tax savings as an explicit 5.75 would."""
        self.assertEqual(
            self._status(0, "20180115").current_monthly_tax_savings,
            self._status(UNKNOWN_RATE_FALLBACK_DEFAULT, "20180115")
            .current_monthly_tax_savings,
        )

    def test_a_zero_rate_in_the_low_era_uses_the_era_rate(self):
        """The loan date still picks the fallback here, exactly as on export."""
        self.assertEqual(
            self._status(0, "20210415").current_monthly_tax_savings,
            self._status(UNKNOWN_RATE_FALLBACK_LOW_ERA, "20210415")
            .current_monthly_tax_savings,
        )

    def test_the_sentinel_no_longer_reaches_the_tax_calculation(self):
        """The vendor refills -1 on every ingest, so this is the armed case."""
        self.assertEqual(
            self._status(UNKNOWN_RATE_SENTINEL, "20180115").current_monthly_tax_savings,
            self._status(UNKNOWN_RATE_FALLBACK_DEFAULT, "20180115")
            .current_monthly_tax_savings,
        )

    def test_a_believable_rate_is_still_taxed_on_its_own_value(self):
        self.assertNotEqual(
            self._status(3.25, "20180115").current_monthly_tax_savings,
            self._status(UNKNOWN_RATE_FALLBACK_DEFAULT, "20180115")
            .current_monthly_tax_savings,
        )
