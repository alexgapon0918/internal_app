"""EXSTNGIMPL-288: DSCR book portfolio figures and page wiring.

The aggregation tests use plain dicts and no database -- dscr_book.aggregate()
takes rows, not a queryset, for exactly this reason. The template tests render
the three partials against a stub context so a broken tag or a missing filter
fails here rather than on a rep's screen.
"""

import os
import re
from decimal import Decimal
from unittest import mock

from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app import dscr, dscr_book, figures
from sales_app.figures import with_display
from sales_app.templatetags.filters import (
    address_line,
    compact_money,
    entity_name,
    money,
)


def _row(**overrides):
    row = {
        "address": "14 UNION ST\nSAN DIEGO, CA 92101",
        "estimated_value": Decimal("400000"),
        "estimated_equity": Decimal("100000"),
        "open_loan_balance": Decimal("300000"),
        "open_loan_payment": Decimal("1800"),
        "monthly_rent": None,
        "owner_names": "Bennett Property Group LLC",
        "property_type": "Single Family",
        "is_primary": False,
    }
    row.update(overrides)
    return row


class AggregateTests(SimpleTestCase):
    def test_sums_value_equity_and_liens(self):
        summary = dscr_book.aggregate([_row(), _row(address="9 OAK RD")])

        self.assertEqual(summary["door_count"], 2)
        self.assertEqual(summary["total_value"], Decimal("800000"))
        self.assertEqual(summary["total_equity"], Decimal("200000"))
        self.assertEqual(summary["loan_balance"], Decimal("600000"))
        self.assertTrue(summary["has_portfolio"])

    def test_cash_out_is_ltv_ceiling_less_recorded_liens(self):
        # 75% of 400,000 = 300,000, against a 200,000 lien.
        summary = dscr_book.aggregate([_row(open_loan_balance=Decimal("200000"))])
        self.assertEqual(summary["cash_out_gross"], Decimal("120000"))
        self.assertEqual(summary["new_loan"], Decimal("320000"))
        self.assertEqual(summary["cash_out_ltv_percent"], 80)

    def test_over_levered_portfolio_reaches_zero_not_a_negative(self):
        """A negative "cash available" must never print at a client."""
        summary = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("100000"),
                    open_loan_balance=Decimal("400000"),
                )
            ]
        )
        self.assertEqual(summary["cash_out_gross"], Decimal("0"))

    def test_missing_column_is_none_not_zero(self):
        """None is our ignorance, 0 is a fact about the portfolio."""
        summary = dscr_book.aggregate([_row(estimated_equity=None)])
        self.assertIsNone(summary["total_equity"])
        # Value was present, so its total still computes.
        self.assertEqual(summary["total_value"], Decimal("400000"))

    def test_empty_portfolio_yields_nones_and_no_doors(self):
        summary = dscr_book.aggregate([])

        self.assertEqual(summary["door_count"], 0)
        self.assertIsNone(summary["total_value"])
        self.assertIsNone(summary["cash_out_gross"])
        self.assertIsNone(summary["modelled_additional_doors"])
        self.assertFalse(summary["has_portfolio"])

    def test_an_absent_lien_is_unknown_not_unencumbered(self):
        """It used to treat the property as owned free and clear.

        EXSTNGIMPL-288 review, Salvador: that counts the missing lien as $0,
        so the cash-out comes out high and the book offers a borrower money
        that is not there. Unknown now, and every cash figure downstream
        follows. A real $0 balance is unaffected -- see
        AnUncapturedLienIsNotZeroTests.
        """
        summary = dscr_book.aggregate([_row(open_loan_balance=None)])
        self.assertIsNone(summary["investment_liens"])
        self.assertIsNone(summary["cash_out_gross"])

    def test_rent_flag_stays_false_until_a_rep_captures_rent(self):
        """No DSCR ratio may be implied while monthly_rent is NULL."""
        self.assertFalse(dscr_book.aggregate([_row()])["has_rent"])
        self.assertTrue(
            dscr_book.aggregate([_row(monthly_rent=Decimal("2400"))])["has_rent"]
        )

    def test_modelled_doors_scale_with_this_portfolio(self):
        # 80% of 400,000 = 320,000 less a 20,000 lien = 300,000 cash out.
        # Cost per door = 400,000 avg x 30% = 120,000. 300,000 / 120,000 = 2.
        # (The lien used to be omitted entirely; an absent one is now unknown
        # rather than zero, so this states a real one.)
        summary = dscr_book.aggregate([_row(open_loan_balance=Decimal("20000"))])
        self.assertEqual(summary["cash_out_gross"], Decimal("300000.00"))
        self.assertEqual(summary["modelled_additional_doors"], 2)

    def test_modelled_doors_are_unknown_when_the_cash_out_is(self):
        summary = dscr_book.aggregate([_row(open_loan_balance=None)])
        self.assertIsNone(summary["modelled_additional_doors"])

    def test_holding_entities_are_distinct_and_ordered(self):
        rows = [
            _row(owner_names="Bennett Property Group LLC"),
            _row(address="9 OAK RD", owner_names="  Bennett Property Group LLC "),
            _row(address="4 ELM AVE", owner_names="Second Holdings LLC"),
            _row(address="7 PINE CT", owner_names=""),
        ]
        self.assertEqual(
            dscr_book.holding_entities(rows),
            ["Bennett Property Group LLC", "Second Holdings LLC"],
        )

    def test_garbage_value_is_skipped_not_crashed_on(self):
        summary = dscr_book.aggregate([_row(estimated_value="n/a")])
        self.assertIsNone(summary["total_value"])


class CompactMoneyTests(SimpleTestCase):
    def test_thresholds(self):
        self.assertEqual(compact_money(0), "$0")
        self.assertEqual(compact_money(959), "$959")
        self.assertEqual(compact_money(45000), "$45K")
        self.assertEqual(compact_money(436000), "$436K")
        # Two decimals for millions, trailing zeros stripped. It was one,
        # so a $1,040,000 loan printed "$1M" -- $40,000 lost to rounding on a
        # page whose row has to add up, and the same loan printed in full on
        # page 6. EXSTNGIMPL-288 review.
        self.assertEqual(compact_money(2120000), "$2.12M")
        self.assertEqual(compact_money(1040000), "$1.04M")
        self.assertEqual(compact_money(1300000), "$1.3M", "no trailing zero")
        self.assertEqual(compact_money(3000000), "$3M", "no trailing zeros")

    def test_none_and_junk_render_an_em_dash(self):
        self.assertEqual(compact_money(None), "—")
        self.assertEqual(compact_money(""), "—")
        self.assertEqual(compact_money("n/a"), "—")

    def test_zero_is_not_an_em_dash(self):
        """0 is a real figure on the "current plan" column."""
        self.assertEqual(compact_money(0), "$0")
        self.assertEqual(compact_money(Decimal("0")), "$0")

    def test_negative_keeps_its_sign(self):
        self.assertEqual(compact_money(-1200), "-$1K")


class EntityNameTests(SimpleTestCase):
    def test_legal_suffix_stays_upper_case(self):
        self.assertEqual(
            entity_name("BENNETT PROPERTY GROUP LLC"),
            "Bennett Property Group LLC",
        )
        self.assertEqual(entity_name("ACME HOLDINGS INC."), "Acme Holdings Inc.")
        self.assertEqual(entity_name("OAK RIDGE LP"), "Oak Ridge LP")

    def test_individual_names_title_case_normally(self):
        self.assertEqual(entity_name("JOY HANICHEN-FREUND"), "Joy Hanichen-Freund")

    def test_empty_stays_empty_so_the_caller_can_suppress_the_line(self):
        self.assertEqual(entity_name(""), "")
        self.assertEqual(entity_name(None), "")


class PortfolioSplitTests(SimpleTestCase):
    def test_primary_is_separated_from_the_investments(self):
        summary = dscr_book.aggregate(
            [
                _row(address="88 LAKEVIEW DR\nCOLUMBUS, OH 43221", is_primary=True),
                _row(address="9 OAK RD\nCOLUMBUS, OH 43205"),
                _row(address="4 ELM AVE\nDAYTON, OH 45402"),
            ]
        )

        self.assertTrue(summary["primary"]["is_primary"])
        self.assertEqual(len(summary["investments"]), 2)
        self.assertEqual(summary["investment_totals"]["door_count"], 2)
        # door_count stays the whole portfolio; the design says "Across N
        # properties" including the residence.
        self.assertEqual(summary["door_count"], 3)

    def test_investment_totals_exclude_the_primary(self):
        summary = dscr_book.aggregate(
            [
                _row(estimated_value=Decimal("720000"), is_primary=True),
                _row(address="9 OAK RD", estimated_value=Decimal("410000")),
            ]
        )
        self.assertEqual(summary["investment_totals"]["value"], Decimal("410000"))
        self.assertEqual(summary["total_value"], Decimal("1130000"))

    def test_no_primary_leaves_it_none_rather_than_promoting_a_rental(self):
        summary = dscr_book.aggregate([_row(), _row(address="9 OAK RD")])
        self.assertIsNone(summary["primary"])
        self.assertEqual(len(summary["investments"]), 2)

    def test_implied_debt_is_value_less_equity(self):
        """The snapshot line prints value, equity and debt together; they must add up."""
        summary = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("2120000"),
                    estimated_equity=Decimal("1142000"),
                    # A lien estimate that does NOT reconcile -- debt still
                    # comes from value minus equity.
                    open_loan_balance=Decimal("1380000"),
                )
            ]
        )
        self.assertEqual(summary["implied_debt"], Decimal("978000"))

    def test_implied_debt_is_none_when_either_side_is_missing(self):
        summary = dscr_book.aggregate([_row(estimated_equity=None)])
        self.assertIsNone(summary["implied_debt"])

    def test_financing_capacity_is_the_dashboards_maths(self):
        """EXSTNGIMPL-299: one definition for the book and the dashboard.

        Available equity at the 80% cash-out LTV, used as 15% down. This row's
        $400,000 at 80% is $320,000, less the $300,000 loan: $20,000 of
        equity, which is the down payment on $133,333.
        """
        summary = dscr_book.aggregate([_row()])
        self.assertEqual(
            summary["financing_capacity"].quantize(Decimal("1")),
            Decimal("133333"),
        )

    def test_financing_capacity_matches_the_dashboard(self):
        """The same client must not get two capacity figures."""
        rows = [
            _row(estimated_value=Decimal("465000"),
                 open_loan_balance=Decimal("291687"), is_primary=True),
            _row(),
            _row(estimated_value=Decimal("365000"),
                 open_loan_balance=Decimal("172000")),
        ]
        book = dscr_book.aggregate(rows)["financing_capacity"]
        shared = dscr.financing_capacity(rows)["financing"]
        self.assertEqual(book, shared)

    def test_financing_capacity_counts_the_primary_home(self):
        door = _row()
        home = _row(estimated_value=Decimal("500000"),
                    open_loan_balance=Decimal("0"), is_primary=True)
        without = dscr_book.aggregate([door])["financing_capacity"]
        with_home = dscr_book.aggregate([door, home])["financing_capacity"]
        # The home's $400,000 at 80%, as 15% down.
        self.assertEqual(
            (with_home - without).quantize(Decimal("1")), Decimal("2666667")
        )

    def test_financing_capacity_is_none_when_a_property_has_no_value(self):
        summary = dscr_book.aggregate([_row(), _row(estimated_value=None)])
        self.assertIsNone(summary["financing_capacity"])

    def test_capacity_and_doors_assume_the_same_down_payment(self):
        """The two pages sized purchases at 20% and 15% for the same client."""
        self.assertEqual(
            dscr_book.MODELLED_DOWN_PAYMENT_FRACTION,
            dscr_book.DSCR_DOWN_PAYMENT_SHARE,
        )

    def test_rent_totals_stay_none_across_the_portfolio(self):
        summary = dscr_book.aggregate([_row(), _row(address="9 OAK RD")])
        self.assertIsNone(summary["total_rent"])
        self.assertIsNone(summary["investment_totals"]["rent"])


_FIN = {
    "mortgageOverallBalance": 412000,
    "mortgageMonthlyPayment": 1888,
    "helocSecondMortgageBalance": 46000,
    "helocSecondMortgageMonthlyPayment": 415,
    "revolvingDebt": 46800,
    "revolvingDebtMonthlyPayment": 1170,
    "installmentDebt": 17400,
    "installmentTotalMonthlyPayment": 492,
    "autoLoanTotalBalance": 24600,
    "autoLoanMaxPayment": 522,
}


def _portfolio_with_rentals():
    return dscr_book.aggregate(
        [
            _row(
                is_primary=True,
                open_loan_balance=Decimal("412000"),
                open_loan_payment=Decimal("1888"),
            ),
            _row(
                address="9 OAK RD",
                open_loan_balance=Decimal("300000"),
                open_loan_payment=Decimal("1800"),
            ),
            _row(
                address="4 ELM AVE",
                open_loan_balance=Decimal("220000"),
                open_loan_payment=Decimal("1423"),
            ),
        ]
    )


class MonthlyDebtTableTests(SimpleTestCase):
    def test_personal_rows_come_from_the_category_totals(self):
        table = dscr_book.monthly_debt_table(_FIN)
        labels = [row["label"] for row in table["personal"]["rows"]]

        self.assertEqual(
            labels,
            [
                "Primary Mortgage",
                "HELOC / Second Mortgage",
                "Revolving",
                "Installment",
                "Car",
            ],
        )
        self.assertEqual(table["personal"]["balance"], Decimal("546800"))
        self.assertEqual(table["personal"]["payment"], Decimal("4487"))
        self.assertTrue(table["personal"]["complete"])

    def test_rental_mortgages_come_from_the_non_primary_liens(self):
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())
        rental = table["business"]["rows"][0]

        self.assertEqual(rental["label"], "Rental Mortgages (2)")
        self.assertEqual(rental["balance"], Decimal("520000"))
        self.assertEqual(rental["payment"], Decimal("3223"))

    def test_business_revolving_and_installment_have_no_source(self):
        """None, not 0 -- we do not know the client has none of these."""
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())
        unsourced = table["business"]["rows"][1:]

        self.assertEqual(
            [row["label"] for row in unsourced],
            ["Business Revolving", "Business Installment"],
        )
        for row in unsourced:
            self.assertIsNone(row["balance"])
            self.assertIsNone(row["payment"])
            self.assertIsNone(row["share"])

    def test_business_total_is_a_floor_and_says_so(self):
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())

        self.assertFalse(table["business"]["complete"])
        self.assertFalse(table["complete"])
        # Only the sourced row contributes -- the unsourced two are not zeroed.
        self.assertEqual(table["business"]["payment"], Decimal("3223"))

    def test_shares_are_fractions_and_total_one(self):
        """as_percent multiplies by 100; returning percentages here printed 2448%."""
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())

        first = table["personal"]["rows"][0]["share"]
        self.assertLess(first, Decimal("1"))
        self.assertAlmostEqual(float(first), 1888 / 7710, places=4)
        self.assertEqual(table["total_share"], Decimal("1"))
        self.assertAlmostEqual(
            float(table["personal"]["share"] + table["business"]["share"]),
            1.0,
            places=6,
        )

    def test_totals_cover_both_sections(self):
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())
        self.assertEqual(table["total_balance"], Decimal("1066800"))
        self.assertEqual(table["total_payment"], Decimal("7710"))

    def test_no_portfolio_still_yields_a_personal_table(self):
        table = dscr_book.monthly_debt_table(_FIN)
        rental = table["business"]["rows"][0]

        self.assertEqual(rental["label"], "Rental Mortgages")
        self.assertIsNone(rental["payment"])
        self.assertEqual(table["personal"]["payment"], Decimal("4487"))

    def test_empty_input_does_not_divide_by_zero(self):
        table = dscr_book.monthly_debt_table({}, None)

        self.assertIsNone(table["total_payment"])
        self.assertIsNone(table["total_share"])
        for section in table["sections"]:
            for row in section["rows"]:
                self.assertIsNone(row["share"])

    def test_sections_are_ordered_for_the_template_loop(self):
        table = dscr_book.monthly_debt_table(_FIN)
        self.assertEqual(
            [section["title"] for section in table["sections"]],
            ["Your Personal Debts", "Your Business & Investment Debts"],
        )


_CALC = {
    "totalNonMortgagePayment": 3280,
    "remainingTermCurrentMortgage": 264,
    "termGoodLoanSavingsApplied": 131,
    "totalInterestToBePaid": 210000,
    "interestWithGoodLoanSavingsApplied": 168675,
}



# A five-property portfolio, used as a FIXTURE. These rows lived in dscr_book
# as SAMPLE_PROPERTIES and stood in for any client who had none, which meant a
# real client's book printed five addresses they did not own. EXSTNGIMPL-288
# removed the fallback; the rows are kept here because a multi-property
# portfolio is still the right thing to exercise aggregate() against, and a
# fixture cannot reach a client-facing PDF.
_PORTFOLIO_ROWS = (
    {
        "address": "88 Lakeview Dr\nColumbus, OH 43221",
        "estimated_value": Decimal("720000"),
        "estimated_equity": Decimal("262000"),
        "open_loan_balance": Decimal("412000"),
        "open_loan_payment": Decimal("1888"),
        "monthly_rent": None,
        "owner_names": "",
        "property_type": "Single Family",
        "is_primary": True,
    },
    {
        "address": "1428 Maple Ave\nColumbus, OH 43205",
        "estimated_value": Decimal("410000"),
        "estimated_equity": Decimal("259000"),
        "open_loan_balance": Decimal("151000"),
        "open_loan_payment": Decimal("850"),
        "monthly_rent": Decimal("2850"),
        "owner_names": "BENNETT PROPERTY GROUP LLC",
        "property_type": "Single Family",
        "is_primary": False,
    },
    {
        "address": "76 Chestnut St\nColumbus, OH 43206",
        "estimated_value": Decimal("355000"),
        "estimated_equity": Decimal("224000"),
        "open_loan_balance": Decimal("131000"),
        "open_loan_payment": Decimal("790"),
        "monthly_rent": Decimal("2475"),
        "owner_names": "BENNETT PROPERTY GROUP LLC",
        "property_type": "Duplex",
        "is_primary": False,
    },
    {
        "address": "210 Grant Ave\nDayton, OH 45402",
        "estimated_value": Decimal("290000"),
        "estimated_equity": Decimal("181000"),
        "open_loan_balance": Decimal("109000"),
        "open_loan_payment": Decimal("655"),
        "monthly_rent": Decimal("2050"),
        "owner_names": "GRANT AVE HOLDINGS LLC",
        "property_type": "Single Family",
        "is_primary": False,
    },
    {
        "address": "512 Oak Ridge Rd\nColumbus, OH 43213",
        "estimated_value": Decimal("345000"),
        "estimated_equity": Decimal("216000"),
        "open_loan_balance": Decimal("129000"),
        "open_loan_payment": Decimal("928"),
        "monthly_rent": Decimal("2395"),
        "owner_names": "BENNETT PROPERTY GROUP LLC",
        "property_type": "Single Family",
        "is_primary": False,
    },
)

_PERSONAL_DEBTS = {
    "mortgageOverallBalance": Decimal("412000"),
    "mortgageMonthlyPayment": Decimal("1888"),
    "helocSecondMortgageBalance": Decimal("46000"),
    "helocSecondMortgageMonthlyPayment": Decimal("415"),
    "revolvingDebt": Decimal("46800"),
    "revolvingDebtMonthlyPayment": Decimal("1170"),
    "installmentDebt": Decimal("17400"),
    "installmentTotalMonthlyPayment": Decimal("492"),
    "autoLoanTotalBalance": Decimal("24600"),
    "autoLoanMaxPayment": Decimal("522"),
}

_BUSINESS_DEBTS = {
    "Business Revolving": (Decimal("38000"), Decimal("760")),
    "Business Installment": (Decimal("15200"), Decimal("336")),
}


def _portfolio_with_expenses(rent=Decimal("3200")):
    """A portfolio whose escrow IS captured, so PITIA and cash flow are real.

    _sample_portfolio's rows carry no monthly_taxes/insurance/hoa, so _escrow
    is None all-or-nothing and every figure below PITIA is unknown. That is
    the right default for most tests; the payoff ones need a client whose
    numbers exist.
    """
    return dscr_book.aggregate(
        [
            _row(
                address="9 OAK RD",
                open_loan_balance=Decimal("100000"),
                open_loan_payment=Decimal("640"),
                monthly_rent=rent,
                monthly_taxes=Decimal("300"),
                monthly_insurance=Decimal("90"),
                monthly_hoa=Decimal("0"),
            ),
        ]
    )


def _sample_portfolio():
    """Kept under its old name so the many call sites below still read."""
    return dscr_book.aggregate([dict(row) for row in _PORTFOLIO_ROWS])


def _unsampled_portfolio():
    """There is only one kind of portfolio now."""
    return _sample_portfolio()


# The consumer balance the refinance clears, from the design.
_CONSUMER = {"nonMortgageBalance": 142000}


def _sample_cash(portfolio=None):
    return dscr_book.cash_available_summary(portfolio or _sample_portfolio(), _CONSUMER)


class CashflowSummaryTests(SimpleTestCase):
    """Pages 6 and 7. Both read from one summary so they cannot disagree."""

    def test_what_the_client_supplies_is_still_reported(self):
        s = dscr_book.cashflow_summary(_sample_portfolio(), _CALC)

        self.assertEqual(s["gross_rent"], Decimal("9770"))
        self.assertEqual(s["consumer_payment"], Decimal("3280"))
        # interest_never_paid was the engine's primary-mortgage pair and is
        # no longer reported at all; see its own test.
        self.assertIsNone(s["interest_never_paid"])

    def test_the_new_loan_comes_from_the_portfolio(self):
        """Not from an authored constant. It is the cash-out LTV against the
        investment value, which is what pages 3 and 10 quote."""
        portfolio = _sample_portfolio()
        s = dscr_book.cashflow_summary(portfolio, _CALC)

        self.assertEqual(s["new_loan_amount"], portfolio["new_loan"])
        self.assertEqual(
            s["new_loan_amount"], _sample_cash(portfolio)["new_loan"]
        )

    def test_the_cash_flow_equations_cannot_be_computed_without_pitia(self):
        """EXSTNGIMPL-288 removed the authored PITIA that used to stand in.

        Per-property taxes, insurance and the HOA amount are not stored --
        Zaur on EXSTNGIMPL-313 -- so the whole column below PITIA is absent.
        These rows print em dashes, which is a gap a rep can see, rather than a
        cash flow computed from a figure nobody measured.
        """
        s = dscr_book.cashflow_summary(_sample_portfolio(), _CALC)

        for key in (
            "pitia_current",
            "pitia_new",
            "properties_clearing",
            "cash_flow_today",
            "cash_flow_new",
            "cash_flow_delta",
            "financing_and_debt",
        ):
            with self.subTest(key=key):
                self.assertIsNone(s[key])

    def test_terms_and_years_off_are_consistent(self):
        s = dscr_book.cashflow_summary(_sample_portfolio(), _CALC)

        # EXSTNGIMPL-288 review, Salvador. The "before" term was the engine's
        # remaining term for the PRIMARY mortgage; the portfolio has no
        # equivalent and no rate to derive one from, so it is unknown -- and
        # a reduction measured against an unknown is unknown too.
        self.assertIsNone(s["term_current_years"])
        self.assertIsNone(s["years_off"])
        # The "after" side is the portfolio loan's own scheduled term, so
        # both halves of the comparison are about the same loan.
        self.assertEqual(s["term_new_years"], Decimal("30"))
        # term_new_pretty changed meaning (EXSTNGIMPL-288 review): it is now
        # when the PORTFOLIO LOAN clears with the new cash flow put back into
        # principal, which is the sentence page 6 makes. That needs a rate,
        # and this call passes none, so it is unknown -- exactly as pitia_new
        # is, and for the same reason.
        self.assertIsNone(s["term_new_pretty"])
        self.assertIsNone(s["term_new_accelerated_years"])

    def test_the_payoff_sentence_counts_the_extra_principal(self):
        """It used to print the SCHEDULED term beside "put all of it back into
        principal", so the sentence described an action that changed nothing.

        Needs a portfolio whose escrow is captured, or the cash flow is
        unknown and there is no "all of it" to put back.
        """
        s = dscr_book.cashflow_summary(
            _portfolio_with_expenses(), _CALC, new_loan_rate=Decimal("0.0675")
        )
        self.assertGreater(s["cash_flow_new"], 0)
        scheduled_years = dscr_book.DSCR_LOAN_TERM_MONTHS / 12
        self.assertLess(s["term_new_accelerated_years"], scheduled_years)
        # It is the answer to the annuity the sentence describes, not an
        # estimate: the scheduled payment plus the whole new cash flow.
        months = dscr_book._months_to_payoff(
            s["new_loan_amount"],
            Decimal("0.0675"),
            dscr_book._annuity_payment(
                s["new_loan_amount"], Decimal("0.0675"), dscr_book.DSCR_LOAN_TERM_MONTHS
            )
            + s["cash_flow_new"],
        )
        self.assertEqual(
            s["term_new_accelerated_years"], dscr_book._months_to_years(months)
        )

    def test_an_unknown_cash_flow_is_not_a_scheduled_payoff(self):
        """"Put all of it back" cannot be priced when "it" has no figure.

        Falling back to the scheduled term here would reprint the exact
        sentence this fix exists to remove, just from a different direction.
        """
        s = dscr_book.cashflow_summary(
            _sample_portfolio(), _CALC, new_loan_rate=Decimal("0.0675")
        )
        self.assertIsNone(s["cash_flow_new"], "fixture has no escrow")
        self.assertIsNone(s["term_new_accelerated_years"])

    def test_a_cash_flow_known_to_be_zero_clears_on_schedule(self):
        """The middle case: nothing extra to apply is a real answer."""
        s = dscr_book.cashflow_summary(
            _portfolio_with_expenses(rent=Decimal("1")),
            _CALC,
            new_loan_rate=Decimal("0.0675"),
        )
        self.assertLessEqual(s["cash_flow_new"], 0)
        self.assertAlmostEqual(
            float(s["term_new_accelerated_years"]),
            float(dscr_book.DSCR_LOAN_TERM_MONTHS / 12),
            places=6,
        )

    def test_a_payment_that_cannot_clear_the_interest_has_no_payoff(self):
        """Below the interest-only payment the balance never falls."""
        self.assertIsNone(
            dscr_book._months_to_payoff(Decimal("1000000"), Decimal("0.0675"), Decimal("100"))
        )
        self.assertIsNone(
            dscr_book._months_to_payoff(
                Decimal("1000000"), Decimal("0.12"), Decimal("10000")
            ),
            "exactly interest-only is still never repaid",
        )

    def test_unsourced_pitia_takes_the_results_with_it(self):
        """No PITIA means no cash flow -- printed as em dashes, never as rent."""
        s = dscr_book.cashflow_summary(_unsampled_portfolio(), _CALC)

        self.assertIsNone(s["pitia_current"])
        self.assertIsNone(s["pitia_new"])
        self.assertIsNone(s["cash_flow_today"])
        self.assertIsNone(s["cash_flow_new"])
        self.assertIsNone(s["cash_flow_delta"])
        self.assertIsNone(s["financing_and_debt"])
        # The genuinely real figures survive.
        self.assertEqual(s["gross_rent"], Decimal("9770"))
        self.assertEqual(s["consumer_payment"], Decimal("3280"))
        # ...and the ones that were never the portfolio's stay unknown.
        self.assertIsNone(s["term_current_years"])
        self.assertIsNone(s["interest_never_paid"])

    def test_interest_never_paid_is_unknown_whatever_the_engine_says(self):
        """It was the engine's primary-mortgage pair, differenced.

        EXSTNGIMPL-288 review, Salvador: the engine's primary-mortgage
        term and interest pair are no longer printed as the portfolio's. They
        are unknown until the rentals' rate exists -- see
        cashflow_summary's term_current_months.

        Both directions, because the old code also had a branch suppressing a
        NEGATIVE saving -- and a suppressed wrong figure is still wrong.
        """
        for label, calc in (
            ("a saving", {"totalInterestToBePaid": 100,
                          "interestWithGoodLoanSavingsApplied": 40}),
            ("a loss", {"totalInterestToBePaid": 40,
                        "interestWithGoodLoanSavingsApplied": 100}),
        ):
            with self.subTest(case=label):
                s = dscr_book.cashflow_summary({}, calc)
                self.assertIsNone(s["interest_never_paid"])

    def test_empty_input_yields_nones_not_zeros(self):
        s = dscr_book.cashflow_summary(None, None)

        for key in (
            "gross_rent",
            "cash_flow_today",
            "cash_flow_new",
            "years_off",
            "term_current_years",
            "interest_never_paid",
            "financing_and_debt",
        ):
            self.assertIsNone(s[key], key)
        self.assertEqual(s["door_count"], 0)

    def test_buying_power_needs_a_cash_flow_gain_to_scale_from(self):
        """It is cash_flow_delta x the rule of thumb, and the delta is below
        PITIA in the column, so it is absent for the same reason."""
        s = dscr_book.cashflow_summary(_sample_portfolio(), _CALC)
        self.assertIsNone(s["cash_flow_delta"])
        self.assertIsNone(s["buying_power"])
        # The rule of thumb itself is still quoted on the page.
        self.assertEqual(
            s["buying_power_per_1000"], dscr_book.DSCR_BUYING_POWER_PER_1000
        )

    def test_years_pretty_handles_whole_years_and_rounding(self):
        self.assertEqual(dscr_book._years_pretty(264), "22 years")
        self.assertEqual(dscr_book._years_pretty(131), "10 years 11 months")
        self.assertEqual(dscr_book._years_pretty(13), "1 year 1 month")
        self.assertIsNone(dscr_book._years_pretty(None))


class CashflowPageRenderTests(SimpleTestCase):
    def _context(self, *, sample=True):
        portfolio = _sample_portfolio() if sample else _unsampled_portfolio()
        return {
            "request": None,
            "user": _StubUser(),
            "print_copy": {"benefit_title": "DSCR Benefit Analysis"},
            "is_dscr_print": True,
            "dscr_portfolio": portfolio,
            "dscr_cashflow": dscr_book.cashflow_summary(portfolio, _CALC),
            "calculated_data": with_display(
                {"calculatedData": _CALC, "financialData": _FIN}
            ),
        }

    def test_cash_flow_page_prints_what_it_has(self):
        html = _render("cash_flow_page.html", self._context())

        # From the client: rent off the portfolio, consumer debt off the
        # calculation engine.
        for figure in ("$9,770", "$3,280"):
            self.assertIn(figure, html)
        self.assertIn("Your Monthly Cash Flow", html)
        self.assertIn("$136,000", html)  # buying-power rule of thumb

    def test_the_cash_flow_page_no_longer_prints_authored_figures(self):
        """The equation used to be filled from SAMPLE_PORTFOLIO_FINANCING, so
        every client saw the same $5,531 / $6,913 / $959 whatever they owned."""
        html = _render("cash_flow_page.html", self._context())

        for invented in ("$5,531", "$6,913", "$959", "$2,857", "$1,898"):
            self.assertNotIn(invented, html)
        self.assertIn("5 / 10", html)

    def test_payoff_page_prints_what_it_has(self):
        html = _render("payoff_page.html", self._context())

        self.assertIn("Years Off Your Payoff", html)
        # EXSTNGIMPL-288 review, Salvador. The "before" term was the primary
        # mortgage's 22 years, printed as the rentals', and the interest pair
        # was the engine's for that same loan. Both are unknown until the
        # rentals' rate exists -- see cashflow_summary's term_current_months.
        self.assertNotIn("22 YRS", html)
        self.assertNotIn("$41,325", html, "the engine's interest pair")
        self.assertIn("&mdash;", html)
        # The sentence that opened on the primary's timeline goes with it.
        self.assertNotIn("On your current path", html)
        # What IS the portfolio's still prints.
        self.assertIn("$9,770", html)
        self.assertIn("6 / 10", html)

    def test_the_payoff_page_quotes_the_portfolio_loan(self):
        """It used to print $675,000 from the authored constant while pages 3
        and 10 printed $1,120,000 for the same properties."""
        html = _render("payoff_page.html", self._context())

        self.assertIn("$1,120,000", html)
        self.assertNotIn("$675,000", html)
        # And the row built on PITIA is absent rather than invented.
        self.assertNotIn("$8,811", html)

    def test_payoff_pills_are_both_payoff_times(self):
        """Not the reduction -- they are labelled "Be Debt-Free In".

        Both were engine figures about the primary mortgage. The "after" is
        now the portfolio loan's own accelerated payoff and the "before" has
        no source, so this context -- which passes no rate -- em dashes both.
        """
        html = _render("payoff_page.html", self._context())
        pills = re.findall(r'class="satistics-value"[^>]*>([^<]+)<', html)

        self.assertEqual([p.strip() for p in pills], ["&mdash;", "&mdash;"])

    def test_the_after_pill_is_the_portfolio_loans_own_payoff(self):
        """Given a rate, the "after" side is real and about the right loan."""
        ctx = self._context()
        ctx["dscr_cashflow"] = dscr_book.cashflow_summary(
            _portfolio_with_expenses(), _CALC, new_loan_rate=Decimal("0.0675")
        )
        html = _render("payoff_page.html", ctx)
        pills = [
            p.strip()
            for p in re.findall(r'class="satistics-value"[^>]*>([^<]+)<', html)
        ]
        self.assertEqual(pills[0], "&mdash;", "before: still no source")
        self.assertNotEqual(pills[1], "&mdash;", "after: the portfolio loan")
        # Whole years, half up (figures.whole, the display layer's rule).
        self.assertEqual(
            pills[1],
            str(figures.whole(ctx["dscr_cashflow"]["term_new_accelerated_years"])),
        )

    def test_both_pages_em_dash_the_unsourced_terms(self):
        for page in ("cash_flow_page.html", "payoff_page.html"):
            html = _render(page, self._context(sample=False))
            self.assertIn("—", html)
            # Rent is real and still prints; PITIA is not and must not.
            self.assertIn("$9,770", html)
            self.assertNotIn("$5,531", html)
            self.assertNotIn("$6,913", html)

    def test_neither_page_announces_sample_data(self):
        for page in ("cash_flow_page.html", "payoff_page.html"):
            self.assertNotIn("sample", _render(page, self._context()).lower())


_TAX_CALC = {
    "interestYearlyCreditCards": 10296,
    "interestYearlyCarLoan": 1722,
    "interestYearlyInstallment": 3901,
    "currentYearlyTaxBenefit": 44514,
    "potentialTaxBenefitsStartingFirstYear": 70423,
    "yearlyTaxBenefitDifference": 25909,
}
_TAX_FIN = {"propertyTaxes": 21700}


class ExpansionSummaryTests(SimpleTestCase):
    """Page 8. Cash at closing is page 3's cash-out, so the two pages agree."""

    def test_cash_at_closing_is_the_figure_page_10_derives(self):
        portfolio = _sample_portfolio()
        cash = _sample_cash(portfolio)
        e = dscr_book.expansion_summary(portfolio, cash)
        self.assertEqual(e["cash_at_closing"], cash["cash_in_hand"])

    def test_per_door_cash_reconciles_the_designs_label_and_figure(self):
        """15% of $250,000 is $37,500; the design prints $42,500."""
        e = dscr_book.expansion_summary(_sample_portfolio(), _sample_cash())

        self.assertEqual(e["down_payment_percent"], 15)
        self.assertEqual(e["door_price"], Decimal("250000"))
        self.assertEqual(e["door_closing_cost"], Decimal("5000"))
        self.assertEqual(e["down_payment_per_door"], Decimal("42500"))

    def test_doors_are_whole_and_the_remainder_is_reserves(self):
        portfolio = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("400000"),
                    open_loan_balance=Decimal("200000"),
                )
            ]
        )
        # 80% of 400,000 = a 320,000 loan, less 200,000 of liens and no
        # consumer debt, less 4% costs (12,800) = 107,200 of cash.
        e = dscr_book.expansion_summary(
            portfolio,
            dscr_book.cash_available_summary(portfolio, {"nonMortgageBalance": 0}),
        )

        self.assertEqual(e["cash_at_closing"], Decimal("107200.00"))
        self.assertEqual(e["doors_affordable"], 2)  # 107,200 // 42,500
        self.assertEqual(e["cash_deployed"], Decimal("85000"))
        self.assertEqual(e["reserves_left"], Decimal("22200.00"))

    def test_doors_after_adds_to_the_doors_already_held(self):
        e = dscr_book.expansion_summary(_sample_portfolio(), _sample_cash())
        self.assertEqual(e["current_doors"], 4)
        self.assertEqual(e["doors_after"], 4 + e["doors_affordable"])

    def test_rent_added_scales_with_the_new_doors(self):
        e = dscr_book.expansion_summary(_sample_portfolio(), _sample_cash())

        self.assertEqual(e["rent_per_new_door"], Decimal("2050.0000"))
        self.assertEqual(
            e["rent_added"], e["rent_per_new_door"] * e["doors_affordable"]
        )
        self.assertEqual(e["rent_added_yearly"], e["rent_added"] * 12)
        # Existing rent is kept, not replaced.
        self.assertEqual(
            e["rent_after"],
            _sample_portfolio()["investment_totals"]["rent"] + e["rent_added"],
        )

    def test_leverage_is_property_bought_over_cash_actually_put_in(self):
        """EXSTNGIMPL-288 review: it was 1 / 0.15 = 6.67, the inverse of the
        down-payment share. But the page pairs this with cash_deployed, which
        also carries $5,000 of closing costs per door, so the sentence
        contradicted the figure beside it: $170,000 x 6.67 is $1,133,900, not
        the $1,000,000 of property four $250,000 doors cost.
        """
        e = dscr_book.expansion_summary(_sample_portfolio(), _sample_cash())
        doors = e["doors_affordable"]
        self.assertEqual(
            e["leverage_per_dollar"],
            (dscr_book.DSCR_DOOR_PRICE * doors / e["cash_deployed"]).quantize(
                Decimal("0.01")
            ),
        )
        # And it is strictly below the old figure, because the cash includes
        # costs that buy no property.
        self.assertLess(
            e["leverage_per_dollar"],
            Decimal("1") / dscr_book.DSCR_DOWN_PAYMENT_SHARE,
        )

    def test_leverage_is_unknown_when_no_door_is_affordable(self):
        """Guards the division: cash_deployed is 0 when no door is reachable."""
        e = dscr_book.expansion_summary(
            _sample_portfolio(), {"cash_in_hand": Decimal("0")}
        )
        self.assertEqual(e["doors_affordable"], 0)
        self.assertIsNone(e["leverage_per_dollar"])

    def test_no_cash_means_no_doors_rather_than_zero_doors(self):
        """An over-levered portfolio reaches nothing; that is 0, not unknown."""
        portfolio = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("100000"),
                    open_loan_balance=Decimal("400000"),
                )
            ]
        )
        e = dscr_book.expansion_summary(
            portfolio,
            dscr_book.cash_available_summary(portfolio, {"nonMortgageBalance": 0}),
        )

        self.assertEqual(e["cash_at_closing"], Decimal("0"))
        self.assertEqual(e["doors_affordable"], 0)
        self.assertEqual(e["rent_added"], Decimal("0.0000"))

    def test_empty_portfolio_yields_nones(self):
        e = dscr_book.expansion_summary(None, None)

        self.assertIsNone(e["cash_at_closing"])
        self.assertIsNone(e["doors_affordable"])
        self.assertIsNone(e["doors_after"])
        self.assertIsNone(e["rent_added"])
        self.assertEqual(e["current_doors"], 0)


class TaxDeductionSummaryTests(SimpleTestCase):
    """Page 9 -- the one page in this half of the book with no sample data."""

    def test_reproduces_the_designs_figures(self):
        t = dscr_book.tax_deduction_summary(_TAX_CALC, _TAX_FIN)

        self.assertEqual(t["non_deductible_today"], Decimal("15919"))
        self.assertEqual(t["property_taxes"], Decimal("21700"))
        self.assertEqual(t["mortgage_interest_today"], Decimal("22814"))
        self.assertEqual(t["mortgage_interest_new"], Decimal("48723"))
        self.assertEqual(t["deductible_today"], Decimal("44514"))
        self.assertEqual(t["deductible_new"], Decimal("70423"))
        self.assertEqual(t["more_deducted"], Decimal("25909"))
        self.assertEqual(t["bracket_percent"], 24)
        self.assertEqual(t["worth_at_bracket"], Decimal("3820.56"))

    def test_each_row_adds_up(self):
        """Mortgage interest + property taxes = deductible, on both rows."""
        t = dscr_book.tax_deduction_summary(_TAX_CALC, _TAX_FIN)

        self.assertEqual(
            t["mortgage_interest_today"] + t["property_taxes"], t["deductible_today"]
        )
        self.assertEqual(
            t["mortgage_interest_new"] + t["property_taxes"], t["deductible_new"]
        )
        self.assertEqual(
            t["deductible_new"] - t["deductible_today"], t["more_deducted"]
        )

    def test_non_deductible_is_the_three_consumer_categories(self):
        t = dscr_book.tax_deduction_summary(
            {
                "interestYearlyCreditCards": 1,
                "interestYearlyCarLoan": 2,
                "interestYearlyInstallment": 4,
            },
        )
        self.assertEqual(t["non_deductible_today"], Decimal("7"))

    def test_non_deductible_left_is_a_real_zero_not_a_gap(self):
        t = dscr_book.tax_deduction_summary(_TAX_CALC, _TAX_FIN)
        self.assertEqual(t["non_deductible_left"], Decimal("0"))

    def test_nothing_known_leaves_the_left_column_unknown_too(self):
        t = dscr_book.tax_deduction_summary({}, {})
        self.assertIsNone(t["non_deductible_today"])
        self.assertIsNone(t["non_deductible_left"])

    def test_a_shrinking_deduction_is_suppressed(self):
        """A lower rate can cut deductible interest; never print that as a gain."""
        t = dscr_book.tax_deduction_summary(
            {
                "currentYearlyTaxBenefit": 100,
                "potentialTaxBenefitsStartingFirstYear": 40,
            },
        )
        self.assertIsNone(t["more_deducted"])

    def test_missing_property_taxes_leaves_the_split_unknown(self):
        t = dscr_book.tax_deduction_summary(_TAX_CALC, {})
        self.assertIsNone(t["mortgage_interest_today"])
        self.assertIsNone(t["mortgage_interest_new"])
        # The totals the engine gave us still print.
        self.assertEqual(t["deductible_today"], Decimal("44514"))


class DoorsAndTaxPageRenderTests(SimpleTestCase):
    def _context(self):
        portfolio = _sample_portfolio()
        return {
            "request": None,
            "user": _StubUser(),
            "print_copy": {"benefit_title": "DSCR Benefit Analysis"},
            "is_dscr_print": True,
            "dscr_portfolio": portfolio,
            "dscr_cash": dscr_book.cash_available_summary(portfolio, _CONSUMER),
            "dscr_expansion": dscr_book.expansion_summary(
                portfolio, dscr_book.cash_available_summary(portfolio, _CONSUMER)
            ),
            "dscr_tax": dscr_book.tax_deduction_summary(_TAX_CALC, _TAX_FIN),
            "calculated_data": with_display(
                {"calculatedData": _TAX_CALC, "financialData": _TAX_FIN}
            ),
        }

    def test_doors_page_equation_is_internally_consistent(self):
        ctx = self._context()
        html = _render("more_doors_page.html", ctx)
        e = ctx["dscr_expansion"]

        self.assertIn("More Doors", html)
        self.assertIn("$42,500", html)
        self.assertIn("7 / 10", html)
        # The three terms and the result all appear as rendered.
        self.assertIn(str(e["doors_affordable"]), html)
        self.assertIn("{} DOORS".format(e["doors_after"]), html)

    def test_tax_page_prints_both_rows(self):
        html = _render("tax_deduction_page.html", self._context())

        self.assertIn("Annual Tax Deduction", html)
        for figure in (
            "$15,919",
            "$22,814",
            "$21,700",
            "$44,514",
            "$0",
            "$48,723",
            "$70,423",
            "$25,909",
            "$3,821",
        ):
            self.assertIn(figure, html)
        self.assertIn("24% bracket", html)
        self.assertIn("8 / 10", html)

    def test_tax_page_is_built_only_from_real_figures(self):
        """The one page in this half of the book that needs no fallback."""
        t = dscr_book.tax_deduction_summary(_TAX_CALC, _TAX_FIN)
        self.assertNotIn("is_sample", t)


class CashAvailableSummaryTests(SimpleTestCase):
    """Page 10, and the source of the cash figure pages 3 and 8 quote."""

    def test_reproduces_the_designs_derivation_end_to_end(self):
        c = _sample_cash()

        self.assertEqual(c["investment_value"], Decimal("1400000"))
        self.assertEqual(c["existing_lien"], Decimal("520000"))
        self.assertEqual(c["equity_locked"], Decimal("880000"))
        self.assertEqual(c["ltv_percent"], 80)
        self.assertEqual(c["new_loan"], Decimal("1120000.00"))
        self.assertEqual(c["payoffs"], Decimal("662000"))
        # 4% closing costs (product owner, 2026-10-21). The design's $436K was
        # at 2%; at 4% it is $1,120,000 - $662,000 - $44,800 = $413,200.
        self.assertEqual(c["closing_costs"], Decimal("44800.0000"))
        self.assertEqual(c["cash_in_hand"], Decimal("413200.0000"))
        self.assertEqual(c["target_coverage"], Decimal("1.15"))

    def test_the_derivation_is_self_consistent(self):
        c = _sample_cash()

        self.assertEqual(c["investment_value"] - c["existing_lien"], c["equity_locked"])
        self.assertEqual(c["payoffs"], c["existing_lien"] + c["consumer_debt"])
        self.assertEqual(
            c["new_loan"] - c["payoffs"] - c["closing_costs"], c["cash_in_hand"]
        )

    def test_the_whole_book_quotes_one_cash_figure(self):
        """Pages 3, 8 and 10 must not disagree."""
        portfolio = _sample_portfolio()
        cash = _sample_cash(portfolio)
        expansion = dscr_book.expansion_summary(portfolio, cash)
        self.assertEqual(expansion["cash_at_closing"], cash["cash_in_hand"])

    def test_the_designs_downstream_figures_now_follow(self):
        """The chain that was unreachable while cash was computed at 75%."""
        portfolio = _sample_portfolio()
        e = dscr_book.expansion_summary(portfolio, _sample_cash(portfolio))

        # $413,200 // $42,500 = 9 doors at 4% closing costs (10 at the
        # design's 2%).
        self.assertEqual(e["doors_affordable"], 9)
        self.assertEqual(e["doors_after"], 13)
        self.assertEqual(e["rent_added"], Decimal("18450.0000"))
        self.assertEqual(e["rent_added_yearly"], Decimal("221400.0000"))
        self.assertEqual(e["rent_after"], Decimal("28220.0000"))

    def test_cash_today_is_a_real_zero(self):
        """A DTI lender reaches none of the equity; that is the argument."""
        c = _sample_cash()
        self.assertEqual(c["cash_today"], Decimal("0"))

    def test_an_over_levered_portfolio_reaches_zero_not_a_negative(self):
        portfolio = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("100000"),
                    open_loan_balance=Decimal("400000"),
                )
            ]
        )
        c = dscr_book.cash_available_summary(portfolio, {"nonMortgageBalance": 50000})
        self.assertEqual(c["cash_in_hand"], Decimal("0"))

    def test_unknown_consumer_debt_leaves_the_cash_unknown(self):
        """Without the payoff total the cash figure cannot be asserted."""
        c = dscr_book.cash_available_summary(_sample_portfolio(), {})

        self.assertIsNone(c["payoffs"])
        self.assertIsNone(c["cash_in_hand"])
        # The equity half is still known.
        self.assertEqual(c["equity_locked"], Decimal("880000"))

    def test_empty_portfolio_yields_nones(self):
        c = dscr_book.cash_available_summary(None, None)
        for key in (
            "investment_value",
            "equity_locked",
            "new_loan",
            "cash_in_hand",
            "cash_today",
            "payoffs",
        ):
            self.assertIsNone(c[key], key)


class LastPagesRenderTests(SimpleTestCase):
    def _context(self):
        portfolio = _sample_portfolio()
        cash = _sample_cash(portfolio)
        return {
            "request": None,
            "user": _StubUser(),
            "print_copy": {"benefit_title": "DSCR Benefit Analysis"},
            "is_dscr_print": True,
            "dscr_portfolio": portfolio,
            "dscr_cash": cash,
            "dscr_expansion": dscr_book.expansion_summary(portfolio, cash),
            # The cash page's coverage sentence reads the measured ratio from
            # here, so the page cannot be rendered without it. EXSTNGIMPL-288
            # review: it used to print the 1.15 target as though measured.
            "dscr_cashflow": dscr_book.cashflow_summary(
                portfolio, _CALC, new_loan_rate=Decimal("0.0675")
            ),
            "has_cognito_account": True,
            "username_database": "mbennett.183058",
            "password_database": "Lakeview#2026",
            "calculated_data": with_display(
                {"calculatedData": _CONSUMER, "financialData": _FIN}
            ),
        }

    def test_cash_page_shows_both_rows_of_the_derivation(self):
        html = _render("cash_available_page.html", self._context())

        self.assertIn("Your Cash Available", html)
        self.assertIn("$1.4M", html)
        self.assertIn("$520K", html)
        self.assertIn("$880K", html)
        self.assertIn("80%", html)
        # EXSTNGIMPL-288 review: the loan at a precision that does not lose
        # $20,000. compact_money carries two decimals now; printing it in full
        # instead overflowed the cell and collided with "CASH IN HAND".
        self.assertIn("$1.12M", html)
        self.assertNotIn(">$1.1M<", html)
        self.assertIn("$413K", html)
        self.assertIn("$662,000", html)
        # ...and the closing costs the row used to leave out (4%).
        self.assertIn("$44,800", html)
        self.assertIn("9 / 10", html)

    def test_cash_page_does_not_claim_a_coverage_it_has_not_measured(self):
        """The pro tip printed DSCR_TARGET_COVERAGE as this portfolio's result.

        "still covers its own financing at 1.15x" was the constant, not a
        measurement: for 283262 the real ratio is 1.13. A coverage claim goes
        to a borrower, so it is computed or it is not made.
        """
        html = _render("cash_available_page.html", self._context())
        ratio = self._context()["dscr_cashflow"]["coverage_ratio"]
        self.assertNotIn("1.15x", html)
        if ratio is None:
            self.assertNotIn("x the new financing", html)
        else:
            self.assertIn(f"{ratio}x", html)

    def test_ready_page_restates_the_expansion(self):
        html = _render("ready_page.html", self._context())
        # Tag-agnostic: the door count sits in its own span so the design can
        # colour the figure and leave "New Doors" black, which would break a
        # literal "10 New" match for a presentation change rather than a
        # behavioural one.
        text = re.sub(r"<[^>]+>", "", html)

        self.assertIn("Ready When You Are", html)
        self.assertIn("9 New", text)
        self.assertIn("$18,450", html)
        self.assertIn("$221,400", html)
        self.assertIn("NMLS Licensing Disclosure", html)
        self.assertIn("1972491", html)
        self.assertIn("10 / 10", html)

    def test_ready_page_prints_credentials_only_when_real(self):
        """EXSTNGIMPL-318: never print the name-derived guess."""
        ctx = self._context()
        html = _render("ready_page.html", ctx)
        self.assertIn("mbennett.183058", html)

        ctx["has_cognito_account"] = False
        html = _render("ready_page.html", ctx)
        self.assertNotIn("mbennett.183058", html)
        self.assertNotIn("Lakeview#2026", html)
        self.assertIn("Not set up yet", html)

    def test_ready_page_uses_the_door_counts_not_the_designs_copy(self):
        """The design says "carry four can carry eleven" for fourteen doors."""
        html = _render("ready_page.html", self._context())
        self.assertIn("carry 4 can carry 13", html)

    def test_ready_page_carries_the_prescreen_optout(self):
        html = _render("ready_page.html", self._context())
        self.assertIn("1-888-567-8688", html)
        self.assertIn("optoutprescreen.com", html)


class RowIconAssetTests(SimpleTestCase):
    """Every row's icon slug must name a real file.

    The icons are hand-named per role (personal-mortgage vs business-mortgage
    are the same house in two shades of red), so a typo in a slug or a rename
    on disk is invisible until a page prints with a broken image. This is the
    check that catches it.
    """

    def test_every_row_icon_file_exists(self):
        from django.conf import settings

        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())
        icons = [
            row["icon"] for section in table["sections"] for row in section["rows"]
        ]

        self.assertEqual(len(icons), 8)
        for slug in icons:
            path = os.path.join(
                settings.BASE_DIR, "static", "images", "dscr", slug + ".svg"
            )
            self.assertTrue(os.path.isfile(path), "missing icon: " + slug + ".svg")

    def test_personal_and_business_icons_are_distinct(self):
        """The two sections must not share an asset -- they differ in colour."""
        table = dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals())
        personal = {row["icon"] for row in table["personal"]["rows"]}
        business = {row["icon"] for row in table["business"]["rows"]}

        self.assertFalse(personal & business)
        self.assertTrue(all(s.startswith("personal-") for s in personal))
        self.assertTrue(all(s.startswith("business-") for s in business))


class NoSampleFallbackTests(SimpleTestCase):
    """EXSTNGIMPL-288 removed the fallback. A client gets their rows or none.

    It used to substitute five invented properties whenever property_entries
    was empty, so pages 4-5 would render for review instead of collapsing. The
    badge that marked it and the setting that switched it off were both removed
    earlier, which left a real client's book printing five addresses they did
    not own with nothing on the page to say so.
    """

    def test_a_client_with_no_rows_gets_no_properties(self):
        with mock.patch.object(dscr_book, "portfolio_rows", return_value=[]):
            context = dscr_book.portfolio_context(1, {})
        summary = context["dscr_portfolio"]

        self.assertEqual(summary["door_count"], 0)
        self.assertFalse(summary["has_portfolio"])
        self.assertEqual(summary["properties"], [])

    def test_no_invented_address_can_reach_the_page(self):
        with mock.patch.object(dscr_book, "portfolio_rows", return_value=[]):
            context = dscr_book.portfolio_context(1, {})
        addresses = " ".join(
            r.get("address") or "" for r in context["dscr_portfolio"]["properties"]
        )
        for invented in ("Lakeview", "Maple", "Chestnut", "Grant", "Oak Ridge"):
            self.assertNotIn(invented, addresses)

    def test_an_empty_portfolio_states_no_figures(self):
        """Nones, not zeroes. $0 of portfolio value is a claim about the
        client; an absent figure is not."""
        summary = dscr_book.aggregate([])

        self.assertIsNone(summary["total_value"])
        self.assertIsNone(summary["total_equity"])
        self.assertIsNone(summary["new_loan"])
        self.assertIsNone(summary["investment_totals"]["rent"])

    def test_real_rows_are_used_as_they_are(self):
        real = [_row(estimated_value=Decimal("123456"))]
        with mock.patch.object(dscr_book, "portfolio_rows", return_value=real):
            context = dscr_book.portfolio_context(1, {})
        summary = context["dscr_portfolio"]

        self.assertEqual(summary["door_count"], 1)
        self.assertEqual(summary["total_value"], Decimal("123456"))

    def test_the_module_carries_no_sample_data(self):
        """The guard against it coming back. Anything named SAMPLE_ here is
        client data that a real client's PDF can reach."""
        leftovers = [n for n in dir(dscr_book) if n.startswith("SAMPLE_")]
        self.assertEqual(leftovers, [])

    def test_no_function_still_reads_a_sample_marker(self):
        summary = dscr_book.aggregate([_row()])
        self.assertNotIn("is_sample", summary)
        self.assertNotIn("is_sample", dscr_book.monthly_debt_table(_FIN))
        self.assertNotIn("is_sample", dscr_book.cashflow_summary(summary, {}))
        self.assertNotIn("is_sample", dscr_book.cash_available_summary(summary, {}))

    def test_a_client_with_no_debt_figures_gets_none_not_invented_ones(self):
        """The personal categories used to fall back to authored balances
        whenever the portfolio was sampled."""
        table = dscr_book.monthly_debt_table({}, dscr_book.aggregate([_row()]))
        car = next(r for r in table["personal"]["rows"] if r["label"] == "Car")
        self.assertIsNone(car["balance"])

    def test_business_rows_have_no_source_and_say_so(self):
        table = dscr_book.monthly_debt_table(_FIN, dscr_book.aggregate([_row()]))
        labels = {r["label"]: r for r in table["business"]["rows"]}
        self.assertIsNone(labels["Business Revolving"]["balance"])
        self.assertIsNone(labels["Business Installment"]["balance"])
        self.assertFalse(table["business"]["complete"])


class ThePortfolioFixtureTests(SimpleTestCase):
    """The five-property fixture still exercises the rollup arithmetic."""

    def test_the_rollup_adds_up(self):
        summary = dscr_book.aggregate([dict(r) for r in _PORTFOLIO_ROWS])

        self.assertEqual(summary["door_count"], 5)
        self.assertEqual(summary["investment_totals"]["door_count"], 4)
        self.assertEqual(summary["total_value"], Decimal("2120000"))
        self.assertEqual(summary["total_equity"], Decimal("1142000"))
        self.assertEqual(summary["implied_debt"], Decimal("978000"))
        self.assertEqual(summary["investment_totals"]["value"], Decimal("1400000"))
        self.assertEqual(summary["investment_totals"]["equity"], Decimal("880000"))
        self.assertEqual(summary["investment_totals"]["rent"], Decimal("9770"))

    def test_a_clients_own_figures_drive_the_debt_table(self):
        table = dscr_book.monthly_debt_table(
            {
                "revolvingDebt": Decimal("999"),
                "revolvingDebtMonthlyPayment": Decimal("11"),
            },
            _sample_portfolio(),
        )
        revolving = next(
            r for r in table["personal"]["rows"] if r["label"] == "Revolving"
        )
        self.assertEqual(revolving["balance"], Decimal("999"))
        self.assertEqual(revolving["payment"], Decimal("11"))

    def test_a_category_the_client_has_no_figure_for_stays_absent(self):
        table = dscr_book.monthly_debt_table(
            {"revolvingDebt": Decimal("999")}, _sample_portfolio()
        )
        car = next(r for r in table["personal"]["rows"] if r["label"] == "Car")
        self.assertIsNone(car["balance"])
        self.assertFalse(table["complete"])


class MoneyFilterTests(SimpleTestCase):
    def test_prints_in_full_with_separators(self):
        self.assertEqual(money(1888), "$1,888")
        self.assertEqual(money(546800), "$546,800")
        self.assertEqual(money(2120000), "$2,120,000")

    def test_does_not_round_a_monthly_payment(self):
        """The failure compact_money caused on the cost page."""
        self.assertNotEqual(money(1888), "$2K")

    def test_none_is_an_em_dash_and_zero_is_a_figure(self):
        self.assertEqual(money(None), "—")
        self.assertEqual(money(""), "—")
        self.assertEqual(money("n/a"), "—")
        self.assertEqual(money(0), "$0")

    def test_negative_keeps_its_sign(self):
        self.assertEqual(money(-1888), "-$1,888")


class AddressLineTests(SimpleTestCase):
    def test_splits_the_vendor_newline(self):
        addr = "1428 Maple Ave\nColumbus, OH 43205"
        self.assertEqual(address_line(addr, 1), "1428 Maple Ave")
        self.assertEqual(address_line(addr, 2), "Columbus, OH 43205")

    def test_single_line_address_has_no_second_line(self):
        """Line 2 must not repeat the whole address."""
        self.assertEqual(address_line("88 Lakeview Dr", 1), "88 Lakeview Dr")
        self.assertEqual(address_line("88 Lakeview Dr", 2), "")

    def test_three_part_address_keeps_its_tail(self):
        self.assertEqual(address_line("A\nB\nC 123", 2), "B, C 123")

    def test_missing_or_bad_index_is_empty(self):
        self.assertEqual(address_line(None, 1), "")
        self.assertEqual(address_line("A\nB", 9), "")
        self.assertEqual(address_line("A\nB", "x"), "")


class _StubUser:
    user_id = 183058
    first_name = "MARCUS"
    last_name = "BENNETT"
    address = "88 Lakeview Dr"
    city = "Columbus"
    state = "OH"
    zip_code = "43221"


def _book_context(portfolio=None):
    """The context the pages render against.

    EXSTNGIMPL-288 review item 5: dscr_years_saved / _exact and
    dscr_extra_deduction were stubbed here as plain numbers, which is how the
    templates came to read three different sources for figures pages 5 and 6
    already derived. They are gone from the view, so they are gone from here,
    and dscr_cashflow / dscr_expansion / dscr_tax are built the way
    _dscr_book_context builds them -- from this portfolio and this calculated
    data, so a page that disagrees with its own inputs fails.

    The rows carry rent, so the cash-flow figures are real rather than em
    dashes; the gated no-benefit states have their own tests below.
    """
    _p = (
        portfolio
        if portfolio is not None
        else dscr_book.aggregate(
            [
                _row(
                    open_loan_balance=Decimal("100000"),
                    open_loan_payment=Decimal("640"),
                    monthly_rent=Decimal("3200"),
                    monthly_taxes=Decimal("300"),
                    monthly_insurance=Decimal("90"),
                    monthly_hoa=Decimal("0"),
                ),
                _row(
                    address="9 OAK RD",
                    open_loan_balance=Decimal("64000"),
                    open_loan_payment=Decimal("410"),
                    monthly_rent=Decimal("2900"),
                    monthly_taxes=Decimal("280"),
                    monthly_insurance=Decimal("85"),
                    monthly_hoa=Decimal("0"),
                ),
            ]
        )
    )
    _calc = {
        "nonMortgageBalance": 142000,
        "totalNonMortgagePayment": 3280,
        "totalMonthlySavingsWithTaxes": 2857,
        "remainingTermCurrentMortgage": 264,
        "termGoodLoanSavingsApplied": 132,
        "currentYearlyTaxBenefit": 45000,
        "potentialTaxBenefitsStartingFirstYear": 70000,
        "yearlyTaxBenefitDifference": 25000,
    }
    _cash = dscr_book.cash_available_summary(
        portfolio if portfolio is not None else _sample_portfolio(), _CONSUMER
    )
    return {
        "request": None,
        "user": _StubUser(),
        "print_copy": {
            "benefit_title": "DSCR Benefit Analysis",
            "about_disclaimer": "Results shown are estimates.",
        },
        "is_dscr_print": True,
        "dscr_portfolio": _p,
        "dscr_debts": dscr_book.monthly_debt_table(_FIN, _portfolio_with_rentals()),
        "dscr_cash": _cash,
        "dscr_cashflow": dscr_book.cashflow_summary(
            _p, _calc, new_loan_rate=Decimal("0.0675")
        ),
        "dscr_expansion": dscr_book.expansion_summary(_p, _cash),
        "dscr_tax": dscr_book.tax_deduction_summary(_calc, _FIN),
        "calculated_data": with_display(
            {
                "calculatedData": _calc,
                "financialData": _FIN,
            }
        ),
    }


def _render(partial, context):
    """Render one book partial. `request` is None, so {{ request.scheme }}
    resolves empty and image srcs come out host-relative -- fine here, the
    point is that the template compiles and the figures land."""
    template = Template('{%% include "partials/dscr_book/%s" %%}' % partial)
    return template.render(Context(context))


class PageRenderTests(SimpleTestCase):
    def test_cover_prints_investment_strategy_and_the_entity(self):
        html = _render("cover_page.html", _book_context())

        self.assertIn("Investment Strategy", html)
        self.assertIn("Marcus Bennett", html)
        self.assertIn("Bennett Property Group LLC", html)
        self.assertIn("DSCR Benefit Analysis", html)
        self.assertIn("(866) 599-0088", html)
        self.assertIn("dscr_cover.png", html)

    def test_cover_omits_the_entity_line_when_county_gave_no_name(self):
        portfolio = dscr_book.aggregate([_row(owner_names=None)])
        html = _render("cover_page.html", _book_context(portfolio))

        self.assertNotIn("cover-holding-entity", html)

    def test_about_page_numbers_to_ten_and_carries_the_optout(self):
        html = _render("about_goodloan_page.html", _book_context())

        self.assertIn("About GoodLoan", html)
        self.assertIn("1 / 10", html)
        self.assertIn("Table Of Contents", html)
        self.assertIn("Your Personalized Plan", html)
        self.assertIn("1-888-567-8688", html)
        self.assertNotIn("14", html.split("page-number")[-1])

    def test_portfolio_page_shows_the_five_comparison_labels(self):
        html = _render("portfolio_improves_page.html", _book_context())

        for label in (
            "cash-out",
            "monthly<br>cash flow",
            "payoff",
            "annual tax",
            "room to",
        ):
            self.assertIn(label, html)
        self.assertIn("2 / 10", html)

    def test_portfolio_page_binds_the_real_figures(self):
        html = _render("portfolio_improves_page.html", _book_context())

        # Portfolio total and monthly figures print in full; annual and
        # portfolio-scale ones round to K/M. Both conventions are the design's.
        self.assertIn("$800,000", html)  # total portfolio value, in full
        self.assertIn(
            "$413K", html
        )  # cash-out, from cash_available_summary  # cash-out available, rounded
        # Monthly cash flow today: dscr_cashflow, in full. It was a hardcoded
        # $0 defended by a comment saying the figure had no source; it has one.
        self.assertIn("$1,015", html)
        self.assertNotIn("$1K", html)  # ...never rounded to this
        # The payoff row's two sides are the PORTFOLIO loan's now; the
        # current side has no source, so the row em dashes rather than
        # quoting the primary mortgage's 22 years as the rentals'.
        self.assertNotIn("22 YRS", html)
        self.assertNotIn("About 11 years", html)
        self.assertIn("&mdash;", html)
        self.assertIn("$45K", html)
        self.assertIn("$70K", html)
        # EXSTNGIMPL-288 review: it is LTV on value, not a share of equity.
        # (jane, 2026-09-28, asked for the comma before "qualified".)
        self.assertIn("Tap up to 80% of value, qualified", html)
        self.assertNotIn("80% of equity", html)
        # The engine's single-home saving no longer reaches this page at all;
        # pages 2 and 5 disagreed by $113/mo while both called it cash flow.
        self.assertNotIn("$2,857", html)

    def test_portfolio_page_counts_doors_the_way_page_seven_does(self):
        """EXSTNGIMPL-288 review: the home was counted as a door here.

        dscr_portfolio.door_count is every property; the rentals are
        investment_totals.door_count. A client with a home and four rentals
        read "5 doors" on this page and "4" on the More Doors page.
        """
        portfolio = dscr_book.aggregate(
            [
                _row(is_primary=True, monthly_rent=None),
                _row(address="9 OAK RD", monthly_rent=Decimal("2900")),
                _row(address="4 ELM AVE", monthly_rent=Decimal("2600")),
            ]
        )
        self.assertEqual(portfolio["door_count"], 3)
        self.assertEqual(portfolio["investment_totals"]["door_count"], 2)

        html = _render("portfolio_improves_page.html", _book_context(portfolio))
        self.assertIn("2 doors", html)
        self.assertNotIn("3 doors", html)

    def test_portfolio_page_keeps_the_home_out_of_available_equity(self):
        """"Room to keep buying" was total_equity, home included.

        A DSCR loan cannot reach the primary residence, so its equity is not
        room to buy with. The home's $100K used to be inside this figure.
        """
        portfolio = dscr_book.aggregate(
            [
                _row(is_primary=True, estimated_equity=Decimal("100000")),
                _row(address="9 OAK RD", estimated_equity=Decimal("250000")),
            ]
        )
        self.assertEqual(portfolio["total_equity"], Decimal("350000"))
        self.assertEqual(
            portfolio["investment_totals"]["equity"], Decimal("250000")
        )

        html = _render("portfolio_improves_page.html", _book_context(portfolio))
        self.assertIn("$250K", html)
        self.assertNotIn("$350K", html)

    def test_portfolio_page_never_implies_a_dscr_ratio(self):
        """Rent is NULL, so no ratio may appear. See dscr_book's docstring."""
        html = _render("portfolio_improves_page.html", _book_context()).lower()

        self.assertNotIn("dscr ratio", html)
        self.assertNotIn("coverage ratio", html)
        self.assertNotIn("1.15", html)
        self.assertNotIn("1.41", html)

    def test_snapshot_lists_each_property_once_with_its_figures(self):
        portfolio = dscr_book.aggregate(
            [
                _row(
                    address="88 LAKEVIEW DR\nCOLUMBUS, OH 43221",
                    estimated_value=Decimal("720000"),
                    estimated_equity=Decimal("262000"),
                    is_primary=True,
                    owner_names="",
                ),
                _row(
                    address="1428 MAPLE AVE\nCOLUMBUS, OH 43205",
                    estimated_value=Decimal("410000"),
                    estimated_equity=Decimal("259000"),
                    owner_names="BENNETT PROPERTY GROUP LLC",
                ),
            ]
        )
        html = _render("portfolio_snapshot_page.html", _book_context(portfolio))

        self.assertIn("Primary Residence", html)
        self.assertIn("88 Lakeview Dr".upper(), html)
        self.assertIn("1428 MAPLE AVE", html)
        self.assertIn("COLUMBUS, OH 43205", html)
        self.assertIn("Bennett Property Group LLC", html)
        # Full precision, not $720K -- the design writes these out.
        self.assertIn("$720,000", html)
        self.assertIn("$262,000", html)
        self.assertIn("$410,000", html)
        self.assertIn("3 / 10", html)

    def test_snapshot_prints_no_rent_until_a_rep_captures_it(self):
        """Every rent cell is an em dash while monthly_rent is NULL.

        Builds its own rent-free portfolio: _book_context's default now
        carries rent, so that the cash-flow figures on pages 2 and 5 are real
        rather than em dashes.
        """
        portfolio = dscr_book.aggregate(
            [_row(monthly_rent=None), _row(address="9 OAK RD", monthly_rent=None)]
        )
        html = _render("portfolio_snapshot_page.html", _book_context(portfolio))

        # The header carries a deliberate <br> ("Est<br>Rent/Mo"), so assert on
        # the distinctive half rather than on where the design breaks the line.
        self.assertIn("Rent/Mo", html)
        self.assertIn("—", html)
        # No fabricated rent figure anywhere on the page.
        self.assertNotIn("$2,850", html)

    def test_snapshot_equity_headline_reconciles_with_value_and_debt(self):
        portfolio = dscr_book.aggregate(
            [
                _row(
                    estimated_value=Decimal("2120000"),
                    estimated_equity=Decimal("1142000"),
                )
            ]
        )
        html = _render("portfolio_snapshot_page.html", _book_context(portfolio))

        self.assertIn("$1,142,000", html)
        self.assertIn("$2,120,000 Value", html)
        self.assertIn("$978,000 Debt", html)

    def test_no_page_announces_sample_data_to_the_reader(self):
        """The badge was removed on request. Nothing on the page says "sample".

        With the setting gone too, nothing outside the code distinguishes a
        sampled book from a real one -- deleting SAMPLE_PROPERTIES is the only
        off switch left.
        """
        rows = [dict(row) for row in _PORTFOLIO_ROWS]
        summary = dscr_book.aggregate(rows)
        context = _book_context(summary)
        context["dscr_debts"] = dscr_book.monthly_debt_table({}, summary)

        for page in ("portfolio_snapshot_page.html", "monthly_cost_page.html"):
            html = _render(page, context).lower()
            self.assertNotIn("sample", html)
            self.assertNotIn("not this client", html)

    def test_sample_snapshot_renders_both_tables(self):
        """The regression this fallback exists for: no rows meant no tables."""
        rows = [dict(row) for row in _PORTFOLIO_ROWS]
        summary = dscr_book.aggregate(rows)
        html = _render("portfolio_snapshot_page.html", _book_context(summary))

        self.assertEqual(html.count('class="dscr-prop-card"'), 2)
        self.assertEqual(html.count('class="dscr-figure-card"'), 2)
        # 4 investment rows + 1 total + 1 primary row.
        self.assertEqual(html.count("dscr-figure-row"), 6)
        self.assertIn("$2,850", html)

    def test_cost_page_shows_both_sections_and_the_shares(self):
        html = _render("monthly_cost_page.html", _book_context())

        self.assertIn("Your Personal Debts", html)
        self.assertIn("Your Business &amp; Investment Debts", html)
        self.assertIn("Rental Mortgages (2)", html)
        self.assertIn("$1,888", html)
        self.assertIn("$546,800", html)
        self.assertIn("4 / 10", html)

    def test_cost_page_shares_are_plausible_percentages(self):
        """Guards the fraction-vs-percent bug that printed 2448.8%."""
        import re

        html = _render("monthly_cost_page.html", _book_context())
        percents = [float(m) for m in re.findall(r">(\d+\.?\d*)%<", html)]

        self.assertTrue(percents)
        for value in percents:
            self.assertLessEqual(value, 100.0)

    def test_cost_page_marks_a_section_built_on_partial_data(self):
        html = _render("monthly_cost_page.html", _book_context())
        self.assertIn("Known accounts only", html)

    def test_no_portfolio_suppresses_the_value_header(self):
        """Better no headline than "$0 Total Portfolio Value"."""
        html = _render(
            "portfolio_improves_page.html", _book_context(dscr_book.aggregate([]))
        )

        self.assertNotIn("Total Portfolio Value", html)
        # The comparison rows still render.
        self.assertIn("Highlights", html)


class PitiaIsDerivedFromThePerPropertyExpenses(SimpleTestCase):
    """EXSTNGIMPL-288/313. pitia_current and pitia_new were hardcoded to None
    on the strength of a comment saying PropertyEntry had no tax or insurance
    column. It gained monthly_taxes, monthly_insurance and monthly_hoa
    afterwards; this module simply never read them, so the cash-flow pages
    printed em dashes for every client forever.

    The em dashes must still appear when the expenses are genuinely absent --
    that part was always right.
    """

    RATE = Decimal("0.0675")  # base_rates.dscr

    def _rows(self, **overrides):
        row = {
            "is_primary": False,
            "estimated_value": Decimal("300000"),
            "open_loan_balance": Decimal("180000"),
            "open_loan_payment": Decimal("1000"),
            "monthly_rent": Decimal("2400"),
            "monthly_taxes": Decimal("300"),
            "monthly_insurance": Decimal("100"),
            "monthly_hoa": Decimal("0"),
            "has_hoa": False,
        }
        row.update(overrides)
        return [row]

    def _cashflow(self, rows, rate=None, calculated=None):
        return dscr_book.cashflow_summary(
            dscr_book.aggregate(rows),
            calculated if calculated is not None else {"termGoodLoanSavingsApplied": 360},
            new_loan_rate=self.RATE if rate is None else rate,
        )

    # --- the P, the T, the I and the A ---------------------------------

    def test_pitia_today_is_the_loan_payment_plus_taxes_insurance_and_dues(self):
        cash = self._cashflow(self._rows())
        self.assertEqual(cash["pitia_current"], Decimal("1400"))

    def test_dues_are_counted_when_the_property_has_them(self):
        cash = self._cashflow(
            self._rows(monthly_hoa=Decimal("85"), has_hoa=True)
        )
        self.assertEqual(cash["pitia_current"], Decimal("1485"))

    def test_cash_flow_today_is_rent_less_pitia_and_consumer_debt(self):
        cash = self._cashflow(
            self._rows(),
            calculated={
                "termGoodLoanSavingsApplied": 360,
                "totalNonMortgagePayment": Decimal("400"),
            },
        )
        self.assertEqual(cash["cash_flow_today"], Decimal("600"))  # 2400-1400-400

    # --- absence still reads as absence --------------------------------

    def test_a_missing_tax_figure_leaves_pitia_unknown(self):
        """Not 1100. A PITIA short of its T understates financing and
        overstates every cash-flow figure below it."""
        cash = self._cashflow(self._rows(monthly_taxes=None))
        self.assertIsNone(cash["pitia_current"])
        self.assertIsNone(cash["cash_flow_today"])

    def test_a_missing_insurance_figure_leaves_pitia_unknown(self):
        cash = self._cashflow(self._rows(monthly_insurance=None))
        self.assertIsNone(cash["pitia_current"])

    def test_dues_asserted_but_not_captured_leave_pitia_unknown(self):
        """has_hoa True with no amount is ignorance, not a zero."""
        cash = self._cashflow(self._rows(has_hoa=True, monthly_hoa=None))
        self.assertIsNone(cash["pitia_current"])

    def test_no_dues_is_a_real_zero(self):
        """The control: has_hoa False and no amount must NOT blank the figure."""
        cash = self._cashflow(self._rows(has_hoa=False, monthly_hoa=None))
        self.assertEqual(cash["pitia_current"], Decimal("1400"))

    def test_one_property_missing_an_expense_blanks_the_portfolio(self):
        rows = self._rows() + self._rows(monthly_insurance=None)
        self.assertIsNone(self._cashflow(rows)["pitia_current"])

    # --- the new loan ---------------------------------------------------

    def test_pitia_after_prices_the_new_loan_and_keeps_the_escrow(self):
        """Taxes, insurance and dues follow the properties, not the financing,
        so they are unchanged on the after side."""
        cash = self._cashflow(self._rows())
        new_loan = dscr_book.aggregate(self._rows())["new_loan"]

        self.assertIsNotNone(cash["pitia_new"])
        self.assertEqual(
            cash["pitia_new"] - Decimal("400"),          # less the escrow
            dscr_book._annuity_payment(new_loan, self.RATE, 360),
        )

    def test_without_a_rate_the_after_figure_stays_unknown(self):
        """Rather than amortising the client's loan at a rate nobody chose."""
        cash = dscr_book.cashflow_summary(
            dscr_book.aggregate(self._rows()),
            {"termGoodLoanSavingsApplied": 360},
            new_loan_rate=None,
        )
        self.assertIsNone(cash["pitia_new"])
        self.assertIsNotNone(cash["pitia_current"], "today's figure is unaffected")

    def test_an_empty_portfolio_still_prints_dashes(self):
        cash = self._cashflow([])
        self.assertIsNone(cash["pitia_current"])
        self.assertIsNone(cash["pitia_new"])


class NoLossIsPrintedAsAGainTests(SimpleTestCase):
    """EXSTNGIMPL-288 review item 1, and the gap that let it ship.

    The convention is EXSTNGIMPL-325 4b: a headline figure that is not a
    benefit shows "No benefit at current rates", not a negative number. It
    existed, it was used by user_detail.html and soft_pull_benefits.html, and
    the DSCR book was written without it -- so a client whose refinance costs
    them money read "put another -$330 back in your pocket".

    test_no_negative_benefits.py did not catch it: its repo-wide sweep looks
    for duplicated WORDING, not for ungated figures. These tests render the
    pages against a client the restructure makes worse off and assert that
    nothing on them reads as a saving.
    """

    #: Rents that do not cover a larger loan at a higher rate -- the shape
    #: 283262 has in production, and the one the whole review is about.
    def _losing_context(self):
        portfolio = dscr_book.aggregate(
            [
                _row(
                    address="9 OAK RD",
                    estimated_value=Decimal("400000"),
                    estimated_equity=Decimal("100000"),
                    open_loan_balance=Decimal("300000"),
                    open_loan_payment=Decimal("900"),
                    monthly_rent=Decimal("1500"),
                    monthly_taxes=Decimal("300"),
                    monthly_insurance=Decimal("90"),
                    monthly_hoa=Decimal("0"),
                ),
            ]
        )
        ctx = _book_context(portfolio)
        ctx["dscr_cashflow"] = dscr_book.cashflow_summary(
            portfolio,
            {
                "totalNonMortgagePayment": 200,
                "remainingTermCurrentMortgage": 180,
                "termGoodLoanSavingsApplied": 360,
                "totalInterestToBePaid": 100000,
                "interestWithGoodLoanSavingsApplied": 180000,
            },
            new_loan_rate=Decimal("0.0675"),
        )
        return ctx

    def test_the_shape_really_is_a_loss(self):
        """Guards the fixture: if this stops being negative the rest is void."""
        c = self._losing_context()["dscr_cashflow"]
        self.assertLess(c["cash_flow_delta"], 0)
        # years_off and interest_never_paid are unknown for every client now,
        # not merely for this one -- see CashflowSummaryTests.
        self.assertIsNone(c["years_off"])
        self.assertIsNone(c["interest_never_paid"])

    #: Classes the design uses to mean "this is the good column".
    SAVINGS_CLASSES = (
        "monthly-expenses-flex-cell--savings-blue",
        "text-accent-blue",
        "dscr-unlocked-value",
        "monthly-page-title",
        "chart-value",
        "freeup-amount",
        "dscr-tax-more",
    )

    def _savings_elements(self, html):
        """Every element whose class marks it as a benefit, with its text."""
        found = []
        pattern = r'<(\w+)([^>]*class="[^"]*"[^>]*)>(.*?)</\1>'
        for m in re.finditer(pattern, html, re.S):
            attrs, inner = m.group(2), m.group(3)
            if any(c in attrs for c in self.SAVINGS_CLASSES):
                found.append(re.sub(r"<[^>]+>", "", inner))
        return found

    def test_no_negative_is_presented_as_a_saving(self):
        """The rule, stated as the design states it: not that a negative never
        appears -- the equation rows must still add up, and rent minus a bigger
        PITIA really is negative -- but that nothing negative wears the
        styling that means "this is what you gain".
        """
        ctx = self._losing_context()
        for page in (
            "portfolio_improves_page",
            "monthly_cost_page",
            "cash_flow_page",
            "payoff_page",
            "more_doors_page",
            "tax_deduction_page",
            "cash_available_page",
        ):
            html = _render(f"{page}.html", ctx)
            for text in self._savings_elements(html):
                with self.subTest(page=page, text=text.strip()[:40]):
                    # -$330 and $-330 both reached a client PDF: |money
                    # renders the first, a bare "$" before floatformat the
                    # second.
                    self.assertNotRegex(text, r"-\s*\$[\d,]")
                    self.assertNotRegex(text, r"\$\s*-[\d,]")
                    self.assertNotRegex(text, r"-[\d.]+\s*YRS")

    def test_a_negative_level_still_prints_where_the_row_needs_it(self):
        """The counterpart: suppressing it would break the arithmetic.

        Page 5 shows rent - PITIA - consumer debt = cash flow. With a PITIA
        above the rent that total is negative, and a row that hides it asks
        the reader to accept a subtraction that does not work.
        """
        ctx = self._losing_context()
        self.assertLess(ctx["dscr_cashflow"]["cash_flow_new"], 0)
        html = _render("cash_flow_page.html", ctx)
        self.assertIn("NEW CASH", html)
        self.assertRegex(html, r"-\$9\d\d")

    def test_the_losing_pages_say_so_instead(self):
        """The figure is replaced by words, not merely hidden."""
        ctx = self._losing_context()
        wording = render_to_string("partials/_no_benefit.html").strip()
        # Not payoff_page: with years_off unknown the page cannot say there
        # is no benefit either, so it shows the em dash. "No benefit" is a
        # claim, and an unknown is not one. EXSTNGIMPL-288 review.
        for page in ("portfolio_improves_page", "monthly_cost_page",
                     "cash_flow_page"):
            with self.subTest(page=page):
                self.assertIn(wording, _render(f"{page}.html", ctx))
        self.assertNotIn(wording, _render("payoff_page.html", ctx))

    def test_the_before_after_block_still_renders_and_states_the_loss(self):
        """It is shown, and it says which way the figure went.

        The review asked for this block to be HIDDEN when the page's argument
        fails. Vlad reversed that on 2026-10-13: hiding it leaves roughly
        250px of blank sheet where the card was, which reads as a broken page
        rather than as an absent benefit.

        So the card renders either way and only the ARROW changes. The two
        levels beside it are facts and print regardless; an up arrow in the
        savings type is the only part that makes a claim, so when the change
        is not a gain it turns around, loses the savings styling, and says
        "less" / "years longer" rather than carrying a minus sign into a
        column the design paints as the win.
        """
        ctx = self._losing_context()
        for page in ("cash_flow_page", "payoff_page"):
            html = _render(f"{page}.html", ctx)
            arrow = re.search(r'<p class="chart-value[^"]*">(.*?)</p>', html, re.S)
            with self.subTest(page=page):
                self.assertIn("statistics-card-wrapper", html)
                self.assertIn("chart-value--muted", html)
                self.assertIsNotNone(arrow)
                # Never the direction that means "improved".
                self.assertNotIn("&uarr;", arrow.group(1))
                if page == "cash_flow_page":
                    # A real figure: the delta is the portfolio's own.
                    self.assertIn("&darr;", arrow.group(1))
                    self.assertIn("less", arrow.group(1))
                else:
                    # EXSTNGIMPL-288 review: the payoff arrow measured against
                    # the primary mortgage's term. With that gone the page
                    # cannot say which way the term moved, so it says nothing
                    # rather than guessing a direction.
                    self.assertIn("&mdash;", arrow.group(1))

    def test_a_benefiting_client_keeps_the_original_arrow(self):
        """The reversal must not flatten the positive case."""
        ctx = self._losing_context()
        base = ctx["dscr_cashflow"]
        ctx["dscr_cashflow"] = dict(base, cash_flow_delta=Decimal("450"))
        html = _render("cash_flow_page.html", ctx)
        arrow = re.search(r'<p class="chart-value[^"]*">(.*?)</p>', html, re.S).group(1)
        self.assertIn("&uarr;", arrow)
        self.assertIn("$450", arrow)
        self.assertNotIn("chart-value--muted", html)

    def test_no_change_is_not_dressed_as_a_reduction(self):
        """Zero is "no change", not "$0 less"."""
        ctx = self._losing_context()
        base = ctx["dscr_cashflow"]
        ctx["dscr_cashflow"] = dict(base, cash_flow_delta=Decimal("0"))
        arrow = re.search(
            r'<p class="chart-value[^"]*">(.*?)</p>',
            _render("cash_flow_page.html", ctx),
            re.S,
        ).group(1)
        self.assertIn("no change", arrow)
        self.assertNotIn("less", arrow)

    def test_a_winning_client_still_sees_the_figures(self):
        """The gate must not swallow a real benefit."""
        ctx = _book_context()
        c = ctx["dscr_cashflow"]
        self.assertGreater(c["cash_flow_delta"], 0)
        html = _render("portfolio_improves_page.html", ctx)
        self.assertIn("Eliminate your most expensive debt, save every month", html)
        self.assertNotIn(
            render_to_string("partials/_no_benefit.html").strip() + "</p>", html
        )


class AnUncapturedLienIsNotZeroTests(SimpleTestCase):
    """EXSTNGIMPL-288 review, Salvador on dscr_book.py:161-164.

    `_total` skips a row with no figure and sums the rest. For a LIEN that is
    the wrong rule: a rental whose balance was never captured counts as $0,
    the portfolio's liens come out low, and the cash-out comes out high. It
    errs in the borrower's favour, which is the direction that matters on a
    page telling someone what they can take out.

    `_escrow` has been all-or-nothing from the start for exactly this reason;
    liens now follow the same rule.
    """

    def _row(self, **kw):
        base = dict(
            address="9 OAK RD",
            estimated_value=Decimal("400000"),
            estimated_equity=Decimal("100000"),
            open_loan_balance=Decimal("300000"),
            open_loan_payment=Decimal("1800"),
            monthly_rent=Decimal("2600"),
            owner_names="LLC",
            property_type="SFR",
            is_primary=False,
            monthly_taxes=Decimal("300"),
            monthly_insurance=Decimal("90"),
            monthly_hoa=Decimal("0"),
        )
        base.update(kw)
        return base

    def test_the_strict_total_refuses_a_gap(self):
        rows = [{"v": Decimal("1")}, {"v": None}]
        self.assertEqual(dscr_book._total(rows, "v"), Decimal("1"), "lenient sums")
        self.assertIsNone(dscr_book._total_strict(rows, "v"), "strict refuses")

    def test_an_empty_set_is_unknown_not_zero(self):
        self.assertIsNone(dscr_book._total_strict([], "v"))

    def test_a_complete_set_still_totals(self):
        rows = [{"v": Decimal("2")}, {"v": Decimal("3")}]
        self.assertEqual(dscr_book._total_strict(rows, "v"), Decimal("5"))

    def test_a_real_zero_balance_is_not_a_gap(self):
        """A rental owned outright has a $0 lien, which is a figure."""
        p = dscr_book.aggregate(
            [self._row(), self._row(address="4 ELM", open_loan_balance=Decimal("0"))]
        )
        self.assertEqual(p["investment_liens"], Decimal("300000"))
        self.assertIsNotNone(p["cash_out_gross"])

    def test_one_uncaptured_lien_takes_the_cash_figures_with_it(self):
        p = dscr_book.aggregate(
            [self._row(), self._row(address="4 ELM", open_loan_balance=None)]
        )
        self.assertIsNone(p["investment_liens"])
        self.assertIsNone(p["cash_out_gross"])
        # ...and the loan itself is unaffected: it is value x LTV, and the
        # values are all present.
        self.assertEqual(p["new_loan"], Decimal("640000.00"))

        cash = dscr_book.cash_available_summary(p, {"nonMortgageBalance": 50000})
        for key in ("existing_lien", "payoffs", "cash_in_hand"):
            with self.subTest(key=key):
                self.assertIsNone(cash[key])

        # Page 7's doors are bought with that cash, so they go too.
        self.assertIsNone(dscr_book.expansion_summary(p, cash)["doors_affordable"])

    def test_the_old_behaviour_overstated_the_cash_out(self):
        """Pins the size of what this guard prevents.

        Two $400,000 rentals, one lien of $300,000 captured and one not. The
        lenient total called the portfolio's liens $300,000, so the cash-out
        read $340,000. Had the second lien matched the first, the real figure
        was $40,000 -- $300,000 of cash offered that does not exist.
        """
        rows = [
            self._row(),
            self._row(address="4 ELM", open_loan_balance=Decimal("300000")),
        ]
        complete = dscr_book.aggregate(rows)
        self.assertEqual(complete["cash_out_gross"], Decimal("40000.00"))

        rows[1]["open_loan_balance"] = None
        lenient_liens = dscr_book._total(rows, "open_loan_balance")
        self.assertEqual(lenient_liens, Decimal("300000"), "what _total would say")
        overstatement = (
            complete["new_loan"] - lenient_liens
        ) - complete["cash_out_gross"]
        self.assertEqual(overstatement, Decimal("300000.00"))

    def test_an_unknown_lien_total_is_not_floored_to_zero(self):
        """The negative clamp must not reinstate the overstatement.

        `if cash_out < 0: cash_out = 0` would raise on None, and "fixing" it
        by flooring would print $0 of cash-out as though measured.
        """
        p = dscr_book.aggregate(
            [self._row(address="4 ELM", open_loan_balance=None)]
        )
        self.assertIsNone(p["cash_out_gross"])

    def test_payments_follow_the_same_rule(self):
        """An uncaptured payment understates the monthly obligation."""
        p = dscr_book.aggregate(
            [self._row(), self._row(address="4 ELM", open_loan_payment=None)]
        )
        self.assertIsNone(p["investment_totals"]["loan_payment"])

    def test_a_missing_payment_takes_the_whole_cash_flow_chain_with_it(self):
        """Salvador, on the payment side of the same defect.

        A rental with no open_loan_payment used to drop out of the P&I sum,
        so pitia_current came out low and every figure built on it came out
        high -- in the direction that flatters the refinance. _escrow sits
        right beside it in pitia_current and has always been all-or-nothing,
        so PITIA was half strict and half lenient: the taxes half refused to
        guess and the P&I half quietly did.

        These are the four figures he names, plus the PITIA they come from.
        """
        rows = [self._row(), self._row(address="4 ELM")]
        complete = dscr_book.cashflow_summary(
            dscr_book.aggregate(rows), _CALC, new_loan_rate=Decimal("0.0675")
        )
        for key in (
            "pitia_current",
            "properties_clearing",
            "cash_flow_today",
            "cash_flow_delta",
            "buying_power",
        ):
            with self.subTest(key=key, state="complete"):
                self.assertIsNotNone(complete[key], "guards the fixture")

        rows[1]["open_loan_payment"] = None
        degraded = dscr_book.cashflow_summary(
            dscr_book.aggregate(rows), _CALC, new_loan_rate=Decimal("0.0675")
        )
        for key in (
            "pitia_current",
            "properties_clearing",
            "cash_flow_today",
            "cash_flow_delta",
            "buying_power",
        ):
            with self.subTest(key=key, state="one payment missing"):
                self.assertIsNone(degraded[key])

    def test_pitia_is_strict_on_both_halves(self):
        """Neither half may carry the equation on its own.

        The point of the complaint: escrow refusing while P&I guessed meant
        the two halves of one figure disagreed about what to do with a gap.
        """
        rows = [self._row(), self._row(address="4 ELM")]
        self.assertIsNotNone(
            dscr_book.aggregate(rows)["investment_totals"]["escrow"],
            "fixture has taxes, insurance and dues",
        )
        # Drop the escrow half.
        rows[1]["monthly_taxes"] = None
        self.assertIsNone(dscr_book.aggregate(rows)["investment_totals"]["escrow"])
        # Restore it and drop the P&I half instead.
        rows[1]["monthly_taxes"] = Decimal("300")
        rows[1]["open_loan_payment"] = None
        totals = dscr_book.aggregate(rows)["investment_totals"]
        self.assertIsNotNone(totals["escrow"])
        self.assertIsNone(totals["loan_payment"])

    def test_the_snapshot_page_totals_stay_lenient(self):
        """Value and equity are listed per property, so a short total is
        visible on the page beside the rows that make it. Only the consumed
        figures are strict."""
        p = dscr_book.aggregate(
            [self._row(), self._row(address="4 ELM", estimated_value=None)]
        )
        self.assertEqual(p["investment_totals"]["value"], Decimal("400000"))
