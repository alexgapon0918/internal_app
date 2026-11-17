"""EXSTNGIMPL-299: the DSCR recapitalisation projection.

Pure arithmetic over the shapes `sales_app.dscr` produces, so these build the
portfolio and debt dicts by hand and never touch the database. The figures are
the Marcus Bennett demo client's (seed_dscr_demo_clients): four doors, $9,770
rent, $5,531 PITIA, which is the DSCR book's own example.
"""

from decimal import Decimal as D
from types import SimpleNamespace
from unittest import mock

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app import dscr, dscr_pricing, dscr_projection
from sales_app.models import FinancialStatus, SoftPullEntry, Users
from sales_app.templatetags.filters import signed_money

# The base rate handed to `project`. Only TestPricing lets it reach the engine.
RATE = 0.0675

# What the arithmetic tests price at. Fixed, so a change to the DSCR rate
# sheets fails TestPricing alone, not every figure on the page.
PRICED = D("0.07")


def _priced_at(rate):
    """A stand-in for dscr_pricing._price_dscr: every LTV step prices, at `rate`.

    Everything else -- the per-property options, the 4% closing costs, the
    search, the scenarios -- is the real code, so the arithmetic tests below
    exercise it on a rate that does not move with the sheets.
    """

    def price(*, base_rate, fico, ltv, value, gross_rent, escrow, units):
        llpa = SimpleNamespace(adjustment=float(rate - base_rate), lenders=())
        if gross_rent is None:
            return rate, llpa, dscr_pricing.ASSUMED_DSCR_RATIO, True
        payment = dscr_pricing.monthly_payment(value * ltv, rate)
        return rate, llpa, gross_rent / (payment + escrow), False

    return price


def _fixed_pricing(rate=PRICED):
    return mock.patch.object(dscr_pricing, "_price_dscr", side_effect=_priced_at(rate))


DOORS = [
    # value, lien, P&I, rent, taxes, insurance, HOA
    ("365000", "172000", "1080", "2450", "210", "95", "0"),
    ("340000", "158000", "1020", "2300", "190", "90", "0"),
    ("410000", "205000", "1190", "2620", "240", "105", "45"),
    ("330000", "149000", "1000", "2400", "180", "86", "0"),
]


def _door(value, lien, pi, rent, taxes, insurance, hoa, escrow=True):
    service = D(pi) + (D(taxes) + D(insurance) + D(hoa) if escrow else 0)
    return {
        "estimated_value": D(value) if value is not None else None,
        "available_equity": (
            max(D(0), D(value) * dscr.MAX_LTV - D(lien)) if value is not None else None
        ),
        "open_loan_balance": D(lien),
        "open_loan_payment": D(pi),
        "monthly_rent": D(rent) if rent is not None else None,
        "monthly_taxes": D(taxes) if escrow else None,
        "debt_service": service,
        "debt_service_basis": "pitia" if escrow else "pi",
    }


# Marcus's own home: value, lien, monthly property taxes.
PRIMARY = ("465000", "291687", "500")


def _primary(value, lien, taxes):
    row = _door(value, lien, "1499", None, taxes, "0", "0")
    row["is_primary"] = True
    return row


def _book(doors, primary=None):
    return {
        "all": ([primary] if primary else []) + doors,
        "primary": primary,
        "doors": doors,
        "door_value": dscr._sum(d["estimated_value"] for d in doors),
        "door_loan_balance": dscr._sum(d["open_loan_balance"] for d in doors),
        "gross_rent": dscr._sum(d["monthly_rent"] for d in doors),
        "doors_missing_value": [d for d in doors if d["estimated_value"] is None],
        # Mirrors dscr.portfolio(). Left out before, which is why the
        # projection tests could not see the rent mismatch the third review
        # round found: the helper did not have the key the fix reads.
        "doors_missing_rent": [d for d in doors if d["monthly_rent"] is None],
        "doors_missing_payment": [d for d in doors if d["debt_service"] is None],
    }


def _debt(category, balance, payment, rate, ownership="personal"):
    return SoftPullEntry(
        category=category,
        balance_amount=D(balance),
        payment_amount=D(payment),
        interest_rate=D(rate) if rate is not None else None,
        ownership=ownership,
    )


def _debts(personal, business=()):
    return {"personal": {"rows": list(personal)}, "business": {"rows": list(business)}}


def _marcus_debts():
    return _debts(
        [
            _debt("mortgage", "291687", "1499", "3.25"),
            _debt("revolving", "18400", "552", "24.99"),
            _debt("auto_loan", "31200", "689", "7.9"),
        ],
        [
            _debt("business_loc", "85000", "1275", "9.75", "business"),
            _debt("equipment_loan", "42000", "1010", "8.4", "business"),
        ],
    )


def _coverage(book):
    services = [d["debt_service"] for d in book["doors"]]
    bases = {d["debt_service_basis"] for d in book["doors"]}
    return {
        "debt_service": dscr._sum(services),
        "basis": "pitia" if bases == {"pitia"} else "pi",
    }


QUALIFIES = {
    "status": "qualifies",
    "max_ltv": dscr.MAX_LTV,
    "min_coverage": dscr.MIN_COVERAGE,
}


def _project(doors=None, debts=None, verdict=QUALIFIES, fico=720, primary=None):
    book = _book(doors if doors is not None else [_door(*d) for d in DOORS], primary)
    with _fixed_pricing():
        return dscr_projection.project(
            book,
            debts if debts is not None else _marcus_debts(),
            _coverage(book),
            verdict,
            base_rate=RATE,
            fico=fico,
        )


class TestMarcus(SimpleTestCase):
    def setUp(self):
        self.p = _project()

    def test_today_matches_the_book(self):
        """$9,770 rent less $5,531 PITIA less $3,526 of debt payments."""
        self.assertEqual(self.p["current"]["door_service"], D("5531"))
        self.assertEqual(self.p["current"]["debt_payment"], D("3526"))
        self.assertEqual(self.p["current"]["cash_flow"], D("713"))

    def test_the_primary_mortgage_is_not_cleared(self):
        """The new loan sits on the doors; the client's own home keeps its lien."""
        self.assertEqual(self.p["debt_to_clear"]["count"], 4)
        self.assertEqual(self.p["debt_to_clear"]["balance"], D("176600"))

    def test_every_surface_reads_one_plan(self):
        """Parity (2026-10-22): the Cash Flow tab and the comparison read the plan."""
        self.assertIs(self.p["cash_flow"], self.p["max_cash"])

    def test_debt_payoff_alternative_clears_the_debt_at_the_lowest_payment(self):
        """$176,600 of debt to clear, at the lowest total payment: two doors.

        Door 1 at 70%: $255,500 - $172,000 lien - 4% ($10,220) = $73,280.
        Door 4 at 80%: $264,000 - $149,000 - $10,560 = $104,440.
        $177,720 clears the $176,600; doors 2 and 3 keep their loans.
        """
        s = self.p["debt_payoff"]
        self.assertEqual(
            [(r["kind"], r["ltv"]) for r in s["properties"]],
            [("dscr", D("0.70")), ("keep", None), ("keep", None), ("dscr", D("0.80"))],
        )
        self.assertEqual(s["new_loan"], D("519500"))
        self.assertEqual(s["closing_costs"], D("20780"))
        self.assertEqual(s["cash_available"], D("177720"))
        self.assertEqual(s["cash_at_closing"], D("1120"))
        self.assertEqual(s["cleared"]["count"], 4)
        # New P&I 1,700 + 1,756, kept 1,020 + 1,190; plus $1,241 escrow.
        self.assertEqual(s["principal_interest"], D("5666"))
        self.assertEqual(s["door_service"], D("6907"))
        self.assertEqual(s["cash_flow"], D("2863"))
        self.assertEqual(s["cash_flow_change"], D("2150"))
        self.assertEqual(s["coverage"], D("1.41"))
        self.assertEqual(s["search"], "exact")

    def test_the_plan_is_the_best_of_every_combination(self):
        """The search against brute force over every per-door choice."""
        import itertools

        book = _book([_door(*d) for d in DOORS])
        with _fixed_pricing():
            doors = [
                dscr_pricing.door_options(d, base_rate=D(str(RATE)), fico=D(720))
                for d in book["doors"]
            ]
        rows = [(o["net_cash"], o["payment"]) for d in doors for o in d["options"]]
        self.assertTrue(rows)
        best = min(
            (
                combo
                for combo in itertools.product(*(d["options"] for d in doors))
                if sum(o["net_cash"] for o in combo) >= D("176600")
            ),
            key=lambda combo: sum(o["payment"] for o in combo),
        )
        self.assertEqual(
            self.p["debt_payoff"]["principal_interest"],
            dscr_projection._q(sum(o["payment"] for o in best)),
        )

    def test_max_cash_plan_takes_every_door_to_its_cap(self):
        s = self.p["max_cash"]
        self.assertEqual(s["summary"], "4 DSCR")
        self.assertEqual(s["new_loan"], D("1156000"))
        # $472,000 over the liens, less 4% closing costs ($46,240).
        self.assertEqual(s["closing_costs"], D("46240"))
        self.assertEqual(s["cash_available"], D("425760"))
        self.assertEqual(s["cash_at_closing"], D("249160"))
        # Rent $9,770 - ($7,691 P&I + $1,241 escrow) - $0 debt left.
        self.assertEqual(s["cash_flow"], D("838"))

    def test_ten_more_doors(self):
        """Salvador: 15% is the minimum down payment on a purchase."""
        x = self.p["expansion"]
        # $361,250 average door x 15%
        self.assertEqual(x["cash_per_door"], D("54188"))
        self.assertEqual(x["doors_affordable"], 4)
        self.assertEqual(x["reserves"], D("32410"))
        # $249,160 at closing / 15%
        self.assertEqual(x["buying_power"], D("1661067"))
        self.assertEqual(x["target_shortfall"], D("292715"))

    def test_the_plan_rate_is_the_loans_blend(self):
        self.assertEqual(self.p["rate"], PRICED)
        self.assertEqual(self.p["rate_pct"], D("7.000"))


class TestTaxDeduction(SimpleTestCase):
    """Salvador's rule: interest on the home's loan (up to $750K) + primary
    taxes, plus 100% of business interest; rates nobody recorded at 7%.

    Real-estate debt comes from the property rows (dscr.split_mortgage_by_use),
    never from soft-pull mortgage rows -- #482 review."""

    def test_marcus_before_and_after(self):
        t = _project()["cash_flow"]["tax_deduction"]
        # No home on file, so no personal mortgage interest. The $291,687
        # mortgage row on his soft pull is NOT read as one: it could as easily
        # be a rental, and the property rows already carry the rentals.
        self.assertEqual(t["personal"], D("0"))
        # Business today: $684,000 of door liens x 7% (estimated) = $47,880,
        # plus the LOC ($8,287.50) and equipment loan ($3,528).
        self.assertEqual(t["business_before"], D("59696"))
        # Business after, on the plan: the $1,156,000 of new loans x 7%;
        # every door refinanced, nothing business is left.
        self.assertEqual(t["business_after"], D("80920"))
        self.assertEqual(t["before"], D("59696"))
        self.assertEqual(t["after"], D("80920"))
        self.assertEqual(t["change"], D("21225"))

    def test_every_door_loan_rate_is_an_estimate_and_says_so(self):
        t = _project()["cash_flow"]["tax_deduction"]
        self.assertEqual(t["estimated_rates"], 4)

    def test_an_unknown_business_rate_is_estimated_not_zero(self):
        debts = _debts([], [_debt("business_loc", "85000", "1275", None, "business")])
        t = _project(debts=debts)["cash_flow"]["tax_deduction"]
        self.assertEqual(t["estimated_rates"], 5)
        # $684,000 + $85,000 at 7%
        self.assertEqual(t["business_before"], D("53830"))

    def test_the_home_loan_comes_from_the_primary_property_row(self):
        t = _project(primary=_primary(*PRIMARY))["cash_flow"]["tax_deduction"]
        # $291,687 x 7% (property rows carry no rate) + $500 x 12 of taxes.
        self.assertEqual(t["personal"], D("26418"))
        self.assertFalse(t["primary_taxes_missing"])
        # The four doors and the home's loan.
        self.assertEqual(t["estimated_rates"], 5)

    def test_mortgage_interest_counts_on_750k_of_principal_only(self):
        primary = _primary("1400000", "1000000", "0")
        t = _project(primary=primary, debts=_debts([]))["cash_flow"]["tax_deduction"]
        # $70,000 of interest at 7%, three quarters of it deductible.
        self.assertEqual(t["personal"], D("52500"))
        self.assertTrue(t["mortgage_interest_capped"])

    def test_no_primary_taxes_is_said_not_assumed(self):
        t = _project()["cash_flow"]["tax_deduction"]
        self.assertTrue(t["primary_taxes_missing"])

    def test_a_home_with_no_loan_recorded_is_said_not_assumed(self):
        primary = _primary(*PRIMARY)
        primary["open_loan_balance"] = None
        t = _project(primary=primary)["cash_flow"]["tax_deduction"]
        self.assertTrue(t["home_loan_missing"])
        self.assertEqual(t["personal"], D("6000"))


class TestRentalMortgageOnTheSoftPull(SimpleTestCase):
    """#482 review's fixture: a rental mortgage that ALSO sits on the soft pull.

    The credit report lists rentals beside the home, flat, and a rep may mark
    the row either way. Whichever way, the door row already carries that loan,
    so the soft-pull row must change nothing: not the personal figure, not the
    business before/after, not what the new loan clears.
    """

    # The first door's $172,000 lien, as the credit report shows it.
    RENTAL = ("mortgage", "172000", "1080", "4.5")

    def _with_rental(self, ownership, primary=None):
        debts = _marcus_debts()
        row = _debt(*self.RENTAL, ownership=ownership)
        debts[ownership]["rows"].append(row)
        return _project(debts=debts, primary=primary), row

    def test_flagged_personal_is_not_personal_mortgage_interest(self):
        baseline = _project()["cash_flow"]["tax_deduction"]
        p, _ = self._with_rental("personal")
        t = p["cash_flow"]["tax_deduction"]
        self.assertEqual(t["personal"], D("0"))
        self.assertEqual(t["before"], baseline["before"])
        self.assertEqual(t["after"], baseline["after"])

    def test_flagged_business_counts_on_neither_side(self):
        """It used to count in business_before but not after, understating
        the change."""
        baseline = _project()["cash_flow"]["tax_deduction"]
        p, _ = self._with_rental("business")
        t = p["cash_flow"]["tax_deduction"]
        self.assertEqual(t["business_before"], baseline["business_before"])
        self.assertEqual(t["business_after"], baseline["business_after"])
        self.assertEqual(t["change"], baseline["change"])

    def test_it_is_never_cleared_twice(self):
        for ownership in ("personal", "business"):
            with self.subTest(ownership=ownership):
                p, row = self._with_rental(ownership)
                for sizing in ("cash_flow", "max_cash"):
                    self.assertNotIn(row, p[sizing]["cleared"]["rows"])
                    self.assertNotIn(row, p[sizing]["left"]["rows"])

    def test_with_a_home_on_file_only_the_homes_loan_is_personal(self):
        p, _ = self._with_rental("personal", primary=_primary(*PRIMARY))
        t = p["cash_flow"]["tax_deduction"]
        # $291,687 home x 7% + $6,000 taxes -- not $291,687 + $172,000.
        self.assertEqual(t["personal"], D("26418"))


class TestFinancingCapacity(SimpleTestCase):
    """Salvador: available equity on ALL real estate at 80% LTV, the primary
    home included, / 15%."""

    def test_doors_alone_when_no_home_is_on_file(self):
        k = _project()["capacity"]
        self.assertEqual(k["equity"], D("472000"))
        self.assertEqual(k["financing"], D("3146667"))

    def test_the_primary_home_counts(self):
        k = _project(primary=_primary(*PRIMARY))["capacity"]
        # + $465,000 x 80% - $291,687
        self.assertEqual(k["equity"], D("552313"))
        self.assertEqual(k["financing"], D("3682087"))

    def test_a_primary_without_a_value_makes_it_absent(self):
        primary = _primary(None, "291687", "500")
        primary["available_equity"] = None
        self.assertIsNone(_project(primary=primary)["capacity"])

    def test_a_door_without_a_value_makes_it_absent(self):
        book = _book([_door(*d) for d in DOORS])
        book["doors"][0]["estimated_value"] = None
        self.assertIsNone(dscr_projection._financing_capacity(book))

    def test_the_page_says_the_primary_is_included(self):
        body = render_to_string(
            "partials/dscr_projection.html",
            {
                "dscr": {"projection": _project(), "verdict": QUALIFIES},
                "user": type("U", (), {"user_id": 1})(),
            },
        )
        self.assertIn("across all real estate, the primary home included", body)
        self.assertIn("the financing your equity can support", body)
        # Not "DSCR financing": a DSCR loan cannot reach the home's equity.
        self.assertNotIn("DSCR financing your equity", body)
        # The doors-only note is gone with the doors-only rule.
        self.assertNotIn("across the rental doors", body)
        self.assertNotIn("dscrCapacityBookNote", body)
        self.assertNotIn("will be higher than this one", body)


class TestPricing(SimpleTestCase):
    """The projection prices each door through dscr_pricing, on the real sheets.

    Not mocked: these pin the wiring; test_dscr_pricing pins the sheets'
    numbers and the search.
    """

    def _project(self, fico=720, hard_money_rate=None):
        book = _book([_door(*d) for d in DOORS])
        return book, dscr_projection.project(
            book,
            _marcus_debts(),
            _coverage(book),
            QUALIFIES,
            base_rate=RATE,
            fico=fico,
            hard_money_rate=hard_money_rate,
        )

    def test_each_door_is_priced_on_its_own_sheet_lookup(self):
        book, p = self._project()
        self.assertTrue(p["available"])
        for door, row in zip(book["doors"], p["max_cash"]["properties"]):
            options = dscr_pricing.door_options(
                door, base_rate=D(str(RATE)), fico=D(720)
            )
            match = [
                o
                for o in options["options"]
                if o["kind"] == row["kind"] and o["ltv"] == row["ltv"]
            ]
            self.assertEqual(len(match), 1)
            self.assertEqual(row["rate"], match[0]["rate"])
            self.assertEqual(
                row["closing_costs"], dscr_projection._q(match[0]["loan"] * D("0.04"))
            )
        self.assertFalse(p["fico_missing_assumed_640"])

    def test_missing_fico_prices_at_640_and_is_flagged(self):
        _book_, p = self._project(fico=None)
        self.assertTrue(p["available"])
        self.assertTrue(p["fico_missing_assumed_640"])
        self.assertEqual(p["fico_used"], 640)
        self.assertIn("priced at 640", p["rate_note"])
        # Neither sheet lends a 640 cash-out above 70%.
        for row in p["max_cash"]["properties"]:
            if row["kind"] == "dscr":
                self.assertLessEqual(row["ltv"], D("0.70"))

    def test_fico_under_the_floor_falls_to_hard_money(self):
        _book_, p = self._project(fico=600, hard_money_rate=D("0.11"))
        kinds = {row["kind"] for row in p["max_cash"]["properties"]}
        # No DSCR lender at 600; doors are hard money or kept (interest-only
        # at 11% would take cash flow under $0 on all four).
        self.assertIn(dscr_pricing.HARD_MONEY, kinds)
        self.assertNotIn("dscr", kinds)
        self.assertIn("hard money", p["rate_note"])

    def test_no_hard_money_rate_says_so_and_invents_none(self):
        _book_, p = self._project(fico=600, hard_money_rate=None)
        for row in p["max_cash"]["properties"]:
            self.assertEqual(row["kind"], "keep")
            self.assertEqual(row["note"], dscr_pricing.HARD_MONEY_NO_RATE)
        self.assertIn("set the hard money base rate", p["rate_note"])


class TestSizingLimits(SimpleTestCase):
    def test_cap_that_cannot_reach_all_debt_clears_highest_rate_first(self):
        # One door, $100K value, $66.8K lien: an $80K loan less $3.2K of
        # closing costs leaves $10K.
        doors = [_door("100000", "66800", "500", "1200", "100", "50", "0")]
        debts = _debts(
            [
                _debt("auto_loan", "8000", "200", "6.0"),
                _debt("revolving", "9000", "270", "24.0"),
                _debt("installment", "5000", "150", None),
            ]
        )
        s = _project(doors, debts)["max_cash"]
        cleared = [r.category for r in s["cleared"]["rows"]]
        self.assertEqual(cleared, ["revolving"])
        self.assertEqual(s["left"]["count"], 2)
        # The surplus never pays a debt partially, and is not dropped either.
        self.assertEqual(s["cash_at_closing"], D("1000"))

    def test_liens_over_the_cap_are_not_a_recapitalisation(self):
        """A refinance that needs cash in is not offered: the door is kept."""
        doors = [_door("100000", "90000", "600", "1500", "100", "50", "0")]
        p = _project(doors, _debts([]))
        self.assertEqual(p["max_cash"]["summary"], "1 kept as is")
        self.assertEqual(p["max_cash"]["cash_available"], D("0"))

    def test_a_door_whose_rent_is_short_takes_the_no_ratio_route(self):
        """jane's routes per door: rent under today's payment caps it at 70%."""
        # $2,400 rent against $2,800 PITIA today; at 70% the new $2,163 PITIA
        # still leaves the portfolio cash-flowing.
        doors = [_door("400000", "100000", "2500", "2400", "200", "100", "0")]
        p = _project(doors, _debts([]))
        self.assertEqual(p["max_cash"]["properties"][0]["ltv"], D("0.70"))
        self.assertEqual(p["max_cash"]["new_loan"], D("280000"))


class TestAbsentIsNotZero(SimpleTestCase):
    def test_no_doors_no_projection(self):
        self.assertIsNone(
            dscr_projection.project(None, _debts([]), None, None, base_rate=RATE)
        )

    def test_no_base_rate_shows_no_cash(self):
        p = _project()
        with _fixed_pricing():
            book = _book([_door(*d) for d in DOORS])
            p = dscr_projection.project(
                book, _marcus_debts(), _coverage(book), QUALIFIES, base_rate=None
            )
        self.assertFalse(p["available"])
        self.assertNotIn("max_cash", p)

    def test_an_unvalued_door_is_kept_and_says_why(self):
        doors = [
            _door(*DOORS[0]),
            _door(None, "100000", "800", "2000", "100", "50", "0"),
        ]
        p = _project(doors)
        unvalued = p["max_cash"]["properties"][1]
        self.assertEqual(unvalued["kind"], "keep")
        self.assertIn("value", unvalued["note"])

    def test_no_rent_means_no_cash_flow_rather_than_negative_cash_flow(self):
        doors = [_door(v, l, pi, None, t, i, h) for v, l, pi, _r, t, i, h in DOORS]
        p = _project(doors)
        self.assertTrue(p["available"])
        self.assertIsNone(p["current"]["cash_flow"])
        self.assertIsNone(p["cash_flow"]["cash_flow"])
        self.assertIsNone(p["cash_flow"]["coverage"])

    def test_escrow_is_only_carried_where_it_was_counted_today(self):
        """Current and proposed stay on one basis, so the change is like for like."""
        doors = [_door(*DOORS[0]), _door(*DOORS[1], escrow=False)]
        p = _project(doors, _debts([]))
        self.assertEqual(p["escrow"], D("305"))


class TestForUser(SimpleTestCase):
    """The lookups `for_user` adds around `project`, with the database mocked."""

    def _sheet_rate(self, fico, base_rate):
        book = _book([_door(*d) for d in DOORS])
        return dscr_projection.project(
            book,
            _marcus_debts(),
            _coverage(book),
            QUALIFIES,
            base_rate=base_rate,
            fico=fico,
        )["rate"]

    def _for_user(self, fico, base_rate=RATE, file_rate=None):
        book = _book([_door(*d) for d in DOORS])
        users = mock.MagicMock()
        users.filter.return_value.values_list.return_value.first.return_value = fico
        rates = (
            {"side_effect": base_rate}
            if isinstance(base_rate, Exception)
            else {"return_value": base_rate}
        )
        # The client's own base rate (ClientBaseRateOverride) is read first.
        statuses = mock.MagicMock()
        statuses.filter.return_value.order_by.return_value.values_list.return_value.first.return_value = (
            None
        )
        with mock.patch.object(Users, "objects", users), mock.patch.object(
            FinancialStatus, "objects", statuses
        ), mock.patch.object(
            dscr_pricing, "hard_money_base_rate", return_value=None
        ), mock.patch(
            "sales_app.services.get_base_rate_override", return_value=file_rate
        ), mock.patch(
            "sales_app.services.get_base_rate", **rates
        ) as get_base_rate:
            p = dscr_projection.for_user(
                42, book, _marcus_debts(), _coverage(book), QUALIFIES
            )
        return p, users, get_base_rate

    def test_reads_the_clients_fico_and_the_dscr_base_rate(self):
        p, users, get_base_rate = self._for_user(fico=620)
        users.filter.assert_called_once_with(user_id=42)
        get_base_rate.assert_called_once_with(dscr_projection.LEVEL_DSCR)
        self.assertEqual(p["rate"], self._sheet_rate(620, RATE))
        self.assertFalse(p["fico_missing_assumed_640"])
        self.assertNotIn("FICO not on file", p["rate_note"] or "")

    def test_a_rate_set_on_the_file_prices_the_projection(self):
        p, _, get_base_rate = self._for_user(fico=620, file_rate=0.0525)
        get_base_rate.assert_not_called()
        self.assertEqual(p["rate"], self._sheet_rate(620, 0.0525))

    def test_no_fico_on_file_is_said(self):
        p, _, _ = self._for_user(fico=None)
        self.assertTrue(p["available"])
        self.assertIn("FICO not on file", p["rate_note"])

    def test_a_pricing_failure_does_not_take_the_page_down(self):
        """The debt and property editors render beside this; they must survive."""
        with self.assertLogs("sales_app.dscr_projection", level="ERROR"):
            p, _, _ = self._for_user(fico=720, base_rate=RuntimeError("no base rate"))
        self.assertFalse(p["available"])
        self.assertEqual(p["unavailable_reason"], dscr_projection.PROJECTION_FAILED)


class TestRender(SimpleTestCase):
    def _render(self, template, projection):
        return render_to_string(
            template,
            {
                "dscr": {"projection": projection, "verdict": QUALIFIES},
                "user": type("U", (), {"user_id": 1})(),
            },
        )

    def test_hero_and_sections_render_the_projection(self):
        p = _project()
        hero = self._render("partials/dscr_hero.html", p)
        self.assertIn("$425,760", hero)
        # Cash flow $713 today -> $838 on the plan.
        self.assertIn("+$125", hero)
        self.assertIn("$1,661,067", hero)
        self.assertIn("at 15% down", hero)

        body = self._render("partials/dscr_projection.html", p)
        for heading in (
            "Cash Flow",
            "Cash Available",
            "Annual Tax Deduction",
            "Ten More Doors",
            "Existing Plan",
            "Benefits",
            "GoodLoan",
        ):
            self.assertIn(heading, body)
        self.assertIn("7.000%", body)

    def test_hero_wording_from_zaurs_review(self):
        """Zaur, 2026-10-08: what each figure is. Cash is now net of closing costs
        (dscr_pricing, 2026-10-21), and the hero says how much they were."""
        p = _project()
        hero = self._render("partials/dscr_hero.html", p)
        body = self._render("partials/dscr_projection.html", p)
        self.assertIn("the purchase volume your cash supports", hero)
        self.assertIn("the purchase volume your cash supports", body)
        self.assertIn("after $46,240 closing costs", hero)

    def test_entity_card_is_hidden_until_ownership_is_known(self):
        """No trusted ownership field yet, so the card is never guessed."""
        p = _project()
        self.assertIsNone(p["entity_held"])
        hero = self._render("partials/dscr_hero.html", p)
        self.assertNotIn("Held in your entity", hero)
        self.assertNotIn("personal credit", hero)

    def test_entity_card_shows_when_a_door_is_entity_held(self):
        p = _project()
        p["entity_held"] = True
        hero = self._render("partials/dscr_hero.html", p)
        self.assertIn("Held in your entity", hero)
        self.assertIn("Financing is in the entity's name.", hero)
        self.assertNotIn("personal credit", hero)

    def test_unsizeable_projection_says_why_and_shows_no_sections(self):
        book = _book([_door(*d) for d in DOORS])
        p = dscr_projection.project(
            book, _marcus_debts(), _coverage(book), QUALIFIES, base_rate=None
        )
        hero = self._render("partials/dscr_hero.html", p)
        self.assertIn("No base rate for product DSCR", hero)
        body = self._render("partials/dscr_projection.html", p)
        self.assertNotIn("Fully Unlocked", body)

    def test_a_loss_reads_as_minus_dollars_not_dollars_minus(self):
        p = _project()
        p["current"]["cash_flow"] = D("-713")
        p["cash_flow"]["cash_flow_change"] = D("-713")
        p["cash_flow"]["payment_change"] = D("-1200")
        hero = self._render("partials/dscr_hero.html", p)
        body = self._render("partials/dscr_projection.html", p)
        self.assertIn("-$713", hero)
        self.assertIn("-$1,200", body)
        self.assertNotIn("$-", hero + body)

    def test_tax_deduction_is_one_combined_figure_with_its_disclaimer(self):
        """One number, personal and business summed, and the page says so."""
        p = _project()
        body = self._render("partials/dscr_projection.html", p)
        tab = body.split('id="dscrTabTax"')[1].split('id="dscrTabDoors"')[0]
        # With the plan's loans: $0 personal (no home on file) + $80,920 business.
        self.assertIn("$80,920", tab)
        self.assertIn("sum of personal and business deductions", tab)
        # One figure: no separate business figure for today, no before -> after.
        self.assertNotIn("$59,696", tab)
        self.assertNotIn("&rarr;", tab)


class TestSignedMoney(SimpleTestCase):
    def test_signs_go_before_the_dollar(self):
        self.assertEqual(signed_money(D("2090")), "+$2,090")
        self.assertEqual(signed_money(D("-713")), "-$713")
        self.assertEqual(signed_money(D("0")), "$0")
        self.assertEqual(signed_money(D("-0.4")), "$0")
        self.assertEqual(signed_money(None), "—")


# --------------------------------------------------------------------------
# EXSTNGIMPL-303 review, second round.
#
# The fixtures above build coverage with `_coverage()`, which sums every
# door. The real `dscr.dscr_ratio()` does not: since the ratio fix it covers
# only doors with BOTH rent and a payment. These build coverage the way the
# real function does, which is the shape production actually passes in.
# --------------------------------------------------------------------------
def _real_shape_coverage(doors):
    """Coverage as dscr_ratio() returns it: countable doors only."""
    countable = [
        d
        for d in doors
        if d["monthly_rent"] is not None and d["debt_service"] is not None
    ]
    debt_service = dscr._sum(d["debt_service"] for d in countable)
    gross_rent = dscr._sum(d["monthly_rent"] for d in countable)
    return {
        "debt_service": debt_service,
        "gross_rent": gross_rent,
        "basis": "pitia",
        "ratio": (
            gross_rent / debt_service
            if gross_rent is not None and debt_service
            else None
        ),
        "doors_counted": len(countable),
        "doors_excluded": len(doors) - len(countable),
    }


def _two_doors_one_without_rent():
    """Two doors at $1,400 PITIA. One earns $2,000; we have no rent for the other.

    The review's own fixture. The client pays $2,800 a month either way.
    """
    from types import SimpleNamespace

    doors = [
        _door("300000", "150000", "1100", "2000", "200", "100", "0"),
        _door("300000", "150000", "1100", None, "200", "100", "0"),
    ]
    for d in doors:
        d["entry"] = SimpleNamespace(
            estimated_value=d["estimated_value"],
            open_loan_balance=d["open_loan_balance"],
        )
    return doors


class TodaysPaymentsCoverEveryDoorTests(SimpleTestCase):
    """ "Now" and "after" have to describe the same portfolio.

    The projection took today's door payments from the coverage result, which
    covers only the doors the ratio could measure, while sizing the new loan,
    the escrow and the rent over every door. A client paying $2,800 a month
    was shown $1,400.
    """

    def _project_real_shape(self, doors):
        book = _book(doors)
        coverage = _real_shape_coverage(doors)
        verdict = dscr.coverage_verdict(coverage, book)
        with _fixed_pricing():
            projection = dscr_projection.project(
                book, _debts([]), coverage, verdict, base_rate=RATE, fico=720
            )
        return coverage, verdict, projection

    def test_today_s_payments_are_what_the_client_actually_pays(self):
        doors = _two_doors_one_without_rent()
        _, _, projection = self._project_real_shape(doors)
        self.assertEqual(projection["current"]["door_service"], D("2800.00"))

    def test_the_payments_do_not_follow_what_we_know_about_rent(self):
        """The guard on the reason: a door we cannot rate is still paid for.

        Summing only the rated doors gives $1,400, so this fails the moment
        the figure is taken from coverage again.
        """
        doors = _two_doors_one_without_rent()
        coverage, _, projection = self._project_real_shape(doors)
        self.assertEqual(coverage["debt_service"], D("1400"))
        self.assertNotEqual(
            projection["current"]["door_service"], coverage["debt_service"]
        )

    def test_a_partial_ratio_does_not_qualify_the_file(self):
        """1.43x over one of two doors is not a verdict on the portfolio.

        It qualified at the 80% cap on a single door's rent, while the loan
        that route sizes priced at 0.40x across both.
        """
        doors = _two_doors_one_without_rent()
        coverage, verdict, _ = self._project_real_shape(doors)
        self.assertEqual(coverage["doors_excluded"], 1)
        self.assertNotIn(verdict["status"], ("qualifies", "provisional"))

    def test_the_no_ratio_route_still_opens_on_leverage_alone(self):
        """Judged on LTV, which we do know. 50% here, well inside the 70% cap."""
        doors = _two_doors_one_without_rent()
        _, verdict, _ = self._project_real_shape(doors)
        self.assertEqual(verdict["status"], "no_ratio")
        self.assertEqual(verdict["max_ltv"], dscr.NO_RATIO_MAX_LTV)

    def test_a_complete_file_is_untouched(self):
        """The rule only bites where a door could not be rated."""
        doors = [_door(*d) for d in DOORS]
        from types import SimpleNamespace

        for d in doors:
            d["entry"] = SimpleNamespace(
                estimated_value=d["estimated_value"],
                open_loan_balance=d["open_loan_balance"],
            )
        coverage, verdict, projection = self._project_real_shape(doors)
        self.assertEqual(coverage["doors_excluded"], 0)
        self.assertEqual(verdict["status"], "qualifies")
        self.assertEqual(
            projection["current"]["door_service"],
            dscr._sum(d["debt_service"] for d in doors),
        )


class PartialRentIsNotZeroRentTests(SimpleTestCase):
    """Third round of the review.

    The second round moved today's payments to every door and left rent
    where it was, so cash flow subtracted two doors' payments from one
    door's rent: -$800 on the Benefits panel, beside +$600 for the same
    doors on the record, beside 1.43x. The GoodLoan column did the same,
    pricing one door's rent against both doors' new PITIA.
    """

    def _run(self, doors):
        book = _book(doors)
        coverage = _real_shape_coverage(doors)
        coverage["doors_missing_rent"] = len(book["doors_missing_rent"])
        verdict = dscr.coverage_verdict(coverage, book)
        with _fixed_pricing():
            projection = dscr_projection.project(
                book, _debts([]), coverage, verdict, base_rate=RATE, fico=720
            )
        return coverage, verdict, projection

    def test_cash_flow_today_is_unknown_not_minus_800(self):
        _, _, p = self._run(_two_doors_one_without_rent())
        self.assertIsNone(p["current"]["cash_flow"])

    def test_todays_payments_still_stand_at_what_is_paid(self):
        """The second round's fix must survive this one."""
        _, _, p = self._run(_two_doors_one_without_rent())
        self.assertEqual(p["current"]["door_service"], D("2800.00"))

    def test_the_goodloan_column_does_not_price_one_rent_on_two_doors(self):
        _, _, p = self._run(_two_doors_one_without_rent())
        for row in ("max_cash", "cash_flow"):
            with self.subTest(row=row):
                self.assertIsNone((p.get(row) or {}).get("cash_flow"))
                self.assertIsNone((p.get(row) or {}).get("coverage"))

    def test_the_benefits_panel_shows_one_story(self):
        """What the review actually measured: the panel's own figures."""
        coverage, verdict, p = self._run(_two_doors_one_without_rent())
        b = dscr.benefits_overview(p, coverage, verdict)
        self.assertIsNone(b["current"]["cash_flow"])
        self.assertIsNone(b["goodloan"]["cash_flow"])
        self.assertEqual(b["doors_unrated"], 1)

    def test_a_fully_rented_file_still_reports_cash_flow(self):
        """The guard: this is not "always None"."""
        doors = [_door(*d) for d in DOORS]
        from types import SimpleNamespace

        for d in doors:
            d["entry"] = SimpleNamespace(
                estimated_value=d["estimated_value"],
                open_loan_balance=d["open_loan_balance"],
            )
        _, _, p = self._run(doors)
        self.assertIsNotNone(p["current"]["cash_flow"])
        self.assertIsNotNone((p.get("max_cash") or {}).get("coverage"))


class TheBandDescribesPartialCoverageHonestlyTests(SimpleTestCase):
    """The verdict change reached the dashboard band, which was not updated.

    On the fixture the no_ratio branch said "1.43x is under 1.00x" about a
    ratio above it, and at higher leverage the unknown branch said "Leverage
    is unknown" about an LTV we know exactly.
    """

    def _band(self, lien):
        from types import SimpleNamespace
        from django.template.loader import render_to_string

        doors = [
            _door("300000", lien, "1100", "2000", "200", "100", "0"),
            _door("300000", lien, "1100", None, "200", "100", "0"),
        ]
        for d in doors:
            d["entry"] = SimpleNamespace(
                estimated_value=d["estimated_value"],
                open_loan_balance=d["open_loan_balance"],
            )
        book = _book(doors)
        coverage = _real_shape_coverage(doors)
        coverage["doors_missing_rent"] = len(book["doors_missing_rent"])
        verdict = dscr.coverage_verdict(coverage, book)
        html = render_to_string(
            # The band binds its own `v` with {% with v=dscr.verdict %},
            # so a bare {"v": ...} is shadowed and renders the empty state.
            "partials/dscr_summary_band.html",
            {"dscr": {"verdict": verdict, "portfolio": book, "coverage": coverage}},
        )
        return verdict, html

    def test_it_does_not_call_a_partial_ratio_under_the_floor(self):
        verdict, html = self._band("150000")
        self.assertEqual(verdict["status"], "no_ratio")
        self.assertNotIn("is under", html)
        self.assertIn("Rent is missing on 1 of 2 doors", html)

    def test_over_the_limit_it_says_unknown_and_why(self):
        verdict, html = self._band("260000")
        self.assertEqual(verdict["status"], "unknown")
        self.assertIn('data-verdict="unknown"', html)
        self.assertNotIn("Leverage is unknown", html)
        self.assertIn("Rent is missing on 1 of 2 doors", html)

    def test_a_genuinely_short_ratio_is_still_called_short(self):
        """The guard: "is under" must not simply have been deleted."""
        from types import SimpleNamespace
        from django.template.loader import render_to_string

        doors = [
            _door("300000", "150000", "1100", "900", "200", "100", "0"),
            _door("300000", "150000", "1100", "900", "200", "100", "0"),
        ]
        for d in doors:
            d["entry"] = SimpleNamespace(
                estimated_value=d["estimated_value"],
                open_loan_balance=d["open_loan_balance"],
            )
        book = _book(doors)
        coverage = _real_shape_coverage(doors)
        coverage["doors_missing_rent"] = 0
        verdict = dscr.coverage_verdict(coverage, book)
        html = render_to_string(
            "partials/dscr_summary_band.html",
            {"dscr": {"verdict": verdict, "portfolio": book, "coverage": coverage}},
        )
        self.assertEqual(verdict["status"], "no_ratio")
        self.assertIn("is under", html)


def _two_doors_one_without_a_payment():
    """Two doors at $2,000 rent. One has no payment on file.

    The review's fourth-round fixture: the -$800 case with the halves
    swapped. doors_excluded is 1 while doors_missing_rent is 0.
    """
    from types import SimpleNamespace

    doors = [
        _door("300000", "150000", "1100", "2000", "200", "100", "0"),
        _door("300000", "150000", "1100", "2000", "200", "100", "0"),
    ]
    doors[1]["debt_service"] = None
    doors[1]["debt_service_basis"] = None
    for d in doors:
        d["entry"] = SimpleNamespace(
            estimated_value=d["estimated_value"],
            open_loan_balance=d["open_loan_balance"],
        )
    return doors


class AnyUnratedDoorMakesThePortfolioFiguresUnknownTests(SimpleTestCase):
    """Fourth round. Excluded for want of a PAYMENT is still excluded.

    The last fix gated on missing rent alone, so a door with rent and no
    payment left cash flow taking both doors' rent against one door's
    payment: +$2,600 on $1,400 of payments.
    """

    def _run(self, doors):
        book = _book(doors)
        coverage = _real_shape_coverage(doors)
        coverage["doors_missing_rent"] = len(book["doors_missing_rent"])
        coverage["doors_missing_payment"] = len(book["doors_missing_payment"])
        verdict = dscr.coverage_verdict(coverage, book)
        with _fixed_pricing():
            projection = dscr_projection.project(
                book, _debts([]), coverage, verdict, base_rate=RATE, fico=720
            )
        return coverage, verdict, projection

    def test_a_missing_payment_makes_cash_flow_unknown(self):
        _, _, p = self._run(_two_doors_one_without_a_payment())
        self.assertIsNone(p["current"]["cash_flow"])

    def test_it_does_not_report_2600_on_1400_of_payments(self):
        """Pins the number the review actually saw."""
        _, _, p = self._run(_two_doors_one_without_a_payment())
        self.assertNotEqual(p["current"]["cash_flow"], D("2600"))

    def test_the_copy_names_the_payment_not_the_rent(self):
        """It said "Rent is missing on 0 of 2 doors"."""
        _, verdict, _ = self._run(_two_doors_one_without_a_payment())
        self.assertEqual(verdict["doors_missing_rent"], 0)
        self.assertEqual(verdict["doors_missing_payment"], 1)
        self.assertNotIn("0 of", verdict["gaps_note"])
        self.assertIn("payment is missing on 1 of 2", verdict["gaps_note"])

    def test_the_band_never_renders_a_zero_count(self):
        from django.template.loader import render_to_string

        doors = _two_doors_one_without_a_payment()
        book = _book(doors)
        coverage, verdict, _ = self._run(doors)
        html = render_to_string(
            "partials/dscr_summary_band.html",
            {"dscr": {"verdict": verdict, "portfolio": book, "coverage": coverage}},
        )
        self.assertNotIn("0 of", html)
        self.assertIn("payment is missing on 1 of 2", html)

    def test_both_gaps_are_named_separately(self):
        doors = _two_doors_one_without_a_payment()
        doors[0]["monthly_rent"] = None
        _, verdict, p = self._run(doors)
        self.assertIsNone(p["current"]["cash_flow"])
        self.assertIn("Rent is missing on 1", verdict["gaps_note"])
        self.assertIn("a payment on 1", verdict["gaps_note"])

    def test_a_complete_file_reports_its_cash_flow(self):
        """The guard: not "always None"."""
        from types import SimpleNamespace

        doors = [_door(*d) for d in DOORS]
        for d in doors:
            d["entry"] = SimpleNamespace(
                estimated_value=d["estimated_value"],
                open_loan_balance=d["open_loan_balance"],
            )
        _, verdict, p = self._run(doors)
        self.assertIsNotNone(p["current"]["cash_flow"])
        self.assertEqual(verdict["doors_missing_payment"], 0)
