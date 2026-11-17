"""New rate = movable base rate + the average rate-sheet LLPA (VA / FHA); no hardcoded LLPAs.

Salvador, 2026-10-14: "No more hardcoded LLPAS, now we use a movable base rate, that is
currently at 7.25% and add the average from the LLPAS on the Rate Sheets." The VA cap
(+1.00%) is his earlier instruction. Supersedes George's "bump half a point on the rate
if the LTV is above 90%" (TheRateBumpAboveNinetyLtvTests): high-LTV cash-out is now
priced by each lender's own adjustment.
"""

from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase

from sales_app import rate_sheets as rs
from sales_app.rate_sheets import pricer
from sales_app.services import calculate_new_rate

BASE = 0.0725


def ladder(*pairs):
    return [[f"{r:.3f}", f"{p:.3f}"] for r, p in pairs]


def sheet(
    lender,
    family="va",
    products=None,
    adjustments=(),
    effective="2026-10-14T08:00:00-04:00",
):
    return {
        "lender": lender,
        "channel": "wholesale",
        "effective": effective,
        "lock_days": 30,
        "products": products
        or {
            f"{family}_30": ladder(
                (6.75, 100.0),
                (6.875, 100.5),
                (7.0, 101.0),
                (7.25, 102.0),
                (7.5, 103.0),
                (7.75, 104.0),
                (8.0, 105.0),
                (8.5, 107.0),
            )
        },
        "adjustments": list(adjustments),
    }


def hit(value, **when):
    return {"name": f"hit {value}", "value": str(value), "when": when}


class NoHardcodedLlpasTests(SimpleTestCase):
    def test_products_without_a_rate_sheet_quote_the_base_rate(self):
        for ltv, amount, fico in ((0.95, 900_000, 560), (0.80, 400_000, 760)):
            self.assertEqual(calculate_new_rate(ltv, amount, fico, BASE), BASE)

    def test_the_base_rate_moves_the_quote_one_for_one(self):
        a = calculate_new_rate(0.80, 300_000, 740, 0.0725, family="va", state="TX")
        b = calculate_new_rate(0.80, 300_000, 740, 0.0700, family="va", state="TX")
        self.assertAlmostEqual(a - b, 0.0025, places=9)

    def test_no_sheet_for_the_family_falls_back_to_the_base(self):
        self.assertIsNone(
            rs.llpa("va", ltv=0.8, loan_amount=300_000, fico=740, state="TX", sheets=[])
        )


class AverageOfLendersTests(SimpleTestCase):
    def test_average_of_the_lenders_rate_adjustments(self):
        # A: -1.0 pt -> needs 7.000 (101.0 - 1.0) vs par 6.750 -> +0.250
        # B: -2.0 pt -> needs 7.250 (102.0 - 2.0) vs par 6.750 -> +0.500
        # C:  0      -> 6.750 -> 0.000.  Average 0.250
        sheets = [
            sheet("A", adjustments=[hit(-1)]),
            sheet("B", adjustments=[hit(-2)]),
            sheet("C"),
        ]
        p = rs.llpa(
            "va", ltv=0.8, loan_amount=300_000, fico=740, state="TX", sheets=sheets
        )
        self.assertEqual((p.average_pct, p.adjustment_pct), (D("0.250"), D("0.250")))
        self.assertEqual(len(p.lenders), 3)

    def test_the_average_is_rounded_to_an_eighth(self):
        # +0.250 and 0 -> 0.125 exactly; +0.250, 0, 0 -> 0.0833 -> 0.125 (nearest eighth)
        sheets = [sheet("A", adjustments=[hit(-1)]), sheet("B"), sheet("C")]
        p = rs.llpa(
            "va", ltv=0.8, loan_amount=300_000, fico=740, state="TX", sheets=sheets
        )
        self.assertEqual((p.average_pct, p.adjustment_pct), (D("0.083"), D("0.125")))

    def test_lenders_that_cannot_reach_par_are_left_out(self):
        no_par = sheet(
            "NoPar",
            products={"va_30": ladder((6.75, 100.0), (7.0, 97.0))},
            adjustments=[hit(-5)],
        )
        p = rs.llpa(
            "va",
            ltv=0.8,
            loan_amount=300_000,
            fico=740,
            state="TX",
            sheets=[sheet("A"), no_par],
        )
        self.assertEqual(p.adjustment_pct, D("0.000"))
        self.assertIn(("NoPar", D("0.000"), False), p.lenders)


class VaCapTests(SimpleTestCase):
    def test_va_is_capped_at_one_point_over_the_base(self):
        p = rs.llpa(
            "va",
            ltv=0.95,
            loan_amount=300_000,
            fico=560,
            state="CA",
            sheets=[sheet("A", adjustments=[hit(-6)])],
        )  # needs 8.500 -> +1.750
        self.assertTrue(p.capped)
        self.assertEqual(p.adjustment_pct, D("1.000"))

    def test_the_weakest_va_file_on_the_shipped_sheets_stays_within_the_cap(self):
        rate = calculate_new_rate(1.00, 60_000, 500, BASE, family="va", state="NY")
        self.assertLessEqual(rate, BASE + 0.01 + 1e-12)

    def test_fha_has_no_cap(self):
        p = rs.llpa(
            "fha",
            ltv=0.95,
            loan_amount=300_000,
            fico=560,
            state="CA",
            sheets=[sheet("A", family="fha", adjustments=[hit(-6)])],
        )
        self.assertEqual((p.capped, p.adjustment_pct), (False, D("1.750")))


class LoanConditionsTests(SimpleTestCase):
    def test_conditions_select_the_adjustments(self):
        s = sheet(
            "A",
            adjustments=[
                hit(-2, ltv=[90.01, None], purpose=["cash_out"]),
                hit(-1, fico=[None, 619]),
                hit(-1, states=["NY"]),
            ],
        )
        low = rs.llpa(
            "va", ltv=0.85, loan_amount=300_000, fico=700, state="TX", sheets=[s]
        )
        high = rs.llpa(
            "va", ltv=0.95, loan_amount=300_000, fico=700, state="TX", sheets=[s]
        )
        irrrl = rs.llpa(
            "va",
            ltv=0.95,
            loan_amount=300_000,
            fico=700,
            state="TX",
            purpose="irrrl",
            sheets=[s],
        )
        weak_ny = rs.llpa(
            "va", ltv=0.85, loan_amount=300_000, fico=600, state="ny", sheets=[s]
        )
        self.assertEqual(low.adjustment_pct, D("0.000"))
        self.assertEqual(high.adjustment_pct, D("0.500"))  # the >90% cash-out hit
        self.assertEqual(irrrl.adjustment_pct, D("0.000"))  # not on an IRRRL
        self.assertEqual(weak_ny.adjustment_pct, D("0.500"))  # FICO + state

    def test_high_balance_uses_the_limit_in_force_on_the_pricing_date(self):
        s = sheet("A", adjustments=[hit(-1, high_balance=True)])
        on = date(2026, 10, 21)

        def adj(amount, state="TX", as_of=on):
            return rs.llpa(
                "va",
                ltv=0.8,
                loan_amount=amount,
                fico=740,
                state=state,
                as_of=as_of,
                sheets=[s],
            ).adjustment_pct

        self.assertEqual(adj(832_750), D("0.000"))
        self.assertEqual(adj(832_751), D("0.250"))
        self.assertEqual(adj(1_000_000, state="HI"), D("0.000"))
        # Before 2025-10-01 the 2025 limit ($806,500) was in force.
        self.assertEqual(adj(820_000, as_of=date(2025, 9, 30)), D("0.250"))
        self.assertEqual(adj(820_000, as_of=date(2025, 10, 1)), D("0.000"))

    def test_missing_fico_prices_at_the_lowest_tier(self):
        s = sheet("A", adjustments=[hit(-2, fico=[580, 619]), hit(0, fico=[620, None])])
        p = rs.llpa(
            "va", ltv=0.8, loan_amount=300_000, fico=None, state="TX", sheets=[s]
        )
        self.assertEqual(p.adjustment_pct, D("0.500"))

    def test_lowest_rate_at_par_not_nearest_par(self):
        s = sheet(
            "A", products={"va_30": ladder((6.75, 99.5), (6.875, 100.4), (7.75, 99.9))}
        )
        loan = pricer.Loan(
            amount=D(300000),
            ltv=D(80),
            fico=D(740),
            state="TX",
            purpose="cash_out",
            high_balance=False,
        )
        self.assertEqual(pricer.price_on_sheet(s, loan, "va").rate, D("6.875"))


class TheShippedSheetsTests(SimpleTestCase):
    """The 10/14/2026 sheets: five lenders, VA and FHA, each checked against its source."""

    def test_five_lenders_for_va_and_fha(self):
        for family in ("va", "fha"):
            lenders = {s["lender"].split()[0] for s in pricer.load_sheets(family)}
            self.assertEqual(
                lenders, {"HomeXpress", "MLB", "Newrez", "Paramount", "Rocket"}, family
            )

    def test_every_file_follows_the_format(self):
        known = {
            "products",
            "fico",
            "ltv",
            "loan_amount",
            "states",
            "purpose",
            "high_balance",
            "occupancy",
            "units",
            "property_type",
            "note_rate",
        }
        for family in ("va", "fha"):
            for s in pricer.load_sheets(family):
                self.assertIn(f"{family}_30", s["products"], s["_file"])
                for a in s["adjustments"]:
                    D(a["value"])
                    self.assertLessEqual(
                        set(a.get("when", {})), known, (s["_file"], a["name"])
                    )

    def test_worse_files_never_price_better(self):
        def adj(**kw):
            base = dict(ltv=0.80, loan_amount=300_000, fico=760, state="TX")
            return rs.llpa("va", **{**base, **kw}).adjustment_pct

        self.assertLessEqual(adj(), adj(fico=600))
        self.assertLessEqual(adj(), adj(ltv=0.98))
        self.assertLessEqual(adj(fico=600), D("1.000"))

    def test_strong_va_file_quotes_at_or_below_the_base(self):
        rate = calculate_new_rate(0.80, 300_000, 760, BASE, family="va", state="TX")
        self.assertLessEqual(rate, BASE)
