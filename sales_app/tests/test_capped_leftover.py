"""A capped loan's leftover is debt, not debt grossed up by closing costs.

Salvador, 2026-10-26: debt the loan does not pay off carries no closing-cost
uplift. When the loan hits the LTV cap it pays its own closing costs and puts
the rest toward debt, so

    leftover = debt - capped loan / uplift      (uplift 1.04 cash-out)
    closing  = capped loan - capped loan / uplift

The old rule, (debt x 1.04) - cap, charged 4% on debt that was never lent.
Surface-parity "ticked_unticked" FHA fixture: $375,000 of debt, $340,000 cap.
Leftover was $50,000; it is 375,000 - 340,000 / 1.04 = $48,076.92.

home_equity_loan_amount() already worked this way at 6%; these tests hold the
other capped branches to it.
"""

from django.test import SimpleTestCase

from sales_app.client_types import LEVEL_FHA, LEVEL_VA_CASHOUT
from sales_app.services import (
    CLOSING_COST_ADJUSTMENT_CASH_OUT as UPLIFT,
    FHA_UFMIP_RATE,
    UserFinancialStatus,
    new_loan_amount,
)
from sales_app.tests.test_fha_loan_amount import (
    CASHOUT_CEILING,
    _FakeFhaRow,
    _fha_380k_on_400k,
    _fha_data,
    _mocked_db as _fha_db,
)
from sales_app.tests.test_va_funding_fee import _mocked_db as _va_db


class SizingTests(SimpleTestCase):
    def test_the_ticked_unticked_fixture(self):
        loan, closing, leftover = new_loan_amount(375_000, 300_000, LEVEL_FHA, 425_000)
        self.assertAlmostEqual(loan, 340_000.0, places=2)
        self.assertAlmostEqual(leftover, 375_000 - 340_000 / UPLIFT, places=2)
        self.assertAlmostEqual(leftover, 48_076.92, places=2)
        self.assertAlmostEqual(closing, 340_000 - 340_000 / UPLIFT, places=2)

    def test_the_100_percent_ceiling_too(self):
        """VA cash-out caps at max(home, mortgage), not 80%; same rule."""
        loan, closing, leftover = new_loan_amount(
            200_000, 150_000, LEVEL_VA_CASHOUT, 180_000
        )
        self.assertAlmostEqual(loan, 180_000.0, places=2)
        self.assertAlmostEqual(leftover, 200_000 - 180_000 / UPLIFT, places=2)

    def test_loan_is_debt_paid_plus_closing(self):
        loan, closing, leftover = new_loan_amount(375_000, 300_000, LEVEL_FHA, 425_000)
        self.assertAlmostEqual(loan, (375_000 - leftover) + closing, places=6)

    def test_uncapped_is_unchanged(self):
        loan, closing, leftover = new_loan_amount(100_000, 80_000, LEVEL_FHA, 500_000)
        self.assertAlmostEqual(loan, 104_000.0, places=2)
        self.assertAlmostEqual(closing, 4_000.0, places=2)
        self.assertEqual(leftover, 0)


class FhaOverlayTests(SimpleTestCase):
    """$380,000 of debt on a $400,000 home; the 80% FHA ceiling is $320,000."""

    def _ufs(self, *, derive, fha_limit=1_029_250.0):
        row = _FakeFhaRow(
            new_offered_loan_amount=380_000 * UPLIFT * (1 + FHA_UFMIP_RATE),
            fha_limit=fha_limit,
        )
        row.base_loan_amount = 380_000 * UPLIFT  # the pipeline sizes at debt x 1.04
        with _fha_db(fha_row=row, derive=derive):
            return UserFinancialStatus(_fha_380k_on_400k())

    def test_rollout_cap(self):
        ufs = self._ufs(derive=True)
        self.assertAlmostEqual(
            ufs.leftover_debt, 380_000 - CASHOUT_CEILING / UPLIFT, places=2
        )
        self.assertAlmostEqual(
            ufs.estimated_closing_cost,
            CASHOUT_CEILING - CASHOUT_CEILING / UPLIFT,
            places=2,
        )

    def test_county_limit(self):
        ufs = self._ufs(derive=True, fha_limit=300_000.0)
        self.assertAlmostEqual(ufs.leftover_debt, 380_000 - 300_000 / UPLIFT, places=2)
        self.assertAlmostEqual(
            ufs.estimated_closing_cost, 300_000 - 300_000 / UPLIFT, places=2
        )

    def test_frozen_pipeline_base(self):
        ufs = self._ufs(derive=False)
        self.assertAlmostEqual(
            ufs.leftover_debt, 380_000 - CASHOUT_CEILING / UPLIFT, places=2
        )


class VaFeeFitTests(SimpleTestCase):
    """The base shrinks so base + fee fits the ceiling; what it stops funding
    is debt, without the uplift the shrunk loan no longer carries."""

    def test_fee_shortfall(self):
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        data[15] = 200_000
        with _va_db():
            ufs = UserFinancialStatus(data)
        self.assertGreater(ufs.va_funding_fee, 0, "fixture must charge a fee")
        base = float(ufs.new_loan_amount) - ufs.va_funding_fee
        debt = float(ufs.total_current_balance)
        self.assertAlmostEqual(ufs.leftover_debt, debt - base / UPLIFT, places=2)
        self.assertAlmostEqual(
            ufs.estimated_closing_cost, base - base / UPLIFT, places=2
        )
