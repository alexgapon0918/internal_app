"""The email says the true thing about the client's own program.

EXSTNGIMPL-337. The Main Email was the last document resolving its copy by
falling back to VA, so a HELOC, Conventional or unset-level client was told to
use a VA loan they do not hold. jane supplied Conventional and DSCR copy
(comment 17177) and settled the mapping (17181): "we got VA version as
default. FHA and Conventional would be the same."

    level 1, 2      VA        today's wording, unchanged
    level 3         FHA   \\
    level 4, 6, 7   ...    >  jane's Conventional copy
    NULL            ...   /
    level 5         DSCR      jane's DSCR copy

Rendered, not source-scanned. The bug being prevented is a client reading the
wrong sentence, and only a render shows which sentence a level actually gets.

On the DSCR portfolio guards: production has 1 DSCR client and 0 property rows
against them, so `portfolio_summary` returns None for everyone today. The
tests below cover both states deliberately -- the no-doors case is what ships,
and the with-doors case is what jane's copy was written for. Neither is
hypothetical: one is today, the other is the day property data lands.
"""

import datetime
import re
from decimal import Decimal

from django.template.loader import render_to_string
from django.test import TestCase

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
)
from sales_app.dscr_email import portfolio_summary
from sales_app.figures import with_display
from sales_app.models import PropertyEntry
from sales_app.print_copy import build_print_copy_context

VA_LEVELS = (LEVEL_CASHOUT, LEVEL_IRRRL)
CONVENTIONAL_LEVELS = (LEVEL_FHA, LEVEL_HELOC, LEVEL_CONVENTIONAL, LEVEL_PURCHASE, None)


class _Person:
    first_name = "dana"
    last_name = "reyes"
    user_id = 9601


def _render(level, **extra):
    """The email as sent, for a client at `level`."""
    context = {
        "user": _Person(),
        "email_greeting": "Good Evening",
        "payment_date_options": [{"value": "2026-12-01", "display": "December 1st"}],
        "payoff_timeline": "11 Years instead of 26",
        "show_effective_rate_benefit": True,
        "has_cognito_account": False,
        "loan_officer_name": "Sam",
        "nmls_officer_name": "George Kartozia",
        "loan_officer_nmls": "1472265",
        "calculated_data": with_display(
            {
                "calculatedData": {
                    "paymentReduction": 2353,
                    "effectiveRateWithGoodLoan": "4.49%",
                    "totalMonthlySavingsWithTaxes": 2560,
                    "potentialTaxBenefitsStartingFirstYear": 18983,
                    "totalAvailableCashOut": 398360,
                    "totalAvailableEquity": 226000,
                    "nonMortgageBalance": 57884,
                    "totalMonthlyPayment": 5000,
                    "revolvingDebt": 21000,
                },
                "financialData": {"mortgageMonthlyPayment": 1761},
            }
        ),
    }
    context.update(build_print_copy_context(level))
    context.update(extra)
    return render_to_string("email_template.html", context)


class ProgramSelectionTests(TestCase):
    databases = ["default"]

    def test_va_levels_still_get_the_va_email(self):
        for level in VA_LEVELS:
            with self.subTest(level=level):
                html = _render(level)
                self.assertIn("becoming debt-free faster", html)
                # The two sentences jane added only to the Conventional draft.
                self.assertNotIn("in equity", html)
                self.assertNotIn("biggest single drag", html)

    def test_every_other_non_dscr_level_gets_janes_conventional_copy(self):
        for level in CONVENTIONAL_LEVELS:
            with self.subTest(level=level):
                html = _render(level)
                self.assertIn("$226,000 in equity", html)
                self.assertIn("biggest single drag on your file", html)

    def test_the_equity_sentence_names_the_clients_own_program(self):
        # "...gives us the room to do this on a home loan" -- never "VA loan"
        # for a client who does not hold one, which is the whole ticket.
        for level in CONVENTIONAL_LEVELS:
            with self.subTest(level=level):
                html = _render(level)
                self.assertIn("to do this on a home loan", html)

    def test_no_non_va_client_is_told_about_a_va_loan(self):
        for level in CONVENTIONAL_LEVELS + (LEVEL_DSCR,):
            with self.subTest(level=level):
                self.assertNotIn("VA", _render(level))

    def test_dscr_gets_the_landlord_email(self):
        html = _render(LEVEL_DSCR)
        self.assertIn("qualifies on the leases, not on you", html)
        self.assertIn("consumer and business debt", html)
        self.assertIn("Cash at Closing", html)
        # And not the homeowner one.
        self.assertNotIn("becoming debt-free faster", html)

    def test_the_process_sentences_switch_for_dscr(self):
        self.assertIn("no interruption to your tenants", _render(LEVEL_DSCR))
        self.assertIn(
            "minimal impact on your daily schedule", _render(LEVEL_CONVENTIONAL)
        )

    def test_every_level_still_gets_the_shared_tail(self):
        for level in VA_LEVELS + CONVENTIONAL_LEVELS + (LEVEL_DSCR,):
            with self.subTest(level=level):
                html = _render(level)
                self.assertIn("client dashboard", html)
                self.assertIn("NMLS # is 1472265", html)
                self.assertIn("Best, Sam", html)
                self.assertIn("escrow refund check", html)


class DscrPortfolioTests(TestCase):
    """The portfolio paragraphs, in both the state that ships and the one jane wrote for."""

    databases = ["default"]
    # Its own id, not _Person's: these two classes must not be able to see
    # each other's rows.
    UID = 9602

    def setUp(self):
        # The suite runs against a SHARED test database that is preserved
        # between runs ("Using existing test database"). A run that dies
        # mid-test can leave property_entries behind, and a stale row here
        # would turn test_no_doors_means_no_portfolio green-to-red at random.
        # Cheaper to clear than to debug a fortnight later.
        PropertyEntry.objects.filter(user_id=self.UID).delete()

    def test_no_doors_means_no_portfolio(self):
        self.assertIsNone(portfolio_summary(self.UID, 3239))

    def test_the_primary_home_is_not_a_door(self):
        # EXSTNGIMPL-313 marks the client's own home. Counting it would add a
        # rent they do not collect.
        PropertyEntry.objects.create(
            user_id=self.UID,
            address="1 Own St",
            address_normalized="1 own st",
            is_primary=True,
            monthly_rent=Decimal("0"),
            fetched_at=datetime.datetime.now(),
        )
        self.assertIsNone(portfolio_summary(self.UID, 3239))

    def _doors(self, n=4, rent="1559", payment="0"):
        for i in range(n):
            # address_normalized carries the table's unique key with
            # user_id, so it has to differ per row.
            PropertyEntry.objects.create(
                user_id=self.UID,
                address=f"{i} Rental Rd",
                address_normalized=f"{i} rental rd",
                is_primary=False,
                monthly_rent=Decimal(rent),
                open_loan_payment=Decimal(payment),
                fetched_at=datetime.datetime.now(),
            )

    def test_doors_rent_and_retained_cash_flow(self):
        self._doors(4, rent="1559")
        summary = portfolio_summary(self.UID, 4850)
        self.assertEqual(summary["doors"], 4)
        self.assertEqual(summary["gross_rent"], Decimal("6236"))
        self.assertEqual(summary["net_of_mortgages"], Decimal("6236"))
        self.assertEqual(summary["retained"], Decimal("1386"))

    def test_a_portfolio_that_loses_money_says_so(self):
        # Negative retained cash flow is the client this product is for.
        # Suppressing it would repeat EXSTNGIMPL-325 4b.
        self._doors(2, rent="800")
        self.assertLess(portfolio_summary(self.UID, 4850)["retained"], 0)

    def test_the_email_quotes_the_doors_when_they_exist(self):
        self._doors(4, rent="1559")
        html = _render(
            LEVEL_DSCR,
            dscr_portfolio=portfolio_summary(self.UID, 3239),
            yearly_non_deductible_interest=29540,
        )
        self.assertIn("ran your 4 doors", html)
        self.assertIn("$6,236", html)
        self.assertIn("Monthly Cash Flow", html)
        self.assertIn("$29,540 a year", html)

    def test_the_email_says_nothing_about_doors_when_there_are_none(self):
        # What every DSCR client gets today. The email must still read as a
        # finished email, not one with holes in it.
        html = _render(LEVEL_DSCR, dscr_portfolio=None)
        # Her rhetorical "the number of doors you own?" stays -- it asks a
        # question rather than quoting a figure. What must not appear is any
        # claim about how many doors there are or what they collect.
        self.assertNotIn("ran your", html)
        self.assertNotIn("clear <strong>", html)
        self.assertNotIn("walking out of your rent", html)
        self.assertIn("Monthly Cash Flow", html)
        self.assertIn("reviewed your file this morning", html)
        self.assertIn("$398,360", html)
        self.assertIn("qualifies on the leases", html)

    def test_the_tax_paragraph_is_skipped_with_no_interest_figure(self):
        html = _render(LEVEL_DSCR, dscr_portfolio=None)
        self.assertNotIn("no deduction attached", html)


class BookEmailTests(TestCase):
    """The Book Email's one program-specific line, rendered.

    "I'm one of the {VA }Credit Analysts here at GoodLoan". Guarded in 1af42b0
    but the view did not build the copy context until 2026-09-10, so the guard
    read False for everyone and VA borrowers lost their own wording. Asserted
    per level here because the structural guard in test_print_copy cannot see
    which branch a level actually takes.
    """

    databases = ["default"]

    @staticmethod
    def _render(level):
        context = {
            "user": _Person(),
            "render_name": "Sam",
            "purchase_date_year": 2019,
            "user_phone_number": "+1 (202) 902-7824",
            "calculated_data": {"financialData": {"lender": "ACME LENDING"}},
        }
        context.update(build_print_copy_context(level))
        return render_to_string("book_email_template.html", context)

    def test_a_va_client_is_told_a_va_analyst(self):
        for level in VA_LEVELS:
            with self.subTest(level=level):
                self.assertIn("VA Credit Analysts", self._render(level))

    def test_nobody_else_is(self):
        for level in CONVENTIONAL_LEVELS + (LEVEL_DSCR,):
            with self.subTest(level=level):
                html = self._render(level)
                self.assertIn("Credit Analysts", html)
                self.assertNotIn("VA Credit Analysts", html)

    def test_no_level_loses_the_sentence_entirely(self):
        # The failure mode of an unset print_variant was not a crash -- the
        # sentence still read fine, just without "VA". So assert the sentence
        # survives for everyone as well as who gets the "VA".
        for level in VA_LEVELS + CONVENTIONAL_LEVELS + (LEVEL_DSCR,):
            with self.subTest(level=level):
                self.assertIn("here at GoodLoan", self._render(level))


class NoColumnCanVanishTests(TestCase):
    """A benefits table must have the same columns whatever the data.

    Two different failures hide in that, and this class separates them:

    1. The column count must not depend on the data. A missing column reads as
       an oversight and cannot be told from a bug; an em dash says "we do not
       know this one", which is the truth. Same distinction the benefit cards
       draw in EXSTNGIMPL-325 4b.
    2. Header and body must stay in step. A guard placed on one row and not
       the other silently shifts every figure one column left, which is worse
       than a missing column because each number then sits under someone
       else's heading.

    Asserted by rendering, across the states that actually occur, rather than
    by reading the template: the bug was a guard that behaved differently on
    two rows, and only a render puts the two counts side by side.
    """

    databases = ["default"]

    def _cell_counts(self, level, **extra):
        html = _render(level, **extra)
        table = re.search(r"<table[^>]*>(.*?)</table>", html, re.DOTALL)
        self.assertIsNotNone(table, "the body should render a benefits table")
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table.group(1), re.DOTALL)
        self.assertEqual(len(rows), 2, "one header row and one body row")
        return (
            len(re.findall(r"<th\b", rows[0])),
            len(re.findall(r"<td\b", rows[1])),
        )

    def test_dscr_always_shows_five_columns(self):
        """Including Monthly Cash Flow, which is what jane found missing."""
        for label, extra in (
            ("no portfolio on file", {"dscr_portfolio": None}),
            (
                "portfolio on file",
                {
                    "dscr_portfolio": {
                        "doors": 4,
                        "gross_rent": 6236,
                        "mortgage_payments": 0,
                        "net_of_mortgages": 6236,
                        "retained": 1386,
                        "consumer_debt_payment": 4850,
                    }
                },
            ),
        ):
            with self.subTest(label):
                headers, cells = self._cell_counts(LEVEL_DSCR, **extra)
                self.assertEqual(headers, 5, "DSCR's table has five columns")
                self.assertEqual(cells, headers, "header and body out of step")

    def test_the_cash_flow_column_is_named_in_every_state(self):
        for extra in (
            {"dscr_portfolio": None},
            {
                "dscr_portfolio": {
                    "doors": 4,
                    "retained": 1386,
                    "net_of_mortgages": 6236,
                }
            },
        ):
            with self.subTest(extra=bool(extra["dscr_portfolio"])):
                self.assertIn("Monthly Cash Flow", _render(LEVEL_DSCR, **extra))

    def test_an_unknown_cash_flow_reads_as_unknown_not_as_zero(self):
        """$0 would be a claim about the portfolio. We have no rent data at
        all -- zero property rows in production carry a monthly_rent -- so the
        honest answer is that we do not know."""
        html = _render(LEVEL_DSCR, dscr_portfolio=None)
        table = re.search(r"<table[^>]*>(.*?)</table>", html, re.DOTALL).group(1)
        self.assertIn("—", table)
        self.assertNotIn("$0", table)

    def test_a_known_cash_flow_is_printed(self):
        html = _render(
            LEVEL_DSCR,
            dscr_portfolio={"doors": 4, "retained": 1386, "net_of_mortgages": 6236},
        )
        self.assertIn("$1,386", html)

    def test_the_other_emails_keep_their_columns_too(self):
        """The VA and Conventional bodies share one table whose first column
        rotates between Effective Rate and Cash Available. It rotates the
        HEADER and the CELL together -- assert that it stays that way."""
        for level in VA_LEVELS + CONVENTIONAL_LEVELS:
            for show_rate in (True, False):
                with self.subTest(level=level, effective_rate=show_rate):
                    headers, cells = self._cell_counts(
                        level, show_effective_rate_benefit=show_rate
                    )
                    self.assertEqual(headers, 5)
                    self.assertEqual(cells, headers)
