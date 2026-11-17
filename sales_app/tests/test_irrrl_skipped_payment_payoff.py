"""ISA-07 -- the IRRRL payment reduction rests on paying debt off with the
payments skipped at closing, and counts a debt only if that cash clears it.

Salvador's ruling on the ticket: "THE IRRRL WAS ORIGINALLY CODED TO SHOW THE 2
SKIPPED MONTHS TO BE USED BY THE BORROWER TO PAY OFF REMAINING DEBT TO MAXIMIZE
THE BENEFIT. VALIDATE THE MATH IS CORRECT BASED ON THAT SCENARIO."

It was not. The "before" side carried every non-mortgage payment and the
"after" side none of them, whatever the cash: on the 722-person soft-pull test
set the skipped-payment cash (median about $5,900) covered the whole
non-mortgage book for 2.5% of people. The "before" side also left escrow off a
rebuilt P&I while the "after" side carried it.

The reference case from the audit (D2): old P&I $1,703.37, new P&I $1,493.08,
escrow $525 both sides, $1,200 a month of other debt. The sheet said $885.28.
Like for like the mortgage saves $210.29; the rest depends on what the
$6,819.24 of skipped payments and escrow refund (4.5 months of escrow since
Salvador's 2026-10-19 ruling; it was five) can pay off.
"""

from contextlib import contextmanager
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.figures import with_display
from sales_app.client_types import LEVEL_VA_CASHOUT
from sales_app.services import (
    IRRRL_ESCROW_REFUND_MONTHS,
    IRRRL_SKIPPED_PAYMENTS,
    UserFinancialStatus,
    calculate_payment_without_escrow,
    irrrl_payoff_accounts,
    irrrl_skipped_payment_payoff,
)
from sales_app.tests.test_services import _level2_combined_data_list

# The audit's reference case.
OLD_PI = 1703.37
NEW_PI = 1493.08
ESCROW = 525.00
CASH = IRRRL_SKIPPED_PAYMENTS * (OLD_PI + ESCROW) + IRRRL_ESCROW_REFUND_MONTHS * ESCROW
LIKE_FOR_LIKE = round((OLD_PI + ESCROW) - (NEW_PI + ESCROW), 2)


def acct(key, balance, payment, revolving=False):
    return {
        "key": key,
        "label": key.title(),
        "balance": balance,
        "payment": payment,
        "revolving": revolving,
    }


def reduction(payoff):
    return round(LIKE_FOR_LIKE + payoff["payment_eliminated"], 2)


class TheReferenceCaseTests(SimpleTestCase):
    def test_the_cash_is_two_whole_payments_and_four_and_a_half_escrows(self):
        self.assertEqual(IRRRL_ESCROW_REFUND_MONTHS, 4.5)
        self.assertAlmostEqual(CASH, 6819.24, places=2)
        self.assertEqual(LIKE_FOR_LIKE, 210.29)

    def test_cash_that_clears_every_debt_removes_every_payment(self):
        """$6,800 of balances against $6,819.24: all $1,200 goes, and the
        reduction is $1,410.29 -- the old $885.28 understated this client."""
        payoff = irrrl_skipped_payment_payoff(
            CASH,
            [
                acct("cards", 2400, 75, revolving=True),
                acct("installment", 1800, 125),
                acct("auto", 2600, 1000),
            ],
        )
        self.assertEqual(payoff["payment_eliminated"], 1200.00)
        self.assertEqual(payoff["payment_still_owed"], 0.00)
        self.assertEqual(payoff["balance_still_owed"], 0.00)
        self.assertEqual(payoff["cash_left"], round(CASH - 6800, 2))
        self.assertEqual(reduction(payoff), 1410.29)

    def test_cash_that_does_not_cover_the_debt(self):
        """The usual case. $38,000 of balances: the cash clears the cards and
        nothing else, so $180 of the $1,200 goes and $1,020 stays owed. The
        old sheet printed $885.28; the honest figure is $390.29."""
        payoff = irrrl_skipped_payment_payoff(
            CASH,
            [
                acct("cards", 6000, 180, revolving=True),
                acct("installment", 12000, 420),
                acct("auto", 20000, 600),
            ],
        )
        self.assertEqual(payoff["payment_eliminated"], 180.00)
        self.assertEqual(payoff["payment_still_owed"], 1020.00)
        self.assertEqual(payoff["balance_still_owed"], 32000.00)
        self.assertEqual([d["key"] for d in payoff["paid_off"]], ["cards"])
        self.assertTrue(payoff["paid_off"][0]["in_full"])
        self.assertEqual(reduction(payoff), 390.29)

    def test_nothing_paid_off_is_the_mortgage_alone(self):
        payoff = irrrl_skipped_payment_payoff(
            CASH, [acct("installment", 50000, 700), acct("auto", 30000, 500)]
        )
        self.assertEqual(payoff["payment_eliminated"], 0.0)
        self.assertEqual(payoff["payment_still_owed"], 1200.0)
        self.assertEqual(reduction(payoff), LIKE_FOR_LIKE)


class ThePayoffRulesTests(SimpleTestCase):
    def test_a_loan_counts_only_when_paid_in_full(self):
        """Paying part of a car loan shortens it; the payment stays."""
        payoff = irrrl_skipped_payment_payoff(1000, [acct("auto", 5000, 200)])
        self.assertEqual(payoff["payment_eliminated"], 0.0)
        self.assertEqual(payoff["cash_used"], 0.0)
        self.assertEqual(payoff["cash_left"], 1000.0)

    def test_cards_count_pro_rata(self):
        """A card minimum follows the balance."""
        payoff = irrrl_skipped_payment_payoff(
            1000, [acct("cards", 4000, 120, revolving=True)]
        )
        self.assertEqual(payoff["payment_eliminated"], 30.0)
        self.assertFalse(payoff["paid_off"][0]["in_full"])
        self.assertEqual(payoff["still_owed"][0]["balance"], 3000.0)
        self.assertEqual(payoff["still_owed"][0]["payment"], 90.0)

    def test_the_best_combination_not_the_first_by_ratio(self):
        """$10,000. Greedy by payment-to-balance takes the auto loan (4.8%)
        and leaves $5,000 for the cards: $340. The installment loan plus
        $3,000 of cards removes $360."""
        payoff = irrrl_skipped_payment_payoff(
            10000,
            [
                acct("cards", 20000, 400, revolving=True),
                acct("installment", 7000, 300),
                acct("auto", 5000, 240),
            ],
        )
        self.assertEqual(payoff["payment_eliminated"], 360.0)
        self.assertEqual(
            sorted(d["key"] for d in payoff["paid_off"]), ["cards", "installment"]
        )

    def test_a_payment_with_no_balance_on_file_stays_owed(self):
        """We cannot say what it would cost to clear, so it is not cleared."""
        payoff = irrrl_skipped_payment_payoff(5000, [acct("installment", 0, 300)])
        self.assertEqual(payoff["payment_eliminated"], 0.0)
        self.assertEqual(payoff["payment_still_owed"], 300.0)

    def test_no_cash_no_payoff(self):
        payoff = irrrl_skipped_payment_payoff(
            0, [acct("cards", 100, 25, revolving=True)]
        )
        self.assertEqual(payoff["payment_eliminated"], 0.0)
        self.assertEqual(payoff["paid_off"], [])

    def test_accounts_follow_the_before_side_payment_rule(self):
        """Installment payment on file, else the estimate -- as
        total_non_mortgage_payment() -- and student loans only if opted in."""
        fd = {
            "revolvingDebt": 1000,
            "revolvingDebtMonthlyPayment": 30,
            "installmentTotalMonthlyPayment": 0,
            "installmentEstimatedMonthlyPayment": 210,
            "autoLoanTotalBalance": 9000,
            "autoLoanMaxPayment": 300,
            "autoLoanMaxPayment2": 150,
            "studentLoanBalance": 20000,
            "studentLoanPayment": 200,
        }
        rows = irrrl_payoff_accounts(fd, installment_balance=4000)
        self.assertEqual([r["key"] for r in rows], ["revolving", "installment", "auto"])
        self.assertEqual(rows[1]["payment"], 210)
        self.assertEqual(rows[2]["payment"], 450)
        with_students = irrrl_payoff_accounts(
            fd, installment_balance=4000, student_loans_included=True
        )
        self.assertEqual(with_students[-1]["key"], "student")


@contextmanager
def _no_db(base_rate=0.0575):
    with patch("sales_app.services.FinancialMetrics") as fm, patch(
        "sales_app.services.FhaCalculation"
    ) as fha, patch(
        "sales_app.services.soft_pull_heloc_totals_from_entries", return_value=None
    ), patch(
        "sales_app.services.property_estimated_value", return_value=None
    ), patch(
        "sales_app.services.get_base_rate", return_value=base_rate
    ), patch(
        "sales_app.services.get_cpi_data_for_year", return_value={}
    ):
        fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
            []
        )
        fha.objects.filter.return_value.first.return_value = None
        yield


def _irrrl(base_rate=0.0575, **overrides):
    """_level2_combined_data_list(): $300,000 at 2.80% over 360, taxes
    $4,800 and insurance $1,500 a year ($525 escrow), cards $18,000/$541,
    installment $10,000/$250, auto $15,000/$400."""
    data = _level2_combined_data_list()
    for index, value in overrides.items():
        data[int(index.lstrip("i"))] = value
    with _no_db(base_rate):
        return UserFinancialStatus(data)


class TheEngineTests(SimpleTestCase):
    def setUp(self):
        self.ufs = _irrrl()
        self.cd = self.ufs.to_dict()["calculatedData"]

    def test_before_carries_escrow_on_a_rebuilt_pi(self):
        pi = calculate_payment_without_escrow(0.028, 300000, 360)
        self.assertAlmostEqual(self.ufs.current_mortgage_payment, pi, places=6)
        self.assertAlmostEqual(self.ufs.monthly_escrow, 525.0, places=2)
        self.assertAlmostEqual(self.cd["currentHousingPayment"], pi + 525.0, places=2)
        self.assertAlmostEqual(
            self.cd["totalMonthlyPayment"], pi + 525.0 + 541 + 250 + 400, places=2
        )

    def test_the_cash_is_two_payments_and_four_and_a_half_escrows(self):
        housing = self.cd["currentHousingPayment"]
        self.assertAlmostEqual(self.cd["twoDeferredPayments"], 2 * housing, places=2)
        self.assertAlmostEqual(
            self.cd["cashBenefitDeferredPayment5Escrows"],
            2 * housing + 4.5 * 525.0,
            places=2,
        )
        # The sheet's escrow refund line prints this, not escrow x 5.
        self.assertAlmostEqual(self.cd["escrowRefundCheck"], 4.5 * 525.0, places=2)
        self.assertAlmostEqual(
            self.cd["irrrlPayoffCash"],
            self.cd["cashBenefitDeferredPayment5Escrows"],
            places=2,
        )

    def test_the_reduction_is_the_mortgage_plus_what_the_cash_clears(self):
        """About $6,100 of cash against $43,000 of debt: it clears part of the
        cards and nothing else."""
        cd = self.cd
        self.assertEqual([d["key"] for d in cd["irrrlPaidOff"]], ["revolving"])
        self.assertFalse(cd["irrrlPaidOff"][0]["in_full"])
        expected_elim = 541 * cd["irrrlPayoffCash"] / 18000
        self.assertAlmostEqual(cd["irrrlPaymentEliminated"], expected_elim, places=2)
        self.assertAlmostEqual(
            cd["paymentReduction"],
            cd["irrrlMortgagePaymentChange"] + cd["irrrlPaymentEliminated"],
            places=2,
        )
        self.assertAlmostEqual(
            cd["paymentReduction"],
            cd["totalMonthlyPayment"] - cd["totalLiabilityPayment"],
            places=2,
        )
        # The old figure counted all $1,191 as gone and left escrow off
        # "before"; the difference is exactly those two corrections.
        old = (
            self.ufs.current_mortgage_payment + 1191 - cd["newMortgagePaymentGoodLoan"]
        )
        self.assertAlmostEqual(
            old - cd["paymentReduction"],
            1191 - cd["irrrlPaymentEliminated"] - 525.0,
            places=2,
        )

    def test_the_rest_is_still_owed_and_in_the_new_total(self):
        cd = self.cd
        self.assertAlmostEqual(
            cd["irrrlPaymentStillOwed"], 1191 - cd["irrrlPaymentEliminated"], places=2
        )
        self.assertAlmostEqual(
            cd["leftoverPayment"], cd["irrrlPaymentStillOwed"], places=2
        )
        self.assertAlmostEqual(
            cd["newTotalPaymentGoodLoan"],
            cd["newMortgagePaymentGoodLoan"] + cd["irrrlPaymentStillOwed"],
            places=2,
        )

    def test_a_higher_payment_is_an_increase(self):
        """2.80% today against 7.50%, and only $6,100 of cash for $43,000 of
        debt: the client pays more, and the figure is negative."""
        cd = _irrrl(base_rate=0.075).to_dict()["calculatedData"]
        self.assertLess(cd["irrrlMortgagePaymentChange"], 0)
        self.assertLess(cd["paymentReduction"], 0)

    def test_payment_on_file_is_not_given_escrow_twice(self):
        """No original loan amount: the payment on file already holds escrow,
        and the skipped payments are two of it, not two of it plus escrow."""
        ufs = _irrrl(i24=0, i27=2100)
        cd = ufs.to_dict()["calculatedData"]
        self.assertAlmostEqual(cd["currentHousingPayment"], 2100.0, places=2)
        self.assertAlmostEqual(cd["twoDeferredPayments"], 4200.0, places=2)

    def test_other_levels_are_untouched(self):
        ufs = _irrrl(i50=LEVEL_VA_CASHOUT)
        cd = ufs.to_dict()["calculatedData"]
        self.assertIsNone(cd["currentHousingPayment"])
        self.assertIsNone(cd["irrrlPaymentEliminated"])
        self.assertAlmostEqual(
            cd["twoDeferredPayments"], float(ufs._mortgage_payment or 0) * 2, places=2
        )


class TheVaFeeCapDoesNotApplyToAnIrrrlTests(SimpleTestCase):
    """Audit D10. VA IRRRL has no LTV limit. Balance $300,000, home $290,000:
    the base was shrunk to $298,507.46 -- below the lien it pays off -- and
    $8,992.54 filed as debt. It is $307,500 plus a $1,537.50 fee."""

    def test_an_underwater_veteran_keeps_the_whole_loan(self):
        ufs = _irrrl(i15=290000, i26=300000, i23=300000)
        self.assertAlmostEqual(ufs.va_funding_fee, 1537.50, places=2)
        self.assertAlmostEqual(float(ufs.new_loan_amount), 307500 + 1537.50, places=2)


def _sheet(**calculated):
    class Blank(dict):
        def __missing__(self, key):
            if hasattr(dict, key):
                raise KeyError(key)
            return 0

    cd = Blank(
        paymentReduction=390.29,
        currentHousingPayment=2228.37,
        newMortgagePaymentGoodLoan=2018.08,
        irrrlMortgagePaymentChange=210.29,
        irrrlPaymentEliminated=180.0,
        irrrlPaymentStillOwed=1020.0,
        irrrlBalanceStillOwed=32000.0,
        irrrlPayoffCash=6819.24,
        irrrlPayoffCashLeft=819.24,
        irrrlPaidOff=[
            {"label": "Credit cards", "in_full": True, "amount_applied": 6000.0}
        ],
        irrrlStillOwed=[
            {"label": "Installment loans", "payment": 420.0, "balance": 12000.0},
            {"label": "Auto loans", "payment": 600.0, "balance": 20000.0},
        ],
        totalMonthlyPayment=3428.37,
        totalLiabilityPayment=3038.08,
        # totalLiabilityPayment plus the unticked accounts (none here); the
        # Total row's new side (views.get_user_financial_data).
        newTotalMonthlyPayment=3038.08,
        totalNonMortgagePayment=1200.0,
        # The ticked part, which the other-debts row prints (nothing unticked).
        planNonMortgagePayment=1200.0,
        cashBenefitDeferredPayment5Escrows=6819.24,
        twoDeferredPayments=4456.74,
    )
    cd.update(calculated)
    html = render_to_string(
        "pdf_irrrl.html",
        {
            "user": Blank(first_name="SAMPLE", last_name="CLIENT", user_id=1),
            "calculated_data": with_display(
                {"calculatedData": cd, "financialData": Blank()}
            ),
            "valid_through_date": "",
            "pdf_download_filename": "x",
        },
    )
    import re

    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class TwoReductionsTwoLabelsTests(SimpleTestCase):
    """2026-10-22 ruling: one label, one number. The mortgage-only change and
    the total with the paid-off debts each print under their own label, both
    on the top tile and on the laurels."""

    def test_each_label_carries_its_own_number(self):
        text = _sheet()
        self.assertIn("Estimated $210 Mortgage payment reduction", text)
        self.assertIn(
            "$390 Total monthly reduction* (includes debts paid with your "
            "skipped payments)",
            text,
        )
        # The top tile and the laurel.
        self.assertEqual(text.count("$210 Mortgage payment reduction"), 2)
        self.assertNotIn("Monthly Payment Reduction", text)

    def test_each_hides_on_its_own_check(self):
        """A rising house payment hides its row; the positive total stays."""
        text = _sheet(irrrlMortgagePaymentChange=-30.0)
        self.assertNotIn("Mortgage payment reduction", text)
        self.assertIn("$390 Total monthly reduction*", text)


class TheSheetSaysWhatItAssumesTests(SimpleTestCase):
    def test_the_assumption_names_the_debts_and_the_cash(self):
        text = _sheet()
        self.assertIn("Total monthly reduction*", text)
        self.assertIn(
            "* Assumes you use the two mortgage payments you skip and your "
            "escrow refund, $6,819 in all, to pay off your credit cards.",
            text,
        )
        self.assertIn("installment loans ($420/mo) and auto loans ($600/mo)", text)
        self.assertIn(
            "Without the payoff, your mortgage payment reduction is $210.", text
        )

    def test_the_breakdown_adds_up_to_the_headline(self):
        text = _sheet()
        self.assertIn("Mortgage payment today $2,228", text)
        self.assertIn("New mortgage payment - $2,018", text)
        self.assertIn("Debt payments you no longer make* + $180", text)
        self.assertIn("Total monthly reduction = $390", text)

    def test_an_increase_is_never_printed(self):
        """2026-10-22: a client-facing sheet never shows an increase line. The
        reduction tiles, the payment breakdown and the "go up by" clause all
        go; nothing prints a negative or an up-arrow change."""
        text = _sheet(
            paymentReduction=-268.5,
            irrrlMortgagePaymentChange=-300.0,
            newTotalMonthlyPayment=3696.87,
        )
        for gone in (
            "Monthly Payment Increase",
            "Monthly Savings*",
            "Mortgage payment reduction",
            "Total monthly reduction",
            "How Your Payment Changes",
            "Monthly payment increase",
            "go up by",
            "↑",
        ):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, text)
        self.assertNotIn("$-268", text)
        self.assertIn("Total Monthly Payments $3,428 $3,697", text)

    def test_the_old_mislabelled_row_is_gone(self):
        """It set the whole outlay against the new P&I under a P&I label."""
        text = _sheet()
        self.assertNotIn("Monthly Principal & Interest Payment", text)
        self.assertNotIn("Up to $", text)
        self.assertIn("Total Monthly Payments $3,428 $3,038 $390 ↓", text)
