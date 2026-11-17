"""EXSTNGIMPL-303: the DSCR figures on the portal's client record.

A rep reads these on a call, so the tests are mostly about what the record
says when a figure is NOT knowable. The codebase's rule throughout is that
None and zero are different claims, and a portfolio page is where that matters
most: "we have no rent for this door" and "this door earns nothing" lead to
opposite conversations.
"""

import unittest
from decimal import Decimal
from unittest import mock

from sales_app import dscr


def _row(**over):
    """One property as dscr.property_rows() yields it."""
    row = {
        "entry": None,
        "id": 1,
        "address": "1 Test St",
        "is_primary": False,
        "source": "prefi",
        "is_manual": False,
        "estimated_value": Decimal("300000"),
        "estimated_equity": Decimal("150000"),
        "available_equity": Decimal("90000"),
        "open_loan_balance": Decimal("150000"),
        "open_loan_payment": Decimal("1000"),
        "monthly_rent": Decimal("2000"),
        "rent_source": "prefi",
        "monthly_taxes": Decimal("300"),
        "monthly_insurance": Decimal("100"),
        "monthly_hoa": Decimal("0"),
        "debt_service": Decimal("1400"),
        "debt_service_basis": "pitia",
        "property_type": "SFR",
    }
    row.update(over)
    return row


def _context(rows):
    """client_record_context over a fixed set of property rows.

    The county-limit lookups are stubbed as well as the rows: left live they
    try to fetch the HUD and GSE tables over the network on a cold cache,
    which took these tests from milliseconds to 158 seconds and would do the
    same in CI. The second track has its own tests for the limits.
    """
    with mock.patch.object(dscr, "property_rows", return_value=rows), mock.patch(
        "sales_app.utils.hud_fha_limits.lookup_fha_loan_limit", return_value=None
    ), mock.patch(
        "sales_app.utils.hud_fha_limits.lookup_conventional_loan_limit",
        return_value=None,
    ):
        return dscr.client_record_context(1)


class NoPortfolioTests(unittest.TestCase):
    def test_a_client_with_no_properties_says_so(self):
        """Not an empty portfolio of zeros -- a data gap the rep should see."""
        self.assertEqual(_context([]), {"has_portfolio": False})


class TheFiguresTests(unittest.TestCase):
    def test_cash_flow_is_rent_less_pitia(self):
        c = _context([_row(), _row(id=2)])
        self.assertEqual(c["portfolio_rent"], Decimal("4000"))
        self.assertEqual(c["portfolio_pitia"], Decimal("2800"))
        self.assertEqual(c["cashflow_monthly"], Decimal("1200"))
        self.assertEqual(c["cashflow_yearly"], Decimal("14400"))

    def test_per_door_divides_by_the_doors(self):
        c = _context([_row(), _row(id=2)])
        self.assertEqual(c["cashflow_per_door_monthly"], Decimal("600.00"))
        self.assertEqual(c["cashflow_per_door_yearly"], Decimal("7200.00"))

    def test_blended_dscr_is_rent_over_pitia(self):
        c = _context([_row(), _row(id=2)])
        self.assertEqual(c["blended_dscr"], Decimal("1.43"))

    def test_the_eligible_total_agrees_with_the_rows(self):
        """The total row is what the rep checks the table against."""
        c = _context(
            [
                _row(),
                _row(
                    id=2,
                    estimated_value=Decimal("200000"),
                    open_loan_balance=Decimal("100000"),
                ),
            ]
        )
        self.assertEqual(c["eligible_total"]["value"], Decimal("500000"))
        self.assertEqual(c["eligible_total"]["lien"], Decimal("250000"))
        self.assertEqual(c["eligible_total"]["doors"], 2)
        self.assertEqual(c["eligible_total"]["dscr"], c["blended_dscr"])


class WhatIsNotKnowableStaysNoneTests(unittest.TestCase):
    def test_a_door_with_no_rent_has_no_dscr(self):
        c = _context([_row(monthly_rent=None)])
        self.assertIsNone(c["rows"][0]["dscr"])

    def test_a_door_with_no_rent_does_not_read_as_zero_rent(self):
        c = _context([_row(monthly_rent=None)])
        self.assertNotEqual(c["rows"][0]["rent"], 0)
        self.assertIsNone(c["rows"][0]["rent"])

    def test_a_door_without_a_payment_is_measured_around_not_voided(self):
        """This was all-or-nothing, and the EXSTNGIMPL-303 review changed it.

        Voiding the whole portfolio hid a figure the rep could have had, and
        it disagreed with dscr_ratio(), which the Benefits panel and the
        Eligibility card read -- one client, one page, two answers.

        The door is now left out of BOTH the rent and the PITIA, and the page
        says how many doors the figures cover. What it must never do is keep
        the door's cost while dropping its income.
        """
        c = _context([_row(), _row(id=2, debt_service=None)])
        self.assertEqual(c["portfolio_pitia"], Decimal("1400"))
        self.assertEqual(c["blended_dscr"], Decimal("1.43"))
        self.assertEqual(c["doors_counted"], 1)
        self.assertEqual(c["doors_excluded"], 1)
        self.assertEqual(c["doors"], 2, "the client still owns two doors")

    def test_a_zero_pitia_does_not_divide(self):
        c = _context([_row(debt_service=Decimal("0"))])
        self.assertIsNone(c["blended_dscr"])

    def test_a_door_with_no_value_has_no_ltv(self):
        c = _context([_row(estimated_value=None)])
        self.assertIsNone(c["rows"][0]["ltv"])

    def test_partial_escrow_is_flagged_rather_than_passed_off_as_pitia(self):
        c = _context([_row(debt_service_basis="pi")])
        self.assertEqual(c["rows"][0]["pitia_basis"], "pi")


class ThePrimaryIsNotADoorTests(unittest.TestCase):
    """The reason the page can say "DSCR" at all without overclaiming.

    A DSCR loan cannot sit on an owner-occupied home, so the primary has to be
    outside every figure on the page and visibly so -- otherwise the portfolio
    totals quietly describe property the product cannot lend on.
    """

    ROWS = [
        _row(
            is_primary=True,
            address="Home",
            estimated_value=Decimal("400000"),
            monthly_rent=None,
            debt_service=Decimal("2000"),
        ),
        _row(id=2),
    ]

    def test_the_primary_is_excluded_from_the_totals(self):
        c = _context(self.ROWS)
        self.assertEqual(c["doors"], 1)
        self.assertEqual(c["portfolio_value"], Decimal("300000"))
        self.assertEqual(c["portfolio_pitia"], Decimal("1400"))

    def test_the_primary_is_listed_with_its_reason_and_a_way_forward(self):
        c = _context(self.ROWS)
        self.assertEqual(len(c["not_eligible"]), 1)
        entry = c["not_eligible"][0]
        self.assertIn("primary residence", entry["reason"])
        self.assertEqual(entry["alternate"], dscr.PRIMARY_ALTERNATE_PATH)

    def test_the_file_is_marked_not_eligible_with_the_reason(self):
        c = _context(self.ROWS)
        self.assertFalse(c["eligible"])
        self.assertEqual(c["eligibility_reason"], "owner-occupied")

    def test_an_investor_with_no_home_on_file_is_eligible(self):
        c = _context([_row()])
        self.assertTrue(c["eligible"])
        self.assertIsNone(c["eligibility_reason"])
        self.assertEqual(c["not_eligible"], [])


class GapsAreCountedForTheTableToMarkTests(unittest.TestCase):
    def test_missing_rent_and_escrow_are_reported(self):
        c = _context([_row(monthly_rent=None), _row(id=2, debt_service_basis="pi")])
        self.assertEqual(c["doors_missing_rent"], 1)
        self.assertEqual(c["doors_missing_escrow"], 1)


def _projection(**over):
    """A priced projection, as dscr_projection.project() returns it."""
    plan = {
        "coverage": Decimal("1.11"),
        "total_payment": Decimal("8821"),
        "cash_available": Decimal("300000"),
        "cash_flow": Decimal("949"),
        "cash_at_closing": Decimal("300000"),
        "payment_change": Decimal("-2385"),
        "door_service": Decimal("8821"),
        "cleared": {"balance": Decimal("0")},
    }
    plan.update(over.pop("max_cash", {}))
    p = {
        "available": True,
        "ltv_cap": Decimal("0.8"),
        "rate_pct": Decimal("7.000"),
        "gross_rent": Decimal("9770"),
        "term_months": 360,
        "current": {"total_payment": Decimal("6436"), "cash_flow": Decimal("3334")},
        "max_cash": plan,
    }
    p.update(over)
    return p


COVERAGE = {"ratio": Decimal("1.52")}


class BenefitsOverviewTests(unittest.TestCase):
    def test_an_unpriced_projection_renders_nothing(self):
        """Better the dashboard's own reason than a panel of em dashes."""
        self.assertIsNone(dscr.benefits_overview({"available": False}, COVERAGE))
        self.assertIsNone(dscr.benefits_overview(None, COVERAGE))

    def test_the_two_columns_come_from_now_and_the_max_ltv_route(self):
        b = dscr.benefits_overview(_projection(), COVERAGE)
        self.assertEqual(b["current"]["dscr"], Decimal("1.52"))
        self.assertEqual(b["current"]["cash_flow"], Decimal("3334"))
        self.assertEqual(b["goodloan"]["dscr"], Decimal("1.11"))
        self.assertEqual(b["goodloan"]["cash_out"], Decimal("300000"))

    def test_the_cash_flow_shows_the_two_halves_it_came_from(self):
        """The record prints "Rent X - PITIA Y" under a thin cash flow."""
        b = dscr.benefits_overview(_projection(), COVERAGE)
        self.assertEqual(b["goodloan"]["rent"], Decimal("9770"))
        self.assertEqual(b["goodloan"]["pitia"], Decimal("8821"))
        self.assertEqual(
            b["goodloan"]["rent"] - b["goodloan"]["pitia"],
            b["goodloan"]["cash_flow"],
        )

    def test_the_terms_the_column_is_priced_on_travel_with_it(self):
        """A DSCR without the structure behind it is not a quote."""
        b = dscr.benefits_overview(_projection(), COVERAGE)
        self.assertEqual(b["goodloan"]["ltv_pct"], Decimal("80"))
        self.assertEqual(b["goodloan"]["term_months"], 360)


class PaymentReductionIsOnlyEverAReductionTests(unittest.TestCase):
    """283262's real shape: the cash-out grows the loan and the payment rises.

    payment_change is the payment today less the payment after, so it goes
    negative whenever the new loan is bigger -- which for a cash-out is most
    of the time. Printing -$2,385 under "Payment Reduction" states the
    opposite of what happened.
    """

    def test_a_rising_payment_is_not_reported_as_a_reduction(self):
        b = dscr.benefits_overview(_projection(), COVERAGE)
        self.assertIsNone(b["difference"]["payment_reduction"])
        self.assertEqual(b["difference"]["payment_increase"], Decimal("2385"))

    def test_a_real_reduction_is_reported(self):
        b = dscr.benefits_overview(
            _projection(max_cash={"payment_change": Decimal("412")}), COVERAGE
        )
        self.assertEqual(b["difference"]["payment_reduction"], Decimal("412"))
        self.assertIsNone(b["difference"]["payment_increase"])

    def test_an_unchanged_payment_is_neither(self):
        b = dscr.benefits_overview(
            _projection(max_cash={"payment_change": Decimal("0")}), COVERAGE
        )
        self.assertIsNone(b["difference"]["payment_reduction"])
        self.assertIsNone(b["difference"]["payment_increase"])


class LeftAfterPayoffTests(unittest.TestCase):
    def test_it_is_the_cash_less_the_debt_it_clears(self):
        b = dscr.benefits_overview(
            _projection(
                max_cash={
                    "cash_at_closing": Decimal("143313"),
                    "cleared": {"balance": Decimal("92752")},
                }
            ),
            COVERAGE,
        )
        self.assertEqual(b["difference"]["left_after_payoff"], Decimal("50561"))
        self.assertEqual(b["difference"]["consumer_debt_cleared"], Decimal("92752"))

    def test_an_unknown_cash_figure_leaves_it_unknown(self):
        b = dscr.benefits_overview(
            _projection(max_cash={"cash_at_closing": None}), COVERAGE
        )
        self.assertIsNone(b["difference"]["left_after_payoff"])


class OnlyOneBenefitsPanelRendersTests(unittest.TestCase):
    """A DSCR client must not see two "Benefits overview" headings.

    The panels answer the same question with different definitions -- one is
    the primary mortgage's term and blended rate, the other the portfolio's
    DSCR and cash flow -- so showing both left a rep choosing between them.
    Checked against the template source rather than a render: user_detail
    needs most of the client context to render at all, and the thing worth
    pinning here is the guard, not the markup.
    """

    SECTION = '<div class="col-md-12 mb-4 benefits-overview-section">'

    def _source(self):
        from pathlib import Path
        from django.conf import settings

        return Path(settings.BASE_DIR, "templates", "user_detail.html").read_text()

    def test_there_are_exactly_two_panels_each_behind_its_own_guard(self):
        src = self._source()
        starts = [i for i in range(len(src)) if src.startswith(self.SECTION, i)]
        self.assertEqual(len(starts), 2, "expected a DSCR panel and a generic one")

        dscr_panel, generic_panel = starts
        # Each panel's guard is the nearest {% if %} above it.
        self.assertIn("{% if dscr_benefits %}", src[:dscr_panel][-400:])
        self.assertIn("{% if not dscr_benefits %}", src[:generic_panel][-700:])

    def test_the_generic_panel_is_the_one_carrying_the_mortgage_rows(self):
        """Guards against the two guards being swapped."""
        src = self._source()
        starts = [i for i in range(len(src)) if src.startswith(self.SECTION, i)]
        generic = src[starts[1] :]
        self.assertIn("Remaining Term Now", generic[:12000])
        dscr_panel = src[starts[0] : starts[1]]
        self.assertIn("Blended DSCR GoodLoan", dscr_panel)
        self.assertNotIn("Remaining Term Now", dscr_panel)


class TheAddressSplitsForTheTableTests(unittest.TestCase):
    """The table shows the street in bold with the locality under it.

    The vendor stores both halves in one newline-separated field, so the split
    happens here rather than in the template.
    """

    def test_a_two_line_address_splits(self):
        c = _context([_row(address="118 Maple Ave\nSaint Cloud, FL 34769")])
        self.assertEqual(c["rows"][0]["street"], "118 Maple Ave")
        self.assertEqual(c["rows"][0]["locality"], "Saint Cloud, FL 34769")

    def test_an_address_on_one_line_keeps_it_all_as_the_street(self):
        """Nothing is dropped on an address shaped differently."""
        c = _context([_row(address="118 Maple Ave")])
        self.assertEqual(c["rows"][0]["street"], "118 Maple Ave")
        self.assertEqual(c["rows"][0]["locality"], "")

    def test_a_missing_address_does_not_raise(self):
        c = _context([_row(address=None)])
        self.assertEqual(c["rows"][0]["street"], "")

    def test_the_property_type_reaches_the_row(self):
        c = _context([_row(property_type="SFR")])
        self.assertEqual(c["rows"][0]["property_type"], "SFR")


def _primary(**over):
    row = {
        "street": "3668 Scarlet Oak Dr",
        "locality": "Saint Cloud, FL 34771",
        "value": Decimal("465000"),
        "lien": Decimal("291687"),
    }
    row.update(over)
    return row


def _track(
    primary=None,
    *,
    state="FL",
    zip_code="34771",
    has_va_lien=True,
    fha=Decimal("524225"),
    conventional=Decimal("806500")
):
    with mock.patch(
        "sales_app.utils.hud_fha_limits.lookup_fha_loan_limit", return_value=fha
    ), mock.patch(
        "sales_app.utils.hud_fha_limits.lookup_conventional_loan_limit",
        return_value=conventional,
    ):
        return dscr.second_track_context(
            _primary() if primary is None else primary,
            state=state,
            zip_code=zip_code,
            has_va_lien=has_va_lien,
        )


class SecondTrackTests(unittest.TestCase):
    """The primary residence cannot take a DSCR loan, so its equity is priced
    against the three cash-out programs it can take.

    Figures checked against the record mock supplied with the ticket, which is
    the only worked example anyone has agreed.
    """

    def _row(self, track, name):
        return next(r for r in track["rows"] if r["program"] == name)

    def test_it_reproduces_the_mock(self):
        t = _track()
        va = self._row(t, "VA cash-out")
        self.assertEqual(va["max_ltv_pct"], Decimal("100"))
        self.assertEqual(va["max_loan"], Decimal("465000.00"))
        self.assertEqual(va["cash_out"], Decimal("173313.00"))
        for name in ("Conventional cash-out", "FHA cash-out"):
            row = self._row(t, name)
            self.assertEqual(row["max_ltv_pct"], Decimal("80"))
            self.assertEqual(row["max_loan"], Decimal("372000.00"))
            self.assertEqual(row["cash_out"], Decimal("80313.00"))

    def test_the_best_row_is_the_one_releasing_most_cash(self):
        self.assertEqual(_track()["best"], "VA cash-out")

    def test_the_county_limit_binds_when_it_is_lower_than_the_ltv_cap(self):
        """Max loan is the cap or the limit, whichever is smaller."""
        t = _track(fha=Decimal("300000"))
        self.assertEqual(self._row(t, "FHA cash-out")["max_loan"], Decimal("300000"))
        # the conventional limit is untouched, so its cap still binds
        self.assertEqual(
            self._row(t, "Conventional cash-out")["max_loan"], Decimal("372000.00")
        )


class TheVaRowNeedsAVaLienTests(unittest.TestCase):
    """100% LTV is the one number a rep must not quote without the lien.

    va_loan_date is the only thing on file that says the existing lien is a VA
    loan. Without it the row is dropped rather than shown ineligible -- an
    empty 100% row invites the quote anyway.
    """

    def test_no_va_lien_drops_the_row(self):
        t = _track(has_va_lien=False)
        self.assertNotIn("VA cash-out", [r["program"] for r in t["rows"]])
        self.assertEqual(len(t["rows"]), 2)

    def test_the_best_row_is_recomputed_without_it(self):
        self.assertEqual(_track(has_va_lien=False)["best"], "Conventional cash-out")


class WhenTheLimitsAreUnknownTests(unittest.TestCase):
    """283262's ZIP is "2", so neither lookup resolves.

    The rows then size on the LTV cap alone, and the page says so -- a missing
    limit is not the same as no limit, and only VA has no limit.
    """

    def test_rows_fall_back_to_the_ltv_cap(self):
        t = _track(fha=None, conventional=None)
        self.assertTrue(t["limits_unavailable"])
        row = next(r for r in t["rows"] if r["program"] == "FHA cash-out")
        self.assertEqual(row["max_loan"], Decimal("372000.00"))
        self.assertIsNone(row["limit"])

    def test_one_limit_present_is_not_reported_as_unavailable(self):
        t = _track(fha=None)
        self.assertFalse(t["limits_unavailable"])


class SecondTrackEdgesTests(unittest.TestCase):
    def test_no_primary_means_no_second_track(self):
        self.assertIsNone(dscr.second_track_context(None, state="FL", zip_code="34771"))

    def test_an_unvalued_primary_cannot_be_priced(self):
        self.assertIsNone(_track(_primary(value=None)))

    def test_a_lien_above_the_cap_releases_nothing_rather_than_a_negative(self):
        """It does not owe the client money."""
        t = _track(_primary(lien=Decimal("460000")))
        self.assertEqual(
            next(r for r in t["rows"] if r["program"] == "FHA cash-out")["cash_out"],
            Decimal("0"),
        )

    def test_a_missing_lien_leaves_cash_out_unknown(self):
        t = _track(_primary(lien=None))
        self.assertIsNone(
            next(r for r in t["rows"] if r["program"] == "VA cash-out")["cash_out"]
        )


def _projection_for_scenarios(**over):
    """A priced projection, as dscr_projection.project() returns it."""
    p = {
        "available": True,
        "ltv_cap": Decimal("0.8"),
        "rate": Decimal("0.07"),
        "rate_pct": Decimal("7.000"),
        "rate_note": None,
        "term_months": 360,
        "door_count": 4,
        "door_value": Decimal("1300000"),
        "liens": Decimal("740000"),
        "escrow": Decimal("1902"),
        "gross_rent": Decimal("9770"),
        "debt_to_clear": {"balance": Decimal("0"), "payment": Decimal("0")},
        "current": {"door_service": Decimal("6436"), "total_payment": Decimal("6436")},
        "max_cash": {
            "new_loan": Decimal("1040000"),
            "cash_available": Decimal("300000"),
            "cash_at_closing": Decimal("300000"),
            "door_service": Decimal("8821"),
            "total_payment": Decimal("8821"),
            "coverage": Decimal("1.11"),
            "cleared": {"balance": Decimal("0")},
        },
        "cash_flow": {
            "new_loan": Decimal("740000"),
            "cash_available": Decimal("0"),
            "door_service": Decimal("6825"),
            "coverage": Decimal("1.43"),
            "cleared": {"balance": Decimal("0")},
        },
    }
    p.update(over)
    return p


VERDICT = {"ratio": Decimal("1.52"), "min_coverage": Decimal("1.00")}


class ScenarioTableTests(unittest.TestCase):
    def _labels(self, s):
        return [r["label"] for r in s["rows"]]

    def test_an_unpriced_projection_renders_nothing(self):
        self.assertIsNone(dscr.scenarios_context({"available": False}, VERDICT))
        self.assertIsNone(dscr.scenarios_context(None, VERDICT))
        self.assertIsNone(dscr.scenarios_context(_projection_for_scenarios(), None))

    def test_the_rows_are_current_rate_and_term_and_the_max_cash_out(self):
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        self.assertEqual(
            self._labels(s),
            ["Current", "Rate & term", "Cash-out · the plan"],
        )

    def test_the_debt_payoff_row_appears_only_when_there_is_debt(self):
        """Without debt it is the rate-and-term row under another name.

        That is not a presentation choice: flow_loan is sized as liens plus
        clearable debt, so with no debt the two rows are the same loan.
        """
        s = dscr.scenarios_context(
            _projection_for_scenarios(
                debt_to_clear={"balance": Decimal("92752"), "payment": Decimal("1881")}
            ),
            VERDICT,
        )
        self.assertIn("Cash-out · debt payoff only", self._labels(s))

    def test_the_max_ltv_row_is_the_recommended_one(self):
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        recommended = [r["label"] for r in s["rows"] if r["recommended"]]
        self.assertEqual(recommended, ["Cash-out · the plan"])

    def test_the_header_states_the_terms_it_modelled(self):
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        self.assertEqual(s["cap_pct"], Decimal("80"))
        self.assertEqual(s["min_coverage"], Decimal("1.00"))
        self.assertEqual(s["term_years"], 30)


class BindingConstraintTests(unittest.TestCase):
    """The column that makes the table worth reading."""

    def test_the_max_ltv_row_says_the_cap_binds(self):
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        row = next(r for r in s["rows"] if r["recommended"])
        self.assertEqual(row["constraint"]["binds"], "LTV cap")
        self.assertIn("80%", row["constraint"]["detail"])

    def test_it_reports_the_room_the_dscr_had(self):
        """What a rep needs: the cap, not the rent, is what stopped this."""
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        row = next(r for r in s["rows"] if r["recommended"])
        self.assertIn("DSCR alone would support", row["constraint"]["detail"])

    def test_a_loan_under_the_cap_says_nothing_binds(self):
        s = dscr.scenarios_context(_projection_for_scenarios(), VERDICT)
        row = next(r for r in s["rows"] if r["label"] == "Rate & term")
        self.assertIsNone(row["constraint"]["binds"])
        self.assertIn("Nothing binds", row["constraint"]["detail"])

    def test_the_current_row_names_the_consumer_layer_when_there_is_one(self):
        s = dscr.scenarios_context(
            _projection_for_scenarios(
                debt_to_clear={"balance": Decimal("92752"), "payment": Decimal("1881")}
            ),
            VERDICT,
        )
        self.assertIn("1,881", s["rows"][0]["constraint"]["detail"])


class LoanSupportedByRentTests(unittest.TestCase):
    """Inverts the annuity: the floor caps PITIA, escrow is fixed, the rest
    is the P&I a loan has to fit inside."""

    def test_the_supported_loan_services_the_rent_at_the_floor(self):
        from sales_app import dscr_projection

        loan = dscr._loan_supported_by_rent(
            Decimal("9770"), Decimal("1902"), Decimal("0.07"), Decimal("1.00")
        )
        pitia = dscr_projection.monthly_payment(loan, Decimal("0.07")) + Decimal("1902")
        self.assertAlmostEqual(float(Decimal("9770") / pitia), 1.00, places=2)

    def test_a_higher_floor_supports_a_smaller_loan(self):
        args = (Decimal("9770"), Decimal("1902"), Decimal("0.07"))
        self.assertLess(
            dscr._loan_supported_by_rent(*args, Decimal("1.25")),
            dscr._loan_supported_by_rent(*args, Decimal("1.00")),
        )

    def test_rent_below_the_escrow_supports_nothing_rather_than_a_negative(self):
        self.assertEqual(
            dscr._loan_supported_by_rent(
                Decimal("1000"), Decimal("1902"), Decimal("0.07"), Decimal("1.00")
            ),
            Decimal("0"),
        )

    def test_a_missing_input_leaves_it_unknown(self):
        for missing in range(4):
            args = [Decimal("9770"), Decimal("1902"), Decimal("0.07"), Decimal("1.00")]
            args[missing] = None
            with self.subTest(missing=missing):
                self.assertIsNone(dscr._loan_supported_by_rent(*args))


def _verdict(**over):
    v = {
        "status": "qualifies",
        "ratio": Decimal("1.52"),
        "ltv": Decimal("0.5692"),
        "min_coverage": Decimal("1.00"),
        "no_ratio_max_ltv": Decimal("0.70"),
        "max_ltv": Decimal("0.8"),
        "basis_note": "Against today's payments and balances, not the new loan.",
    }
    v.update(over)
    return v


class EligibilityCardTests(unittest.TestCase):
    """Reads coverage_verdict's rules back to the rep.

    Deliberately not a second copy of them: every figure comes off the verdict
    the engine already produced, so the card cannot drift from what the file
    actually qualifies for.
    """

    def test_no_verdict_means_no_card(self):
        self.assertIsNone(dscr.eligibility_context(None))

    def test_it_reports_the_route_and_why(self):
        e = dscr.eligibility_context(_verdict())
        self.assertEqual(e["route"], "qualifies")
        self.assertIn("80%", e["route_detail"])

    def test_each_route_has_its_own_words(self):
        for status in ("qualifies", "provisional", "no_ratio", "declined", "unknown"):
            with self.subTest(status=status):
                e = dscr.eligibility_context(_verdict(status=status))
                self.assertTrue(e["route_title"])
                self.assertNotIn("{", e["route_detail"], "unformatted placeholder")

    def test_the_no_ratio_route_quotes_its_own_cap(self):
        """Its cap is 70%, not the 80% the qualifying route gets."""
        e = dscr.eligibility_context(
            _verdict(status="no_ratio", max_ltv=Decimal("0.70"))
        )
        self.assertEqual(e["ltv_max_pct"], Decimal("70"))
        self.assertIn("70%", e["route_detail"])

    def test_leverage_reads_today_against_the_cap(self):
        e = dscr.eligibility_context(_verdict())
        self.assertEqual(e["ltv_now_pct"], Decimal("57"))
        self.assertEqual(e["ltv_max_pct"], Decimal("80"))

    def test_below_floor_is_measured_not_assumed(self):
        self.assertFalse(dscr.eligibility_context(_verdict())["below_floor"])
        self.assertTrue(
            dscr.eligibility_context(_verdict(ratio=Decimal("0.80")))["below_floor"]
        )

    def test_an_unknown_ratio_is_not_below_the_floor(self):
        """None is "we have no ratio", which is not the same as a short one."""
        self.assertFalse(dscr.eligibility_context(_verdict(ratio=None))["below_floor"])

    def test_a_missing_fico_carries_the_pricing_note_instead(self):
        """Pricing an unknown score as excellent is the flattering default
        the rest of this slice refuses."""
        e = dscr.eligibility_context(
            _verdict(),
            {
                "rate_pct": Decimal("7.000"),
                "rate_note": "FICO not on file; priced with no credit adjustment.",
            },
            None,
        )
        self.assertIsNone(e["fico"])
        self.assertIn("not on file", e["rate_note"])


# --------------------------------------------------------------------------- #
# EXSTNGIMPL-303 review: four ways the page could put a wrong number in front
# of a rep on a call. Each class below is the test the review asked for.
# --------------------------------------------------------------------------- #


class TheFloorCanBeWhatBindsTests(unittest.TestCase):
    """max_cash is sized on the LTV cap alone, so it can price under the floor.

    The review's fixture: $9,770 rent, $1,902 escrow, 7%, doors worth $1.6M.
    At 80% that lends $1.28M, prices at 0.94x, and was still marked
    Recommended, shown in green, and labelled "LTV cap binds at 80%".
    """

    def _scenarios(self):
        from sales_app import dscr_projection

        door_value = Decimal("1600000")
        loan = door_value * Decimal("0.8")
        pitia = dscr_projection.monthly_payment(loan, Decimal("0.07")) + Decimal("1902")
        projection = {
            "available": True,
            "ltv_cap": Decimal("0.8"),
            "rate": Decimal("0.07"),
            "rate_pct": Decimal("7.000"),
            "rate_note": None,
            "term_months": 360,
            "door_count": 4,
            "door_value": door_value,
            "liens": Decimal("900000"),
            "escrow": Decimal("1902"),
            "gross_rent": Decimal("9770"),
            "debt_to_clear": {"balance": Decimal("0"), "payment": Decimal("0")},
            "current": {
                "door_service": Decimal("6436"),
                "total_payment": Decimal("6436"),
            },
            "max_cash": {
                "new_loan": loan,
                "cash_available": Decimal("380000"),
                "cash_at_closing": Decimal("380000"),
                "door_service": pitia,
                "total_payment": pitia,
                "coverage": dscr._quantize(Decimal("9770") / pitia),
                "cleared": {"balance": Decimal("0")},
            },
            "cash_flow": {
                "new_loan": Decimal("900000"),
                "cash_available": Decimal("0"),
                "door_service": Decimal("7900"),
                "coverage": Decimal("1.24"),
                "cleared": {"balance": Decimal("0")},
            },
        }
        verdict = {"ratio": Decimal("1.52"), "min_coverage": Decimal("1.00")}
        return projection, verdict, dscr.scenarios_context(projection, verdict)

    def _max_ltv_row(self, s):
        return next(r for r in s["rows"] if r["label"].startswith("Cash-out"))

    def test_a_row_below_the_floor_is_not_recommended(self):
        _, _, s = self._scenarios()
        row = self._max_ltv_row(s)
        self.assertLess(row["dscr"], Decimal("1.00"))
        self.assertFalse(row["recommended"])

    def test_the_constraint_names_the_floor_not_the_cap(self):
        _, _, s = self._scenarios()
        self.assertEqual(self._max_ltv_row(s)["constraint"]["binds"], "DSCR floor")

    def test_the_row_is_flagged_so_it_does_not_render_as_healthy(self):
        _, _, s = self._scenarios()
        self.assertTrue(self._max_ltv_row(s)["below_floor"])

    def test_the_benefits_panel_does_not_present_it_as_the_plan(self):
        projection, verdict, _ = self._scenarios()
        b = dscr.benefits_overview(projection, {"ratio": Decimal("1.52")}, verdict)
        self.assertTrue(b["below_floor"])

    def test_a_healthy_structure_is_still_recommended(self):
        """The guard must not swallow the normal case."""
        projection, verdict, _ = self._scenarios()
        projection["max_cash"]["coverage"] = Decimal("1.11")
        s = dscr.scenarios_context(projection, verdict)
        self.assertTrue(self._max_ltv_row(s)["recommended"])


class OneBlendedDscrPerPageTests(unittest.TestCase):
    """The record computed its own ratio while two other panels read
    dscr_ratio(). With a door missing a payment the page showed "--" in one
    and 2.86x in another."""

    def _both(self, rows):
        with mock.patch.object(dscr, "property_rows", return_value=rows), mock.patch(
            "sales_app.utils.hud_fha_limits.lookup_fha_loan_limit", return_value=None
        ), mock.patch(
            "sales_app.utils.hud_fha_limits.lookup_conventional_loan_limit",
            return_value=None,
        ):
            return dscr.client_record_context(1), dscr.dscr_ratio(1)

    def test_a_door_with_no_payment_gives_one_figure(self):
        record, ratio = self._both(
            [_row(), _row(id=2, debt_service=None, debt_service_basis=None)]
        )
        self.assertEqual(record["blended_dscr"], ratio["ratio"])

    def test_a_door_with_no_rent_gives_one_figure(self):
        record, ratio = self._both([_row(), _row(id=2, monthly_rent=None)])
        self.assertEqual(record["blended_dscr"], ratio["ratio"])

    def test_the_whole_portfolio_still_agrees(self):
        record, ratio = self._both([_row(), _row(id=2)])
        self.assertEqual(record["blended_dscr"], ratio["ratio"])


class MissingRentIsNotZeroRentTests(unittest.TestCase):
    """Rent skipped the door; PITIA did not. Two doors at $2,000 rent and
    $1,400 PITIA, one with no rent, read 0.71x and -$800/mo -- a portfolio
    neither number describes."""

    def _record(self):
        rows = [_row(), _row(id=2, monthly_rent=None)]
        with mock.patch.object(dscr, "property_rows", return_value=rows), mock.patch(
            "sales_app.utils.hud_fha_limits.lookup_fha_loan_limit", return_value=None
        ), mock.patch(
            "sales_app.utils.hud_fha_limits.lookup_conventional_loan_limit",
            return_value=None,
        ):
            return dscr.client_record_context(1)

    def test_it_is_neither_of_the_review_s_numbers(self):
        record = self._record()
        self.assertNotEqual(record["blended_dscr"], Decimal("0.71"))
        self.assertNotEqual(record["cashflow_monthly"], Decimal("-800"))

    def test_the_door_is_out_of_both_halves(self):
        """One door at $2,000 over $1,400 is 1.43x, not 0.71x."""
        record = self._record()
        self.assertEqual(record["blended_dscr"], Decimal("1.43"))
        self.assertEqual(record["cashflow_monthly"], Decimal("600"))

    def test_the_page_can_say_how_many_doors_it_covers(self):
        """The alert has to match what the numbers did."""
        record = self._record()
        self.assertEqual(record["doors_counted"], 1)
        self.assertEqual(record["doors_excluded"], 1)
        self.assertEqual(record["doors"], 2)

    def test_per_door_divides_by_the_doors_it_measured(self):
        self.assertEqual(self._record()["cashflow_per_door_monthly"], Decimal("600.00"))


# --------------------------------------------------------------------------- #
# EXSTNGIMPL-303 review, second round: three ways the table still read as
# healthier, or tidier, than the file behind it.
# --------------------------------------------------------------------------- #


class OnlyAReachedCeilingBindsTests(unittest.TestCase):
    """Being the lower ceiling is not the same as being the binding one.

    Once the floor could bind, every row whose DSCR ceiling sat under the LTV
    one was labelled "DSCR floor" -- including rate & term, which sits below
    both and is held back by nothing.
    """

    def _scenarios(self):
        return TheFloorCanBeWhatBindsTests()._scenarios()

    def _row(self, s, label_start):
        return next(r for r in s["rows"] if r["label"].startswith(label_start))

    def test_a_row_below_both_ceilings_says_nothing_binds(self):
        _, _, s = self._scenarios()
        row = next(
            r
            for r in s["rows"]
            if not r["label"].startswith("Cash-out")
            and r.get("constraint")
            and r["label"] != "Today"
        )
        self.assertIsNone(row["constraint"]["binds"])
        self.assertIn("Nothing binds", row["constraint"]["detail"])

    def test_the_row_that_does_reach_the_floor_still_names_it(self):
        """The guard: this must not have been fixed by never saying it."""
        _, _, s = self._scenarios()
        self.assertEqual(self._row(s, "Cash-out")["constraint"]["binds"], "DSCR floor")


class SubFloorFiguresAreNotRenderedAsHealthyTests(unittest.TestCase):
    """A 0.80x file showed a green 0.80x beside "below the line"."""

    def _short(self):
        """Two doors whose rent does not cover their PITIA: 0.71x."""
        return _context(
            [
                _row(monthly_rent=Decimal("1000")),
                _row(id=2, monthly_rent=Decimal("1000")),
            ]
        )

    def test_a_door_under_the_floor_is_flagged(self):
        c = self._short()
        self.assertTrue(all(r["below_floor"] for r in c["rows"]))

    def test_the_total_row_is_flagged(self):
        c = self._short()
        self.assertLess(c["eligible_total"]["dscr"], dscr.MIN_COVERAGE)
        self.assertTrue(c["eligible_total"]["below_floor"])

    def test_a_healthy_file_is_not_flagged(self):
        """The guard: the flag must mean something."""
        c = _context([_row(), _row(id=2)])
        self.assertFalse(c["eligible_total"]["below_floor"])
        self.assertFalse(any(r["below_floor"] for r in c["rows"]))


class TheTotalRowCountsWhatItSumsTests(unittest.TestCase):
    """It read "1 door" over value, lien and equity covering two.

    The ratio covers only the doors it can rate; value, lien and equity cover
    every door. The label counts the doors the row sums, and says separately
    how many the ratio beside it describes.
    """

    def _mixed(self):
        """Two doors, one with no rent on file."""
        return _context([_row(), _row(id=2, monthly_rent=None)])

    def test_the_label_counts_the_doors_the_row_sums(self):
        c = self._mixed()
        self.assertEqual(c["eligible_total"]["doors"], 2)

    def test_it_still_says_how_many_the_ratio_covers(self):
        c = self._mixed()
        self.assertEqual(c["eligible_total"]["doors_rated"], 1)

    def test_the_value_really_does_cover_both_doors(self):
        """Pins the reason the count was wrong, not just the count."""
        c = self._mixed()
        self.assertEqual(c["eligible_total"]["value"], Decimal("600000"))

    def test_a_fully_rated_file_reports_one_count(self):
        c = _context([_row(), _row(id=2)])
        self.assertEqual(
            c["eligible_total"]["doors"], c["eligible_total"]["doors_rated"]
        )


class UnknownSaysWhichFigureIsMissingTests(unittest.TestCase):
    """ "Unknown" has two causes and they send a rep to different places.

    Partial coverage now lands here, and those files DO have a leverage
    figure -- telling that rep "leverage cannot be computed" points them at
    a field that is already filled in.
    """

    def test_missing_rent_is_reported_as_missing_rent(self):
        e = dscr.eligibility_context(
            _verdict(
                status="unknown",
                max_ltv=None,
                ratio=Decimal("1.43"),
                unknown_reason="coverage",
                doors_unrated=1,
                doors_missing_rent=1,
                doors_missing_payment=0,
                door_count=2,
            )
        )
        self.assertEqual(e["route_title"], "Unknown")
        self.assertIn("Rent is missing on 1 of 2 doors", e["route_detail"])
        self.assertNotIn("Leverage cannot be computed", e["route_detail"])

    def test_the_count_is_doors_missing_rent_not_doors_excluded(self):
        """Third round. doors_excluded also counts doors with no PAYMENT.

        A door with rent but no payment is excluded from the ratio and is
        not a door missing rent, so counting it here overstates the gap and
        sends a rep looking for rent that is already on file.

        Fourth round: such a door is now named in its own right rather than
        simply left out of the count -- see the payment case below.
        """
        e = dscr.eligibility_context(
            _verdict(
                status="unknown",
                max_ltv=None,
                ratio=Decimal("1.43"),
                unknown_reason="coverage",
                doors_unrated=2,
                doors_missing_rent=1,
                doors_missing_payment=1,
                door_count=3,
            )
        )
        # The third round's point, which still holds: the rent count is not
        # inflated to the 2 doors that are merely EXCLUDED.
        self.assertIn("Rent is missing on 1", e["route_detail"])
        self.assertNotIn("Rent is missing on 2", e["route_detail"])
        # The fourth round's addition: the other excluded door is named for
        # what it actually lacks, rather than dropped from the sentence.
        self.assertIn("a payment on 1 of 3 doors", e["route_detail"])

    def test_a_partial_ratio_is_not_shown_as_a_pass(self):
        """1.43x over one of two doors rendered green beside "cannot be
        measured". It is not a pass, and the card says what it covers."""
        e = dscr.eligibility_context(
            _verdict(
                status="unknown",
                max_ltv=None,
                ratio=Decimal("1.43"),
                unknown_reason="coverage",
                doors_unrated=1,
                doors_missing_rent=1,
                doors_missing_payment=0,
                door_count=2,
            )
        )
        self.assertTrue(e["ratio_is_partial"])
        self.assertEqual(e["doors_rated"], 1)

    def test_a_complete_ratio_is_not_flagged_partial(self):
        e = dscr.eligibility_context(_verdict(doors_unrated=0, door_count=2))
        self.assertFalse(e["ratio_is_partial"])
        self.assertEqual(e["doors_rated"], 2)

    def test_missing_leverage_still_reads_as_before(self):
        e = dscr.eligibility_context(
            _verdict(
                status="unknown",
                max_ltv=None,
                ltv=None,
                ratio=None,
                unknown_reason="leverage",
            )
        )
        self.assertIn("Leverage cannot be computed", e["route_detail"])

    def test_no_reason_falls_back_rather_than_crashing(self):
        """Old verdict dicts, and any status this table does not know."""
        e = dscr.eligibility_context(_verdict(status="unknown", max_ltv=None))
        self.assertEqual(e["route_title"], "Unknown")
        self.assertTrue(e["route_detail"])


class ThePaymentGapIsNamedToo(unittest.TestCase):
    """Fourth round of the review.

    A door with rent but no payment is excluded from the ratio just as
    surely as one with no rent, and the copy counted only rent -- so it read
    "Rent is missing on 0 of 2 doors".
    """

    def test_a_missing_payment_is_named_as_a_payment(self):
        note = dscr.gaps_note(0, 1, 2)
        self.assertEqual(note, "A payment is missing on 1 of 2 doors")
        self.assertNotIn("0 of", note)

    def test_a_missing_rent_still_reads_as_rent(self):
        self.assertEqual(dscr.gaps_note(1, 0, 2), "Rent is missing on 1 of 2 doors")

    def test_both_gaps_are_counted_separately(self):
        self.assertEqual(
            dscr.gaps_note(1, 1, 3),
            "Rent is missing on 1 and a payment on 1 of 3 doors",
        )

    def test_it_never_prints_a_zero_count(self):
        for rent, payment in ((0, 1), (1, 0), (1, 1), (0, 0)):
            with self.subTest(rent=rent, payment=payment):
                self.assertNotIn("0 of", dscr.gaps_note(rent, payment, 2))
                self.assertNotIn("on 0", dscr.gaps_note(rent, payment, 2))
