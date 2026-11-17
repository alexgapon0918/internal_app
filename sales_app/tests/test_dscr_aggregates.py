"""EXSTNGIMPL-299: the DSCR portfolio, debt-split and coverage aggregates.

The rule every test here pins is the one the whole DSCR slice turns on:
ABSENT IS NOT ZERO. Rent is rep-entered from the lease; per-property taxes,
insurance and HOA dues are too, and Zaur's EXSTNGIMPL-313 close-out lists them
as an outstanding gap. A missing input that lands as 0 does not produce a
cautious DSCR -- it produces a confident one that is wrong in the borrower's
favour, on the number the loan approval turns on.

The second rule is the split: entity-held debt is counted in the Business panel
and NOWHERE in the consumer aggregates. That one is pinned in
test_dscr_debt_editing.py, where the FinancialStatus write actually happens.
"""

from decimal import Decimal

from django.test import TestCase

from sales_app import dscr
from sales_app.models import PropertyEntry, SoftPullEntry, Users


class DscrFixtureBase(TestCase):
    def setUp(self):
        self.lead = Users.objects.create(
            first_name="Marcus",
            last_name="Bennett",
            email="marcus-dscr@example.com",
            phone_number="1234567890",
            address="88 Lakeview Dr, Columbus, OH 43221",
        )
        self.uid = self.lead.user_id

    def add_property(self, address, **kwargs):
        kwargs.setdefault("is_primary", False)
        return PropertyEntry.objects.create(
            user_id=self.uid,
            address=address,
            address_normalized=address.upper(),
            **kwargs,
        )

    def add_debt(self, category, balance, payment, **kwargs):
        return SoftPullEntry.objects.create(
            user_id=self.uid,
            category=category,
            balance_amount=Decimal(str(balance)),
            payment_amount=Decimal(str(payment)),
            **kwargs,
        )


class TestPortfolio(DscrFixtureBase):
    def test_no_properties_returns_none_not_an_empty_portfolio(self):
        """None is "nothing on file", which for a DSCR client is a data gap.

        An empty dict of zeros would render as a client who owns nothing, which
        is a claim we have no basis for.
        """
        self.assertIsNone(dscr.portfolio(self.uid))

    def test_primary_residence_is_separated_from_the_doors(self):
        self.add_property("1 Home St", is_primary=True)
        self.add_property("2 Rental Ave")
        self.add_property("3 Rental Ave")

        book = dscr.portfolio(self.uid)
        self.assertEqual(book["door_count"], 2)
        self.assertTrue(book["primary"]["is_primary"])
        self.assertEqual(book["primary"]["address"], "1 Home St")

    def test_available_equity_is_capped_at_80_percent_ltv_not_vendor_equity(self):
        """What a borrower can DRAW, not what the county says they hold.

        A property can carry real equity and still offer nothing to take out,
        because the DSCR product stops at 80% LTV.
        """
        self.add_property(
            "2 Rental Ave",
            estimated_value=Decimal("500000"),
            estimated_equity=Decimal("200000"),
            open_loan_balance=Decimal("300000"),
        )
        book = dscr.portfolio(self.uid)
        # 500,000 * 0.8 = 400,000 ceiling, less the 300,000 already owed.
        self.assertEqual(book["doors"][0]["available_equity"], Decimal("100000.0"))
        # The vendor's own equity figure is larger and is NOT what we show.
        self.assertEqual(book["doors"][0]["estimated_equity"], Decimal("200000"))

    def test_available_equity_floors_at_zero_past_the_cap(self):
        self.add_property(
            "2 Rental Ave",
            estimated_value=Decimal("300000"),
            open_loan_balance=Decimal("290000"),
        )
        book = dscr.portfolio(self.uid)
        self.assertEqual(book["doors"][0]["available_equity"], Decimal("0"))

    def test_gross_rent_is_none_when_no_door_has_a_recorded_rent(self):
        self.add_property("2 Rental Ave", estimated_value=Decimal("400000"))
        book = dscr.portfolio(self.uid)
        self.assertIsNone(book["gross_rent"])
        self.assertEqual(len(book["doors_missing_rent"]), 1)

    def test_a_second_primary_is_surfaced_rather_than_silently_dropped(self):
        self.add_property("1 Home St", is_primary=True)
        self.add_property("1b Home St", is_primary=True)
        book = dscr.portfolio(self.uid)
        self.assertEqual(len(book["extra_primaries"]), 1)


class TestDebtSplit(DscrFixtureBase):
    def test_a_business_category_is_business_without_setting_ownership(self):
        """A rep adding an equipment loan should not have to flip a second field.

        Forgetting it would file entity debt as personal, which is the one
        thing the split exists to prevent.
        """
        row = self.add_debt("equipment_loan", 50000, 900)
        self.assertTrue(dscr.is_business_debt(row))

    def test_ownership_makes_an_ordinary_category_business(self):
        """An entity-held credit card sits in `revolving`.

        Nothing but the ownership flag can say so, which is why the predicate
        tests both and not only the category.
        """
        row = self.add_debt(
            "revolving", 12000, 350, ownership=SoftPullEntry.Ownership.BUSINESS
        )
        self.assertTrue(dscr.is_business_debt(row))

    def test_personal_and_business_subtotal_separately(self):
        self.add_debt("revolving", 12000, 350)
        self.add_debt("auto_loan", 28000, 540)
        self.add_debt("business_loc", 75000, 1200)

        split = dscr.debt_split(self.uid)
        self.assertEqual(split["personal"]["balance"], Decimal("40000"))
        self.assertEqual(split["business"]["balance"], Decimal("75000"))
        self.assertEqual(split["total_balance"], Decimal("115000"))
        self.assertEqual(split["total_payment"], Decimal("2090"))

    def test_excluded_rows_are_kept_out_of_totals_but_still_returned(self):
        """Shown, not hidden. A figure that vanished with no trace is how a rep
        re-adds a debt they deliberately took out."""
        self.add_debt("revolving", 12000, 350)
        self.add_debt("collections", 5000, 100, flag_for_including=False)

        split = dscr.debt_split(self.uid)
        self.assertEqual(split["personal"]["balance"], Decimal("12000"))
        self.assertEqual(len(split["excluded"]), 1)

    def test_blended_rate_ignores_rows_with_no_rate_and_says_how_many(self):
        """An unknown rate is not 0%.

        Counting unknowns as zero would drag the blend down in proportion to
        how little we actually know -- the figure would look best when the data
        was worst.
        """
        self.add_debt("revolving", 10000, 300, interest_rate=Decimal("20"))
        self.add_debt("auto_loan", 10000, 400, interest_rate=Decimal("6"))
        self.add_debt("installment", 80000, 900)  # no rate recorded

        split = dscr.debt_split(self.uid)
        self.assertEqual(split["personal"]["weighted_rate"], Decimal("13.000"))
        self.assertEqual(split["personal"]["missing_rate_count"], 1)

    def test_blended_rate_is_none_when_no_row_has_a_rate(self):
        self.add_debt("revolving", 10000, 300)
        split = dscr.debt_split(self.uid)
        self.assertIsNone(split["personal"]["weighted_rate"])


class TestCoverageRatio(DscrFixtureBase):
    def test_no_doors_returns_none_not_a_zero_ratio(self):
        """0.00x would read as catastrophic. Absent reads as absent."""
        self.add_property("1 Home St", is_primary=True)
        self.assertIsNone(dscr.dscr_ratio(self.uid))

    def test_ratio_is_not_computed_without_rent_and_says_why(self):
        self.add_property("2 Rental Ave", open_loan_payment=Decimal("1500"))
        coverage = dscr.dscr_ratio(self.uid)
        self.assertIsNone(coverage["ratio"])
        self.assertIn("rent", coverage["unavailable_reason"].lower())

    def test_pi_basis_when_escrow_is_missing(self):
        """The denominator is P&I alone, so the ratio is FLATTERING.

        The basis label is what lets the page say so. A rep quoting 2.00x off a
        P&I denominator is quoting a number that falls when escrow arrives.
        """
        self.add_property(
            "2 Rental Ave",
            open_loan_payment=Decimal("1500"),
            monthly_rent=Decimal("3000"),
            rent_source="lease",
        )
        coverage = dscr.dscr_ratio(self.uid)
        self.assertEqual(coverage["basis"], "pi")
        self.assertEqual(coverage["ratio"], Decimal("2.00"))

    def test_pitia_basis_only_when_all_three_escrow_figures_are_present(self):
        self.add_property(
            "2 Rental Ave",
            open_loan_payment=Decimal("1500"),
            monthly_taxes=Decimal("400"),
            monthly_insurance=Decimal("100"),
            monthly_hoa=Decimal("0"),
            monthly_rent=Decimal("3000"),
            rent_source="lease",
        )
        coverage = dscr.dscr_ratio(self.uid)
        self.assertEqual(coverage["basis"], "pitia")
        self.assertEqual(coverage["ratio"], Decimal("1.50"))

    def test_partial_escrow_does_not_half_count_into_the_denominator(self):
        """Taxes without insurance is neither P&I nor PITIA.

        Adding it in would produce a denominator nothing downstream could
        describe, and a basis label that lied about the arithmetic.
        """
        self.add_property(
            "2 Rental Ave",
            open_loan_payment=Decimal("1500"),
            monthly_taxes=Decimal("400"),
            monthly_rent=Decimal("3000"),
            rent_source="lease",
        )
        coverage = dscr.dscr_ratio(self.uid)
        self.assertEqual(coverage["basis"], "pi")
        self.assertEqual(coverage["debt_service"], Decimal("1500"))

    def test_free_and_clear_doors_report_undefined_rather_than_dividing_by_zero(self):
        self.add_property(
            "2 Rental Ave",
            open_loan_payment=Decimal("0"),
            monthly_rent=Decimal("3000"),
            rent_source="lease",
        )
        coverage = dscr.dscr_ratio(self.uid)
        self.assertIsNone(coverage["ratio"])
        self.assertIn("free and clear", coverage["unavailable_reason"])


class TestCoverageVerdict(DscrFixtureBase):
    """jane, comment 17308: at least 1.0x, or no ratio at 70% LTV."""

    def verdict(self):
        return dscr.coverage_verdict(
            dscr.dscr_ratio(self.uid), dscr.portfolio(self.uid)
        )

    def add_door(self, address="2 Rental Ave", **kwargs):
        kwargs.setdefault("estimated_value", Decimal("400000"))
        kwargs.setdefault("open_loan_balance", Decimal("200000"))
        kwargs.setdefault("open_loan_payment", Decimal("1500"))
        kwargs.setdefault("rent_source", "lease")
        return self.add_property(address, **kwargs)

    def full_escrow(self):
        return {
            "monthly_taxes": Decimal("300"),
            "monthly_insurance": Decimal("100"),
            "monthly_hoa": Decimal("0"),
        }

    def test_no_doors_has_no_verdict(self):
        self.add_property("1 Home St", is_primary=True)
        self.assertIsNone(self.verdict())

    def test_pitia_coverage_at_exactly_one_qualifies_at_the_80_percent_cap(self):
        """1.0x is the floor, inclusive: 1,900 rent over 1,900 PITIA."""
        self.add_door(monthly_rent=Decimal("1900"), **self.full_escrow())
        v = self.verdict()
        self.assertEqual(v["status"], "qualifies")
        self.assertEqual(v["max_ltv"], Decimal("0.8"))
        # 400,000 * 0.8 - 200,000
        self.assertEqual(v["door_cash_out"], Decimal("120000"))

    def test_a_pi_only_pass_is_provisional(self):
        """Taxes, insurance and dues can only lower the ratio, never raise it."""
        self.add_door(monthly_rent=Decimal("3000"))
        self.assertEqual(self.verdict()["status"], "provisional")

    def test_a_pi_only_miss_is_a_real_miss_not_a_provisional_one(self):
        """Under 1.0x on P&I is under 1.0x on PITIA too, so the low-leverage
        door goes down the no-ratio route rather than waiting on escrow."""
        self.add_door(monthly_rent=Decimal("1000"))
        v = self.verdict()
        self.assertEqual(v["status"], "no_ratio")
        self.assertEqual(v["max_ltv"], Decimal("0.70"))
        # 400,000 * 0.7 - 200,000
        self.assertEqual(v["door_cash_out"], Decimal("80000"))

    def test_short_coverage_at_exactly_70_percent_ltv_takes_the_no_ratio_route(self):
        self.add_door(
            monthly_rent=Decimal("1000"), open_loan_balance=Decimal("280000")
        )
        v = self.verdict()
        self.assertEqual(v["status"], "no_ratio")
        self.assertEqual(v["ltv"], Decimal("0.7000"))
        self.assertEqual(v["door_cash_out"], Decimal("0"))

    def test_short_coverage_over_70_percent_ltv_is_declined_with_no_cash(self):
        self.add_door(
            monthly_rent=Decimal("1000"), open_loan_balance=Decimal("300000")
        )
        v = self.verdict()
        self.assertEqual(v["status"], "declined")
        self.assertIsNone(v["max_ltv"])
        self.assertIsNone(v["door_cash_out"])

    def test_no_rent_recorded_can_still_qualify_without_a_ratio(self):
        """The no-ratio route does not need rent at all."""
        self.add_door()
        v = self.verdict()
        self.assertIsNone(v["ratio"])
        self.assertEqual(v["status"], "no_ratio")

    def test_leverage_is_unknown_when_any_door_lacks_a_value(self):
        """All or nothing. Dropping the unvalued door would report leverage
        for a portfolio the client does not own."""
        self.add_door(monthly_rent=Decimal("1000"))
        self.add_door(
            "3 Rental Ave", estimated_value=None, monthly_rent=Decimal("1000")
        )
        v = self.verdict()
        self.assertEqual(v["status"], "unknown")
        self.assertIsNone(v["ltv"])
        self.assertEqual(v["doors_missing_value"], 1)

    def test_leverage_is_across_the_doors_not_the_primary_residence(self):
        """A heavily mortgaged home must not sink the rental file."""
        self.add_property(
            "1 Home St",
            is_primary=True,
            estimated_value=Decimal("500000"),
            open_loan_balance=Decimal("490000"),
        )
        self.add_door(monthly_rent=Decimal("1000"))
        self.assertEqual(self.verdict()["ltv"], Decimal("0.5000"))

    def test_every_verdict_says_it_is_about_todays_payments(self):
        self.add_door(monthly_rent=Decimal("3000"))
        self.assertIn("not the new loan", self.verdict()["basis_note"])


class TestEmailDelegation(DscrFixtureBase):
    def test_the_email_summary_reads_this_modules_definition_of_a_door(self):
        """One model, not two. dscr_email delegates here by design."""
        from sales_app.dscr_email import portfolio_summary

        self.add_property("1 Home St", is_primary=True, monthly_rent=Decimal("9999"))
        self.add_property(
            "2 Rental Ave",
            monthly_rent=Decimal("3000"),
            rent_source="lease",
            open_loan_payment=Decimal("1200"),
        )

        summary = portfolio_summary(self.uid, 500)
        self.assertEqual(summary["doors"], 1)
        # The primary residence's rent is NOT collected by the client.
        self.assertEqual(summary["gross_rent"], Decimal("3000"))
        self.assertEqual(summary["retained"], Decimal("1300"))

    def test_a_portfolio_that_loses_money_reports_a_negative(self):
        """Exactly the client this product is for. Hiding it would be the
        EXSTNGIMPL-325 4b mistake again."""
        from sales_app.dscr_email import portfolio_summary

        self.add_property(
            "2 Rental Ave",
            monthly_rent=Decimal("1000"),
            rent_source="lease",
            open_loan_payment=Decimal("1800"),
        )
        self.assertLess(portfolio_summary(self.uid, 400)["retained"], 0)
