"""DSCR pricing from the lenders' DSCR rate sheets (product owner, 2026-10-21).

"You have the rate sheets to create LLPAs, no state limit, FICO floor as per
rate sheets, when FICO missing price at 640 and flag the missing FICO."

The LLPA figures below are worked by hand from the two sheets in
sales_app/rate_sheets/sheets (HomeXpress InvestorX 10/13/2026, LoanStream DSCR
09/28/2026), so a transcription or pricer change that moves a number fails
here with the arithmetic beside it. The last class runs one seeded client
through the DSCR dashboard and the DSCR book and requires the same terms.
"""

import copy
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from sales_app import dscr, dscr_book, dscr_pricing, dscr_projection
from sales_app.models import Users
from sales_app.rate_sheets import dscr_fico_floor, dscr_llpa
from sales_app.rate_sheets.pricer import load_sheets

BASE = D("0.0725")


def _lenders(llpa):
    return {name: adj for name, adj, _used in llpa.lenders}


class LlpaAveragingTests(SimpleTestCase):
    """Each lender's LLPA, as a rate, against the sheets by hand; then the average."""

    def test_760_fico_80_ltv_cash_out(self):
        """$1,120,000 at 80% LTV, FICO 760, DSCR 1.13, 3-year prepay.

        HomeXpress: FICO 760 @ 75.01-80 +1.000, cash-out @ 80 -1.250, no loan
        amount row (>= $700k), DSCR 1.00-1.24 0, 3-year prepay 0 = -0.250. Par
        on the ladder is 7.875% (100.163); at -0.250 the first rung at par is
        7.990% (100.413 - 0.250 = 100.163). 7.990 - 7.875 = +0.115.

        LoanStream: FICO 760-779 @ 75.01-80 -0.875, cash-out -1.750, loan
        >$1M-$1.5M @ 75.01-80 0, Core DSCR (1.00-1.19) 0, 36-month PPP +0.125
        = -2.500. Par is 7.375% (100.288); the first rung at 102.5 is 8.250%
        (102.663). 8.250 - 7.375 = +0.875.

        Average 0.495, to the nearest 1/8: +0.500.
        """
        llpa = dscr_llpa(
            ltv=D("0.80"), loan_amount=1120000, fico=760, dscr_ratio=D("1.13")
        )
        self.assertEqual(
            _lenders(llpa),
            {"HomeXpress Mortgage": D("0.115"), "LoanStream Mortgage": D("0.875")},
        )
        self.assertEqual(llpa.average_pct, D("0.495"))
        self.assertEqual(llpa.adjustment_pct, D("0.500"))

    def test_740_fico_small_loan_high_ratio(self):
        """$400,000 at 80%, FICO 740, DSCR 1.30.

        HomeXpress: 740 @ 80 +0.750, cash-out -1.250, $300k-$700k +0.250,
        DSCR 1.25+ +0.250, prepay 0 = 0.000: par, +0.000.
        LoanStream: 740-759 @ 75.01-80 -1.000, cash-out -1.750, $250k-$1M
        +0.250, Core >=1.20 +0.375, 36-month PPP +0.125 = -2.000: 7.999%
        (102.038), +0.624. Average 0.312, to 1/8: +0.250.
        """
        llpa = dscr_llpa(
            ltv=D("0.80"), loan_amount=400000, fico=740, dscr_ratio=D("1.30")
        )
        self.assertEqual(
            _lenders(llpa),
            {"HomeXpress Mortgage": D("0.000"), "LoanStream Mortgage": D("0.624")},
        )
        self.assertEqual(llpa.adjustment_pct, D("0.250"))

    def test_a_sheet_that_cannot_reach_par_is_left_out_of_the_average(self):
        """FICO 640 at 70%: HomeXpress -3.250 -0.500 = -3.750 cannot reach par
        (top rung 9.990% at 102.913), so only LoanStream's counts: -2.875
        -0.500, cash-out FICO<680 -0.750, >$1M +0.250, Core 0, PPP +0.125 =
        -3.750, first at par 8.875% (103.976): +1.500."""
        llpa = dscr_llpa(
            ltv=D("0.70"), loan_amount=980000, fico=640, dscr_ratio=D("1.00")
        )
        used = {name: u for name, _adj, u in llpa.lenders}
        self.assertEqual(
            used, {"HomeXpress Mortgage": False, "LoanStream Mortgage": True}
        )
        self.assertEqual(llpa.adjustment_pct, D("1.500"))

    def test_an_na_cell_on_every_sheet_is_not_priced(self):
        """FICO 640 at 80%: NA on both FICO/LTV grids."""
        self.assertIsNone(
            dscr_llpa(
                ltv=D("0.80"), loan_amount=1120000, fico=640, dscr_ratio=D("1.00")
            )
        )

    def test_the_sheets_are_the_two_dscr_files(self):
        sheets = load_sheets("dscr")
        self.assertEqual(
            [(s["lender"], s["_file"]) for s in sheets],
            [
                ("HomeXpress Mortgage", "homexpress_dscr_2026-10-14.json"),
                ("LoanStream Mortgage", "loanstream_dscr_2026-09-28.json"),
            ],
        )


def _door(value, lien, payment, rent, escrow=None, property_type="Single Family"):
    """A dscr.portfolio() door. escrow None: P&I basis (no escrow on file)."""
    value, lien, payment = D(value), D(lien), D(payment)
    return {
        "address": "1 Test St",
        "estimated_value": value,
        "open_loan_balance": lien,
        "open_loan_payment": payment,
        "monthly_rent": D(rent) if rent is not None else None,
        "property_type": property_type,
        "debt_service": payment + (D(escrow) if escrow is not None else 0),
        "debt_service_basis": "pitia" if escrow is not None else "pi",
    }


def _kinds(options):
    return [(o["kind"], o["ltv"]) for o in options["options"]]


class PerPropertyPricingTests(SimpleTestCase):
    """dscr_pricing.door_options: one property, its own loan, on the real sheets."""

    # $1,400,000 door, $500,000 lien, $3,000 P&I, $9,000 rent.
    DOOR = ("1400000", "500000", "3000", "9000")

    def test_a_dscr_option_by_hand(self):
        """At 80%: $1,120,000. FICO 760, ratio 1.12 (1.00-1.19 on both sheets):
        +0.500 (LlpaAveragingTests), so 7.25% + 0.50% = 7.75%. 4% closing
        $44,800; net cash $1,120,000 - $500,000 - $44,800 = $575,200."""
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(760)
        )
        at_80 = next(o for o in options["options"] if o["ltv"] == D("0.80"))
        self.assertEqual(at_80["kind"], "dscr")
        self.assertEqual(at_80["loan"], D("1120000.00"))
        self.assertEqual(at_80["rate"], D("0.0775"))
        self.assertEqual(at_80["closing_costs"], D("44800.0000"))
        self.assertEqual(at_80["net_cash"], D("575200.0000"))
        self.assertEqual(
            at_80["payment"], dscr_pricing.monthly_payment(D("1120000"), D("0.0775"))
        )
        self.assertEqual(at_80["dscr_ratio"].quantize(D("0.01")), D("1.12"))
        self.assertFalse(at_80["ratio_assumed"])
        # Keep first, then every 5-point step the sheets price, down to 50%.
        self.assertEqual(_kinds(options)[0], ("keep", None))
        self.assertEqual(
            [ltv for kind, ltv in _kinds(options)[1:]],
            [
                D("0.80"),
                D("0.75"),
                D("0.70"),
                D("0.65"),
                D("0.60"),
                D("0.55"),
                D("0.50"),
            ],
        )

    def test_closing_costs_are_four_percent(self):
        self.assertEqual(dscr_pricing.DSCR_CLOSING_COST_SHARE, D("0.04"))
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(760)
        )
        for o in options["options"][1:]:
            self.assertEqual(o["closing_costs"], o["loan"] * D("0.04"))

    def test_no_rent_is_the_no_ratio_route_at_the_1_00_tier_flagged(self):
        door = _door("1400000", "500000", "3000", None)
        options = dscr_pricing.door_options(door, base_rate=BASE, fico=D(760))
        self.assertEqual(options["ltv_cap"], D("0.70"))
        self.assertTrue(all(o["ratio_assumed"] for o in options["options"][1:]))

    def test_missing_fico_prices_at_640_and_is_flagged(self):
        on_file, used, missing = dscr_pricing.fico_terms(None)
        self.assertEqual((on_file, used, missing), (None, D(640), True))
        self.assertEqual(dscr_pricing.fico_terms(0)[2], True)
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=used
        )
        # A 640 cash-out tops out at 70% on both sheets.
        self.assertEqual(max(o["ltv"] for o in options["options"][1:]), D("0.70"))

    def test_the_floor_is_the_sheets_own(self):
        self.assertEqual(dscr_fico_floor(), 620)
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(620)
        )
        self.assertIn("dscr", {o["kind"] for o in options["options"]})


class HardMoneyTests(SimpleTestCase):
    DOOR = ("1400000", "500000", "3000", "9000")

    def test_no_dscr_lender_means_hard_money_at_70_interest_only(self):
        """FICO 619 is under both floors. Hard money at 70%: $980,000 at 11%
        interest-only = $8,983.33/mo; 4% closing $39,200 + 2 points $19,600;
        net $980,000 - $500,000 - $58,800 = $421,200."""
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(619), hard_money_rate=D("0.11")
        )
        self.assertTrue(options["dscr_declined"])
        hm = options["options"][1]
        self.assertEqual(hm["kind"], dscr_pricing.HARD_MONEY)
        self.assertEqual(hm["ltv"], D("0.70"))
        self.assertEqual(hm["loan"], D("980000.00"))
        self.assertEqual(hm["payment"].quantize(D("0.01")), D("8983.33"))
        self.assertEqual(hm["closing_costs"], D("39200.0000"))
        self.assertEqual(hm["points"], D("19600.00"))
        self.assertEqual(hm["net_cash"], D("421200.0000"))
        self.assertTrue(hm["interest_only"])
        self.assertEqual(hm["term_months"], dscr_pricing.HARD_MONEY_TERM_MONTHS)
        self.assertNotIn("dscr", {o["kind"] for o in options["options"]})

    def test_no_hard_money_base_rate_is_unavailable_never_a_default(self):
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(619), hard_money_rate=None
        )
        self.assertEqual(_kinds(options), [("keep", None)])
        self.assertEqual(
            options["note"], "Unavailable \u2014 set the hard money base rate."
        )

    def test_hard_money_only_where_dscr_declines(self):
        options = dscr_pricing.door_options(
            _door(*self.DOOR), base_rate=BASE, fico=D(760), hard_money_rate=D("0.11")
        )
        self.assertNotIn(
            dscr_pricing.HARD_MONEY, {o["kind"] for o in options["options"]}
        )


class HardMoneyBaseRateTests(TestCase):
    def test_read_from_base_rates_and_none_without_a_row(self):
        from sales_app.models import BaseRate

        BaseRate.objects.update_or_create(
            client_type="hard_money", defaults={"base_rate": D("0.1150")}
        )
        self.assertEqual(dscr_pricing.hard_money_base_rate(), D("0.1150"))
        BaseRate.objects.filter(client_type="hard_money").delete()
        self.assertIsNone(dscr_pricing.hard_money_base_rate())


def _opt(kind, cash, payment):
    return {"kind": kind, "net_cash": D(cash), "payment": D(payment)}


class OptimizerTests(SimpleTestCase):
    """dscr_pricing.choose on three properties, every combination worked by hand.

    A: keep (0, $1,000)   X1 ($50K, $1,400)   X2 ($80K, $1,700)
    B: keep (0, $800)     Y1 ($30K, $1,000)
    C: keep (0, $600)     Z1 ($60K, $1,150, hard money)
    Cash flow = $3,800 rent - total payment (no other debt).
    """

    DOORS = [
        {
            "options": [
                _opt("keep", 0, 1000),
                _opt("dscr", 50000, 1400),
                _opt("dscr", 80000, 1700),
            ]
        },
        {"options": [_opt("keep", 0, 800), _opt("dscr", 30000, 1000)]},
        {"options": [_opt("keep", 0, 600), _opt("hard_money", 60000, 1150)]},
    ]

    @staticmethod
    def cash_flow(cash, payment):
        return D("3800") - payment

    def test_no_request_maximises_cash_with_cash_flow_at_or_above_zero(self):
        """X2+Y1+Z1 is $170K but pays $3,850 (cash flow -$50): out. $140K two
        ways -- X1+Y1+Z1 at $3,550 and X2+keep+Z1 at $3,650 -- tie on cash; the
        lower payment wins."""
        choice, search, unmet = dscr_pricing.choose(self.DOORS, self.cash_flow)
        self.assertEqual(choice, (1, 1, 1))
        self.assertEqual((search, unmet), ("exact", None))

    def test_a_request_is_met_at_the_lowest_payment(self):
        """$100K requested: X2+Y1 ($110K, $3,300) beats X1+Z1 ($110K, $3,350),
        X1+Y1+Z1 ($140K, $3,550) and X2+Z1 ($140K, $3,650)."""
        choice, _search, unmet = dscr_pricing.choose(
            self.DOORS, self.cash_flow, requested_cash=D("100000")
        )
        self.assertEqual(choice, (2, 1, 0))
        self.assertIsNone(unmet)

    def test_a_request_out_of_reach_falls_back_to_the_most_cash_and_says_so(self):
        choice, _search, unmet = dscr_pricing.choose(
            self.DOORS, self.cash_flow, requested_cash=D("500000")
        )
        self.assertEqual((choice, unmet), ((1, 1, 1), "requested_cash"))

    def test_zero_requested_is_the_lowest_payment(self):
        choice, _search, _unmet = dscr_pricing.choose(
            self.DOORS, self.cash_flow, requested_cash=D("0")
        )
        self.assertEqual(choice, (0, 0, 0))

    def test_the_objective_is_one_function(self):
        self.assertIsNone(
            dscr_pricing.objective(D(1), D(1), D(-1), requested_cash=None)
        )
        self.assertEqual(
            dscr_pricing.objective(D(5), D(2), D(1), requested_cash=None), (D(-5), D(2))
        )

    def test_past_eight_properties_the_search_is_approximate(self):
        doors = [self.DOORS[1]] * 9
        _choice, search, _unmet = dscr_pricing.choose(
            doors, lambda cash, payment: D("100000") - payment
        )
        self.assertEqual(search, "approximate")


class NoStateAdjustmentTests(SimpleTestCase):
    def test_a_state_adjustment_on_a_sheet_never_applies(self):
        """DSCR prices with no state at all, so even a sheet carrying a large
        state LLPA for every state (AK and HI included) prices the same."""
        sheets = load_sheets("dscr")
        with_states = copy.deepcopy(list(sheets))
        every_state = ["AK", "HI", "CA", "NY", "TX", "FL", "OH", "NJ", "IL", "GU", "VI"]
        for sheet in with_states:
            sheet["adjustments"].append(
                {
                    "name": "State hit",
                    "value": "-2.000",
                    "when": {"states": every_state},
                }
            )
        args = dict(ltv=D("0.80"), loan_amount=1120000, fico=760, dscr_ratio=D("1.13"))
        self.assertEqual(
            dscr_llpa(**args, sheets=with_states).adjustment_pct,
            dscr_llpa(**args, sheets=sheets).adjustment_pct,
        )

    def test_no_dscr_sheet_adjustment_is_conditioned_on_state(self):
        for sheet in load_sheets("dscr"):
            for adj in sheet["adjustments"]:
                self.assertNotIn("states", adj["when"], adj["name"])
                self.assertNotIn("high_balance", adj["when"], adj["name"])

    def test_door_options_take_no_state(self):
        with self.assertRaises(TypeError):
            dscr_pricing.door_options(
                _door("500000", "0", "0", "4000"),
                base_rate=BASE,
                fico=D(760),
                state="AK",
            )


class PaymentAndUnitsTests(SimpleTestCase):
    def test_the_payment_is_the_engines(self):
        from sales_app.services import calculate_payment_without_escrow

        self.assertEqual(
            dscr_pricing.monthly_payment(D("1120000"), D("0.0775")),
            D(str(calculate_payment_without_escrow(0.0775, 1120000.0, 360))),
        )
        self.assertEqual(dscr_pricing.monthly_payment(D("0"), D("0.0775")), D("0"))

    def test_units_from_the_doors(self):
        self.assertEqual(dscr_pricing.door_units(["Single Family", None]), 1)
        self.assertEqual(dscr_pricing.door_units(["Single Family", "Duplex"]), 2)
        self.assertEqual(dscr_pricing.door_units(["TRIPLEX", "Duplex"]), 3)

    def test_two_to_four_units_cost_more(self):
        one = dscr_pricing.door_options(
            _door("500000", "0", "0", "4000"), base_rate=BASE, fico=D(760)
        )["options"][1]
        three = dscr_pricing.door_options(
            _door("500000", "0", "0", "4000", property_type="Triplex"),
            base_rate=BASE,
            fico=D(760),
        )["options"][1]
        self.assertGreaterEqual(three["rate"], one["rate"])


def _seed():
    call_command("seed_dscr_demo_clients", "--commit", stdout=StringIO())
    return Users.objects.get(email="dscr-demo-marcus@example.com")


class BookAndDashboardAgreeTests(TestCase):
    """One client through the DSCR dashboard, the portal panels and the DSCR book."""

    CALCULATED = {
        "calculated_data": {
            "calculatedData": {
                "totalNonMortgagePayment": 3526,
                "nonMortgageBalance": 176600,
            },
            "financialData": {},
        }
    }

    def _surfaces(self, fico):
        from sales_app import views

        user = _seed()
        Users.objects.filter(pk=user.pk).update(fico=fico)
        with mock.patch(
            "sales_app.services.get_client_base_rate", return_value=float(BASE)
        ), mock.patch.object(
            views, "prepare_book_context", return_value=copy.deepcopy(self.CALCULATED)
        ):
            dashboard = dscr.dashboard_context(
                user.user_id, total_non_mortgage_payment=3526
            )
            book = views._dscr_book_context(user.user_id)
        return dashboard, book

    def _assert_same_terms(self, dashboard, book):
        p = dashboard["projection"]
        self.assertTrue(p["available"], p.get("unavailable_reason"))
        m = p["max_cash"]
        flow, cash = book["dscr_cashflow"], book["dscr_cash"]
        self.assertEqual(flow["new_loan_rate"], p["rate"])
        self.assertEqual(flow["new_loan_amount"], m["new_loan"])
        self.assertEqual(cash["new_loan"], m["new_loan"])
        self.assertEqual(flow["new_loan_payment"], m["new_loan_payment"])
        self.assertEqual(flow["pitia_new"], m["door_service"])
        self.assertEqual(cash["closing_costs"], m["closing_costs"] + m["points"])
        self.assertEqual(cash["properties"], m["properties"])
        self.assertEqual(flow["properties"], m["properties"])
        self.assertEqual(cash["cash_in_hand"], m["cash_at_closing"])
        self.assertEqual(flow["cash_flow_new"], m["cash_flow"])
        self.assertEqual(flow["cash_flow_today"], p["current"]["cash_flow"])
        self.assertEqual(cash["ltv_percent"], int(p["ltv_cap"] * 100))
        # The portal's DSCR panels read the same projection.
        scenarios = dscr.scenarios_context(p, dashboard["verdict"])
        self.assertEqual(scenarios["rate_pct"], p["rate_pct"])
        max_row = next(
            r for r in scenarios["rows"] if r["label"] == "Cash-out · the plan"
        )
        self.assertEqual(max_row["new_loan"], m["new_loan"])
        self.assertEqual(max_row["pitia"], m["door_service"])
        self.assertEqual(max_row["properties"], m["properties"])

    def test_same_terms_with_a_fico_on_file(self):
        dashboard, book = self._surfaces(fico=760)
        self._assert_same_terms(dashboard, book)
        self.assertFalse(book["dscr_cashflow"]["fico_missing_assumed_640"])
        self.assertFalse(dashboard["projection"]["fico_missing_assumed_640"])
        # Priced off the sheets, not the raw base rate.
        self.assertNotEqual(dashboard["projection"]["rate"], BASE)

    def test_same_terms_and_the_flag_with_no_fico(self):
        dashboard, book = self._surfaces(fico=None)
        self._assert_same_terms(dashboard, book)
        self.assertTrue(dashboard["projection"]["fico_missing_assumed_640"])
        self.assertTrue(book["dscr_cashflow"]["fico_missing_assumed_640"])
        self.assertTrue(book["dscr_cash"]["fico_missing_assumed_640"])
        eligibility = dscr.eligibility_context(
            dashboard["verdict"], dashboard["projection"], None
        )
        self.assertTrue(eligibility["fico_missing_assumed_640"])

    def test_below_the_floor_both_surfaces_go_to_hard_money(self):
        """The test runner seeds every base_rates row, hard_money included."""
        dashboard, book = self._surfaces(fico=580)
        self._assert_same_terms(dashboard, book)
        kinds = {r["kind"] for r in dashboard["projection"]["max_cash"]["properties"]}
        self.assertNotIn("dscr", kinds)
        self.assertIn(dscr_pricing.HARD_MONEY, kinds)
        from django.template.loader import render_to_string

        table = render_to_string(
            "partials/dscr_plan_table.html", {"plan": book["dscr_cash"]["properties"]}
        )
        self.assertIn("Hard money", table)

    def test_below_the_floor_with_no_hard_money_rate_says_so(self):
        from sales_app.models import BaseRate

        BaseRate.objects.filter(client_type="hard_money").delete()
        dashboard, book = self._surfaces(fico=580)
        rows = dashboard["projection"]["max_cash"]["properties"]
        self.assertEqual({r["kind"] for r in rows}, {"keep"})
        self.assertIn(
            "set the hard money base rate", dashboard["projection"]["rate_note"]
        )
        self.assertEqual(book["dscr_cash"]["properties"], rows)

    def test_the_flag_renders_on_the_book(self):
        from django.template.loader import render_to_string

        _dashboard, book = self._surfaces(fico=None)
        page = render_to_string(
            "partials/dscr_book/cash_flow_page.html",
            {**book, "request": mock.MagicMock(scheme="https", get_host=lambda: "x")},
        )
        self.assertIn("ficoMissingAssumed640", page)


class BookTermsTests(SimpleTestCase):
    def test_unpriced_projection_leaves_the_book_unknown(self):
        terms = dscr_projection.book_terms(
            {"available": False, "unavailable_reason": "why"}
        )
        flow = dscr_book.cashflow_summary({}, {}, terms=terms)
        cash = dscr_book.cash_available_summary({}, {}, terms=terms)
        self.assertIsNone(flow["pitia_new"])
        self.assertIsNone(flow["new_loan_amount"])
        self.assertIsNone(cash["new_loan"])
        self.assertIsNone(cash["cash_in_hand"])
        self.assertEqual(flow["unavailable_reason"], "why")


@override_settings(SECURE_SSL_REDIRECT=False)
class _LoggedInWithMarcus(TestCase):
    """A logged-in rep and the seeded Marcus Bennett DSCR client, FICO cleared."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django_otp.plugins.otp_totp.models import TOTPDevice

        for patcher in (
            mock.patch("auth_app.signals.DEBUG", True),
            mock.patch(
                "sales_app.services.get_client_base_rate", return_value=float(BASE)
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.staff = get_user_model().objects.create_user(
            username="dscrfico", password="TestPass123!@#", email="fico@example.com"
        )
        self.client.force_login(self.staff)
        device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        patcher = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = _seed()
        Users.objects.filter(pk=self.user.pk).update(fico=None)


class FicoPromptTests(_LoggedInWithMarcus):
    """Missing FICO: a prompt on the DSCR dashboard and the portal panel; the
    rep's entry is saved on the client and logged who / when."""

    def test_the_dashboard_prompts_for_a_fico(self):
        page = self.client.get(reverse("dscr_dashboard_view", args=[self.user.user_id]))
        self.assertContains(page, 'id="ficoMissingAssumed640"')
        self.assertContains(page, reverse("save_dscr_fico", args=[self.user.user_id]))

    def test_the_portal_panel_prompts_for_a_fico(self):
        page = self.client.get(reverse("user_detail", args=[self.user.user_id]))
        self.assertContains(page, 'id="ficoMissingAssumed640"')

    def test_a_rep_entry_is_saved_and_logged(self):
        from sales_app.models import ClientFieldEdit

        target = reverse("dscr_dashboard_view", args=[self.user.user_id])
        response = self.client.post(
            reverse("save_dscr_fico", args=[self.user.user_id]),
            {"fico": "712", "next": target},
        )
        self.assertRedirects(response, target, fetch_redirect_response=False)
        self.assertEqual(Users.objects.get(pk=self.user.pk).fico, 712)
        edit = ClientFieldEdit.objects.get(user_id=self.user.user_id, field_key="fico")
        self.assertEqual(
            (edit.old_value, edit.new_value, edit.screen, edit.edited_by),
            ("", "712", "dscr_fico", "dscrfico"),
        )
        self.assertIsNotNone(edit.edited_at)
        page = self.client.get(target)
        self.assertNotContains(page, 'id="ficoMissingAssumed640"')

    def test_a_bad_entry_is_refused_and_nothing_is_logged(self):
        from sales_app.models import ClientFieldEdit

        self.client.post(
            reverse("save_dscr_fico", args=[self.user.user_id]), {"fico": "99"}
        )
        self.assertIsNone(Users.objects.get(pk=self.user.pk).fico)
        self.assertFalse(
            ClientFieldEdit.objects.filter(user_id=self.user.user_id).exists()
        )

    def test_an_offsite_next_is_ignored(self):
        response = self.client.post(
            reverse("save_dscr_fico", args=[self.user.user_id]),
            {"fico": "700", "next": "https://evil.example/"},
        )
        self.assertEqual(
            response["Location"],
            reverse("dscr_dashboard_view", args=[self.user.user_id]),
        )


class ParityFixesTests(_LoggedInWithMarcus):
    """The DSCR disagreements the surface-parity check found (2026-10-22)."""

    def setUp(self):
        super().setUp()
        Users.objects.filter(pk=self.user.pk).update(fico=760)

    def _plan(self, total_non_mortgage_payment=None):
        return dscr.dashboard_context(
            self.user.user_id, total_non_mortgage_payment=total_non_mortgage_payment
        )["projection"]

    def test_business_debt_is_added_to_the_engines_consumer_total(self):
        """The engine's $1,241 leaves out the $2,285 of business payments the
        rep typed; today is $3,526, and clearing it never goes below $0."""
        p = self._plan(total_non_mortgage_payment=1241)
        self.assertEqual(p["current"]["debt_payment"], D("3526"))
        self.assertGreaterEqual(p["max_cash"]["debt_payment"], 0)

    def test_the_dscr_book_headline_is_the_plans_cash_out(self):
        from django.template.loader import render_to_string

        from sales_app.templatetags.filters import compact_money

        plan = self._plan()
        page = render_to_string(
            "partials/dscr_book/cash_available_page.html",
            {
                "dscr_cash": {
                    "cash_available": plan["max_cash"]["cash_available"],
                    "cash_in_hand": plan["max_cash"]["cash_at_closing"],
                },
                "page_label": "10 / 20",
                "request": mock.MagicMock(scheme="https", get_host=lambda: "x"),
            },
        )
        self.assertIn(compact_money(plan["max_cash"]["cash_available"]), page)
        self.assertIn("10 / 20", page)

    def test_soft_pull_totals_leave_out_dscr_business_debt(self):
        page = self.client.get(reverse("soft_pull_view", args=[self.user.user_id]))
        # Personal debt only: $18,400 card + $31,200 auto.
        self.assertEqual(page.context["non_mortgage_balance_total"], D("49600"))
