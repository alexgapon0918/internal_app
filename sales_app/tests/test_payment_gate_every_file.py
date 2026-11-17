"""The impossible-payment gate applies to every file, not only soft-pull saves.

update_financial_status_from_soft_pull gates what it writes
(test_impossible_payment_gate), but a bureau-loaded row or an Edit Profile save
never passes through it. UserFinancialStatus gates again on the way into the
math, so a phantom payment -- a payment against a zero balance -- stays out of
the totals whichever way the file was loaded.

The gate is dormant on a sound file: a possible pair is never touched.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.tests.test_heloc_double_count import (
    NO_HELOC_IN_REVOLVING,
    _HelocClientCase,
)
from sales_app.utils.debt_sanity import (
    PAYMENT_EXCEEDS_BALANCE,
    PHANTOM_PAYMENT,
    gate_financial_data_payments,
)


def _sound():
    return {
        "monthlyPayment": Decimal("2700"),
        "revolvingDebt": Decimal("20000"),
        "revolvingDebtMonthlyPayment": Decimal("600"),
        "installmentDebt": Decimal("10000"),
        "installmentTotalMonthlyPayment": None,
        "installmentEstimatedMonthlyPayment": Decimal("300"),
        "autoLoanTotalBalance": Decimal("0"),
        "autoLoanMaxPayment": Decimal("0"),
        "autoLoanMaxPayment2": None,
    }


class GateFinancialDataTests(SimpleTestCase):
    def test_a_sound_file_is_untouched(self):
        fd = _sound()
        self.assertEqual(gate_financial_data_payments(fd), {})
        self.assertEqual(fd, _sound())

    def test_a_phantom_payment_is_zeroed_and_leaves_monthly_payment(self):
        fd = _sound()
        fd["autoLoanMaxPayment"] = Decimal("250")
        fd["monthlyPayment"] = Decimal("2950")
        self.assertEqual(
            gate_financial_data_payments(fd), {"autoLoanMaxPayment": PHANTOM_PAYMENT}
        )
        self.assertEqual(fd["autoLoanMaxPayment"], 0)
        self.assertAlmostEqual(fd["monthlyPayment"], 2700.0, places=2)

    def test_a_payment_above_its_balance_is_reported_not_changed(self):
        fd = _sound()
        fd["revolvingDebt"] = Decimal("400")
        self.assertEqual(
            gate_financial_data_payments(fd),
            {"revolvingDebtMonthlyPayment": PAYMENT_EXCEEDS_BALANCE},
        )
        self.assertEqual(fd["revolvingDebtMonthlyPayment"], Decimal("600"))
        self.assertEqual(fd["monthlyPayment"], Decimal("2700"))

    def test_an_unmeasured_balance_is_not_the_gates_business(self):
        fd = _sound()
        fd["revolvingDebt"] = None
        self.assertEqual(gate_financial_data_payments(fd), {})
        self.assertEqual(fd["revolvingDebtMonthlyPayment"], Decimal("600"))

    def test_monthly_payment_drops_only_by_the_installment_figure_it_held(self):
        # A reported installment payment is what monthly_payment carries; the
        # estimate beside it never was, so zeroing both drops only the 300.
        fd = _sound()
        fd["installmentDebt"] = Decimal("0")
        fd["installmentTotalMonthlyPayment"] = Decimal("300")
        fd["installmentEstimatedMonthlyPayment"] = Decimal("280")
        reasons = gate_financial_data_payments(fd)
        self.assertEqual(set(reasons), {
            "installmentTotalMonthlyPayment", "installmentEstimatedMonthlyPayment",
        })
        self.assertAlmostEqual(fd["monthlyPayment"], 2400.0, places=2)


class TestSoundBureauFileIsUnchanged(_HelocClientCase):
    """No soft-pull rows: the gate sees the bureau figures and lets them be."""

    USER_ID = 910101
    ROW = NO_HELOC_IN_REVOLVING

    def test_figures_match_main(self):
        cd = self._calc()["calculatedData"]
        self.assertAlmostEqual(cd["totalMonthlyPayment"], 2700.0, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], 280000.0, places=2)


class TestPhantomPaymentOnABureauFile(_HelocClientCase):
    """A $250 auto payment against no auto balance, never soft-pulled."""

    USER_ID = 910102
    ROW = dict(
        NO_HELOC_IN_REVOLVING,
        auto_loan_max_payment=Decimal("250.00"),
        monthly_payment=Decimal("2950.00"),
    )

    def test_the_phantom_stays_out_of_the_totals(self):
        calc = self._calc()
        fd, cd = calc["financialData"], calc["calculatedData"]
        self.assertEqual(float(fd["autoLoanMaxPayment"]), 0.0)
        self.assertAlmostEqual(cd["totalMonthlyPayment"], 2700.0, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], 280000.0, places=2)

    def test_monthly_payment_sheds_it_too(self):
        # Otherwise the HELOC residual (monthlyPayment less the known payments)
        # would read the dropped 250 as a HELOC payment.
        fd = self._calc()["financialData"]
        self.assertAlmostEqual(float(fd["monthlyPayment"]), 2700.0, places=2)
