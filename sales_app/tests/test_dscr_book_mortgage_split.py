"""The DSCR book must not bill one mortgage to two sections.

EXSTNGIMPL-288, applying what EXSTNGIMPL-313 established.

313's defect was mortgageOverallBalance + mortgageHighestBalance: two names for
one set of loans, so the client's largest mortgage printed twice and carried a
4x payment reduction and an 11.9x leftover-debt figure downstream. That pair is
gone (EXSTNGIMPL-333).

The book's debt table has two mortgage sources, and they are two VENDORS
describing the same loans:

    mortgageOverallBalance  the credit report's total, summed over real-estate
                            tradelines, which the report lists flat -- rentals
                            alongside the home, nothing marking which is which
    property_entries        Pre-Fi's Properties[], the only source that groups
                            loans by property

Taking the personal row from one and the business row from the other bills the
same loan twice whenever a rental is inside the credit total. Measured over
production on 2026-09-14; the per-client figures are on EXSTNGIMPL-288 rather
than here, being real client IDs beside their mortgage balances.

For a client with a home and a rental the credit total tracked the PRIMARY
alone; for a client with rentals and no home on file it tracked the RENTAL
alone. No rule holds for both -- which is Zaur's finding on 313, that the
split is not derivable from the credit report. These tests pin the resolution:
when property rows exist both figures come from THEM, because one source
cannot overlap itself.

The function lives in sales_app.dscr (EXSTNGIMPL-288 review): the DSCR
projection rules on EXSTNGIMPL-299 need the same split, and a second copy is
how the two would drift apart.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app import dscr_book
from sales_app.dscr import split_mortgage_by_use
from sales_app.dscr_book import monthly_debt_table

FIN = {
    "mortgageOverallBalance": 343466,
    "mortgageMonthlyPayment": 2100,
    "helocSecondMortgageBalance": 0,
    "helocSecondMortgageMonthlyPayment": 0,
    "revolvingDebt": 5000,
    "revolvingDebtMonthlyPayment": 150,
    "installmentDebt": 0,
    "installmentTotalMonthlyPayment": 0,
    "autoLoanTotalBalance": 0,
    "autoLoanMaxPayment": 0,
}


def _prop(is_primary=False, balance="0", payment="0", value="400000", address="1 ST"):
    """None for balance/payment means the figure was never captured."""
    return {
        "address": address,
        "estimated_value": Decimal(value),
        "estimated_equity": Decimal("0"),
        "open_loan_balance": None if balance is None else Decimal(balance),
        "open_loan_payment": None if payment is None else Decimal(payment),
        "monthly_rent": None,
        "owner_names": None,
        "property_type": None,
        "is_primary": is_primary,
    }


class SplitTests(SimpleTestCase):
    def test_both_figures_come_from_the_property_rows(self):
        """A home and a small rental, the first production shape.

        The credit total tracks the home, so subtracting the rental out of it
        would have cut the rental's balance off a loan the client really owes.
        The balances below are that client's, rounded into this fixture; the
        client ID is on EXSTNGIMPL-288.
        """
        portfolio = dscr_book.aggregate([
            _prop(is_primary=True, balance="825898", payment="4200"),
            _prop(balance="24046", payment="210", address="9 OAK RD"),
        ])
        primary, rental = split_mortgage_by_use(
            {"mortgageOverallBalance": 826341, "mortgageMonthlyPayment": 4210},
            portfolio,
        )
        self.assertEqual(primary["balance"], Decimal("825898"))
        self.assertEqual(rental["balance"], Decimal("24046"))

    def test_a_rental_only_client_shows_nothing_against_the_home(self):
        """One rental, no home on file, and the credit total IS that rental.

        The second production shape. Reading the personal row from the credit
        total would print the same balance in both sections -- double the
        client's real mortgage debt.
        """
        portfolio = dscr_book.aggregate([_prop(balance="343455", payment="2090")])
        primary, rental = split_mortgage_by_use(FIN, portfolio)
        self.assertEqual(primary["balance"], Decimal("0"))
        self.assertEqual(rental["balance"], Decimal("343455"))

    def test_no_property_rows_falls_back_to_the_credit_total(self):
        """What the book has always done, and the only case with no split to
        make. There is no rental row to draw."""
        primary, rental = split_mortgage_by_use(FIN, dscr_book.aggregate([]))
        self.assertEqual(primary["balance"], Decimal("343466"))
        self.assertIsNone(rental["balance"])

    def test_a_rental_only_portfolio_shows_no_home_loan(self):
        """Both figures come from the property rows once any exist, so a
        client with rentals and no primary row shows $0 against the home --
        which is true: they have no home recorded."""
        portfolio = dscr_book.aggregate([_prop(balance="520000", payment="3223")])
        primary, rental = split_mortgage_by_use(FIN, portfolio)
        self.assertEqual(primary["balance"], Decimal("0"))
        self.assertEqual(rental["balance"], Decimal("520000"))

    def test_a_portfolio_of_only_the_home_draws_no_rental_row(self):
        portfolio = dscr_book.aggregate([
            _prop(is_primary=True, balance="343466", payment="2100")
        ])
        primary, rental = split_mortgage_by_use(FIN, portfolio)
        self.assertEqual(primary["balance"], Decimal("343466"))
        self.assertIsNone(rental["balance"])


class DebtTableTests(SimpleTestCase):
    def _rows(self, table):
        return {
            row["label"]: row
            for section in table["sections"]
            for row in section["rows"]
        }

    def test_a_rental_only_client_is_not_billed_twice(self):
        portfolio = dscr_book.aggregate([_prop(balance="343455", payment="2090")])
        rows = self._rows(monthly_debt_table(FIN, portfolio))
        mortgage = (
            rows["Primary Mortgage"]["balance"] + rows["Rental Mortgages (1)"]["balance"]
        )
        self.assertEqual(mortgage, Decimal("343455"))

    def test_the_primary_row_still_leads_the_personal_section(self):
        portfolio = dscr_book.aggregate([_prop(balance="343455", payment="2090")])
        personal = monthly_debt_table(FIN, portfolio)["sections"][0]
        self.assertEqual(personal["rows"][0]["label"], "Primary Mortgage")

    def test_the_table_total_is_not_inflated(self):
        """What a reader checks: the sections add up to the debt on file.
        $343,455 of mortgage plus $5,000 revolving."""
        portfolio = dscr_book.aggregate([_prop(balance="343455", payment="2090")])
        table = monthly_debt_table(FIN, portfolio)
        self.assertEqual(table["total_balance"], Decimal("348455"))

    def test_the_personal_section_keeps_its_other_rows(self):
        portfolio = dscr_book.aggregate([_prop(balance="343455", payment="2090")])
        labels = [r["label"] for r in monthly_debt_table(FIN, portfolio)["personal"]["rows"]]
        self.assertEqual(
            labels,
            ["Primary Mortgage", "HELOC / Second Mortgage", "Revolving",
             "Installment", "Car"],
        )


class AnUnknownHomeBalanceIsNotZeroTests(SimpleTestCase):
    """EXSTNGIMPL-288 review: `or Decimal("0")` flattened two different facts.

    "This client has no home on file" and "this client has a home whose lien
    nobody has captured" both came out as $0 against the Primary Mortgage row.
    The first is true. The second prints a mortgaged house as owned outright
    and quietly understates the total underneath it -- which is the same class
    of defect as _escrow's, and _escrow was written all-or-nothing to avoid
    exactly this.
    """

    def _portfolio(self, **primary_overrides):
        rental = {
            "address": "9 OAK RD",
            "estimated_value": Decimal("400000"),
            "estimated_equity": Decimal("100000"),
            "open_loan_balance": Decimal("300000"),
            "open_loan_payment": Decimal("1800"),
            "monthly_rent": Decimal("2600"),
            "owner_names": "Bennett Property Group LLC",
            "property_type": "SFR",
            "is_primary": False,
        }
        primary = dict(rental, address="HOME", is_primary=True, monthly_rent=None)
        primary.update(primary_overrides)
        return dscr_book.aggregate([primary, rental])

    def test_a_home_with_no_captured_balance_is_unknown_not_zero(self):
        primary, _ = split_mortgage_by_use(
            FIN, self._portfolio(open_loan_balance=None, open_loan_payment=None)
        )
        self.assertIsNone(primary["balance"])
        self.assertIsNone(primary["payment"])

    def test_no_home_on_file_is_still_a_real_zero(self):
        """The case the old `or` got right, and which must keep working."""
        rental_only = dscr_book.aggregate(
            [
                {
                    "address": "9 OAK RD",
                    "estimated_value": Decimal("400000"),
                    "estimated_equity": Decimal("100000"),
                    "open_loan_balance": Decimal("300000"),
                    "open_loan_payment": Decimal("1800"),
                    "monthly_rent": Decimal("2600"),
                    "owner_names": "LLC",
                    "property_type": "SFR",
                    "is_primary": False,
                }
            ]
        )
        primary, rental = split_mortgage_by_use(FIN, rental_only)
        self.assertEqual(primary["balance"], Decimal("0"))
        self.assertEqual(primary["payment"], Decimal("0"))
        self.assertEqual(rental["balance"], Decimal("300000"))

    def test_a_genuine_zero_balance_survives(self):
        """A home owned outright is 0, and must not become an em dash."""
        primary, _ = split_mortgage_by_use(
            FIN,
            self._portfolio(
                open_loan_balance=Decimal("0"), open_loan_payment=Decimal("0")
            ),
        )
        self.assertEqual(primary["balance"], Decimal("0"))
        self.assertEqual(primary["payment"], Decimal("0"))

    def test_the_table_marks_the_section_incomplete_rather_than_short(self):
        """The total must not present itself as the whole picture."""
        table = monthly_debt_table(
            FIN, self._portfolio(open_loan_balance=None, open_loan_payment=None)
        )
        personal = table["personal"]
        self.assertFalse(
            personal["complete"],
            "an unsourced mortgage row must mark the section incomplete",
        )


class EitherPortfolioShapeWorksTests(SimpleTestCase):
    """EXSTNGIMPL-288 review, Salvador on dscr.py:268.

    The function moved into dscr.py so EXSTNGIMPL-299 could reuse it, but it
    read has_portfolio / primary / investment_totals -- keys only
    dscr_book.aggregate() produces. dscr.portfolio(), in the very same module,
    returns doors / door_loan_balance and no has_portfolio, so a 299 caller
    passing its own module's portfolio in would fall through to the
    credit-report branch: the home row showing a total that INCLUDES the
    rentals, and the rental row showing nothing. The double-count this
    function exists to prevent, reached silently.

    It now reads the rental ROWS, which both shapes carry, and raises on a
    shape it does not recognise rather than guessing.
    """

    HOME_BALANCE = Decimal("825898")
    RENTAL_BALANCE = Decimal("24046")
    #: Deliberately not the sum: the credit total tracks the primary alone for
    #: this shape, which is why the split is not derivable from it.
    CREDIT = {"mortgageOverallBalance": 826341, "mortgageMonthlyPayment": 4210}

    def _rows(self):
        home = _prop(
            is_primary=True,
            balance=str(self.HOME_BALANCE),
            payment="4200",
            address="HOME",
        )
        rental = _prop(
            balance=str(self.RENTAL_BALANCE), payment="210", address="9 OAK RD"
        )
        return home, rental

    def _aggregate_shape(self):
        home, rental = self._rows()
        return dscr_book.aggregate([home, rental])

    def _portfolio_shape(self):
        """What dscr.portfolio() returns, by its own key names."""
        home, rental = self._rows()
        return {
            "all": [home, rental],
            "primary": home,
            "extra_primaries": [],
            "doors": [rental],
            "door_count": 1,
            "door_loan_balance": self.RENTAL_BALANCE,
            "total_loan_balance": self.HOME_BALANCE + self.RENTAL_BALANCE,
        }

    def test_both_shapes_give_the_same_split(self):
        for label, shape in (
            ("aggregate", self._aggregate_shape()),
            ("portfolio", self._portfolio_shape()),
        ):
            primary, rental = split_mortgage_by_use(self.CREDIT, shape)
            with self.subTest(shape=label):
                self.assertEqual(primary["balance"], self.HOME_BALANCE)
                self.assertEqual(rental["balance"], self.RENTAL_BALANCE)
                self.assertEqual(rental["payment"], Decimal("210"))

    def test_the_portfolio_shape_no_longer_falls_through_to_the_credit_total(self):
        """The specific silent failure, named."""
        primary, rental = split_mortgage_by_use(
            self.CREDIT, self._portfolio_shape()
        )
        self.assertNotEqual(
            primary["balance"],
            Decimal(str(self.CREDIT["mortgageOverallBalance"])),
            "the credit total includes the rentals; the home row is not it",
        )
        self.assertIsNotNone(rental["balance"], "the rental row must be drawn")

    def test_an_unrecognised_shape_raises_rather_than_guessing(self):
        with self.assertRaises(ValueError) as caught:
            split_mortgage_by_use(self.CREDIT, {"doorz": [], "whatever": 1})
        self.assertIn("unrecognised portfolio shape", str(caught.exception))

    def test_empty_and_none_still_mean_no_portfolio(self):
        """monthly_debt_table passes {} for a client with no property rows."""
        for empty in ({}, None):
            primary, rental = split_mortgage_by_use(self.CREDIT, empty)
            with self.subTest(empty=empty):
                self.assertEqual(primary["balance"], Decimal("826341"))
                self.assertIsNone(rental["balance"])

    def test_the_rental_total_is_strict_in_either_shape(self):
        """portfolio() sums leniently through _sum, so the totals it carries
        would have reintroduced the gap this branch closed. Reading the rows
        means one rule applies whichever shape arrives."""
        home, rental = self._rows()
        second = _prop(balance=None, payment=None, address="4 ELM AVE")
        shapes = {
            "aggregate": dscr_book.aggregate([home, rental, second]),
            "portfolio": {
                "all": [home, rental, second],
                "primary": home,
                "doors": [rental, second],
                # A lenient total, exactly as dscr.portfolio() would supply.
                "door_loan_balance": self.RENTAL_BALANCE,
            },
        }
        for label, shape in shapes.items():
            _, rental_figures = split_mortgage_by_use(self.CREDIT, shape)
            with self.subTest(shape=label):
                self.assertIsNone(rental_figures["balance"])
                self.assertIsNone(rental_figures["payment"])

    def test_the_parameter_no_longer_shadows_the_module_function(self):
        import inspect

        from sales_app import dscr

        names = list(inspect.signature(dscr.split_mortgage_by_use).parameters)
        self.assertNotIn(
            "portfolio", names, "shadows dscr.portfolio() inside the body"
        )
