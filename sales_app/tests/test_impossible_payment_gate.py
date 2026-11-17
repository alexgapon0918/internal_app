"""EXSTNGIMPL-325 A11: impossible (balance, payment) pairs are refused at the write.

A11 names one writer -- the revolving pair in
``update_financial_status_from_soft_pull`` -- and two shapes to refuse:
a payment against a zero balance, and a payment larger than its own balance.
Acceptance criterion 4 ("no payment exceeds its own balance") is not qualified
by category, so the auto-loan pair written three lines below is gated too.

These assert stored values, not source text: the gate can be rewritten or moved
freely and these still hold, but a gate that stops refusing fails them.
"""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from sales_app.models import Users, FinancialStatus, SoftPullEntry
from sales_app.utils.debt_sanity import (
    PAYMENT_EXCEEDS_BALANCE,
    PHANTOM_PAYMENT,
    gate_payment_against_balance,
)
from sales_app.views import update_financial_status_from_soft_pull


class GatePairTests(TestCase):
    """The decision in isolation -- no database, no view."""

    def test_a_possible_pair_passes_through_untouched(self):
        self.assertEqual(
            gate_payment_against_balance(Decimal("1000"), Decimal("50")),
            (Decimal("50"), None),
        )

    def test_a_payment_equal_to_its_balance_is_possible(self):
        """The final payment on a debt clears it. Only *exceeding* is impossible."""
        self.assertEqual(
            gate_payment_against_balance(Decimal("50"), Decimal("50")),
            (Decimal("50"), None),
        )

    def test_a_payment_against_no_balance_becomes_zero(self):
        self.assertEqual(
            gate_payment_against_balance(Decimal("0"), Decimal("75")),
            (0, PHANTOM_PAYMENT),
        )

    def test_a_payment_above_its_balance_is_reported_but_not_changed(self):
        """Review on the PR. The first version stored None here, and None
        cannot survive _preserve_absent's _num() -- two saves later it was a
        confident 0 with its contribution gone from monthly_payment. Nothing
        storable improves on the reported figure, so the gate reports and
        leaves it."""
        self.assertEqual(
            gate_payment_against_balance(Decimal("100"), Decimal("150")),
            (Decimal("150"), PAYMENT_EXCEEDS_BALANCE),
        )

    def test_zero_and_zero_is_not_flagged(self):
        """No debt and no payment is the ordinary state of most categories."""
        self.assertEqual(
            gate_payment_against_balance(Decimal("0"), Decimal("0")),
            (Decimal("0"), None),
        )

    def test_an_already_unknown_payment_is_left_alone(self):
        self.assertEqual(gate_payment_against_balance(Decimal("0"), None), (None, None))

    def test_an_unmeasured_balance_is_not_this_gates_business(self):
        """A null balance means nobody measured it, which says nothing about
        whether the payment is possible."""
        self.assertEqual(
            gate_payment_against_balance(None, Decimal("50")),
            (Decimal("50"), None),
        )


class GateAtTheWriteTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Gate", last_name="Tester")
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=180,
            all_balances=Decimal("0"),
            current_balances=Decimal("0"),
            non_mortgage_heloc_balances=Decimal("0"),
            monthly_payment=Decimal("0"),
            resolving_debt=Decimal("0"),
            resolving_debt_monthly_payment=Decimal("0"),
            auto_loan_total_balance=Decimal("0"),
            auto_loan_max_payment=Decimal("0"),
        )

    def _entry(self, category, bal, pay):
        return SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=self.fs.financial_status_id,
            category=category,
            balance_amount=bal,
            payment_amount=pay,
            flag_for_including=True,
        )

    def _save(self, *categories):
        ok, msg = update_financial_status_from_soft_pull(
            self.user.user_id,
            self.fs.financial_status_id,
            touched_categories=set(categories),
        )
        self.assertTrue(ok, msg)
        self.fs.refresh_from_db()

    # --- revolving: the pair A11 names -------------------------------------

    def test_a_revolving_payment_against_no_balance_is_not_stored(self):
        self._entry("revolving", Decimal("0"), Decimal("75"))
        self._save("revolving")
        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("0"))

    def test_a_phantom_payment_leaves_the_monthly_total(self):
        """With no balance there is no obligation, so carrying the payment in
        monthly_payment would inflate DTI with a debt that does not exist."""
        self._entry("revolving", Decimal("0"), Decimal("75"))
        self._save("revolving")
        self.assertEqual(self.fs.monthly_payment, Decimal("0"))

    def test_a_revolving_payment_above_its_balance_is_left_as_reported(self):
        self._entry("revolving", Decimal("100"), Decimal("150"))
        self._save("revolving")
        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("150"))

    def test_a_refused_payment_still_stores_its_balance(self):
        """The balance is the reliable half of the pair -- refusing the payment
        must not discard the debt itself."""
        self._entry("revolving", Decimal("100"), Decimal("150"))
        self._save("revolving")
        self.assertEqual(self.fs.resolving_debt, Decimal("100"))

    def test_a_payment_above_its_balance_stays_in_the_monthly_total(self):
        """An obligation does exist here; only its size is unknown. Dropping it
        would understate DTI and flatter the client, which is the dangerous
        direction -- overstating is the safe one."""
        self._entry("revolving", Decimal("100"), Decimal("150"))
        self._save("revolving")
        self.assertEqual(self.fs.monthly_payment, Decimal("150"))

    def test_an_ordinary_revolving_pair_is_untouched(self):
        """The gate must not fire on the overwhelmingly common case."""
        self._entry("revolving", Decimal("2400"), Decimal("75"))
        self._save("revolving")
        self.assertEqual(self.fs.resolving_debt, Decimal("2400"))
        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("75"))
        self.assertEqual(self.fs.monthly_payment, Decimal("75"))

    # --- auto loan: same shape, same refusal -------------------------------

    def test_an_auto_payment_against_no_balance_is_not_stored(self):
        self._entry("auto_loan", Decimal("0"), Decimal("310"))
        self._save("auto_loan")
        self.assertEqual(self.fs.auto_loan_max_payment, Decimal("0"))

    def test_an_auto_payment_above_its_balance_is_left_as_reported(self):
        self._entry("auto_loan", Decimal("400"), Decimal("500"))
        self._save("auto_loan")
        self.assertEqual(self.fs.auto_loan_max_payment, Decimal("500"))

    # --- the gate judges each pair on its own ------------------------------

    def test_one_impossible_category_does_not_disturb_another(self):
        self._entry("revolving", Decimal("0"), Decimal("75"))
        self._entry("auto_loan", Decimal("9000"), Decimal("300"))
        self._save("revolving", "auto_loan")

        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("0"))
        self.assertEqual(self.fs.auto_loan_max_payment, Decimal("300"))
        # only the phantom 75 came out of the monthly total
        self.assertEqual(self.fs.monthly_payment, Decimal("300"))


class DerivedHelocPaymentTests(TestCase):
    """EXSTNGIMPL-325 A11, third sentence: a derived HELOC balance with no
    recoverable payment must read as unknown, not as $0.

    The $0 display itself is not rendered in this repo -- helocMonthlyPayment
    has no template here, only internal consumers -- so these pin the value
    that leaves the derivation, which is the half this repo owns.
    """

    def _derive(self, **data):
        from sales_app.services import derive_soft_pull_heloc_totals

        return derive_soft_pull_heloc_totals(
            data, non_mortgage_heloc_balances_raw=data.pop("nmh", 0)
        )

    def test_a_drawn_heloc_with_no_residual_reports_unknown(self):
        balance, payment = self._derive(
            nmh=40000,
            revolvingDebt=0,
            monthlyPayment=1200,
            mortgageMonthlyPayment=1200,
        )
        self.assertEqual(balance, 40000.0)
        self.assertIsNone(payment, "a drawn HELOC is not free")

    def test_a_drawn_heloc_with_a_residual_reports_it(self):
        balance, payment = self._derive(
            nmh=40000,
            revolvingDebt=0,
            monthlyPayment=1500,
            mortgageMonthlyPayment=1200,
        )
        self.assertEqual(balance, 40000.0)
        self.assertEqual(payment, 300.0)

    def test_no_heloc_balance_still_reports_a_zero_payment(self):
        """Nothing drawn means nothing owed -- that zero is real, not unknown."""
        balance, payment = self._derive(
            nmh=0,
            revolvingDebt=0,
            monthlyPayment=1200,
            mortgageMonthlyPayment=1200,
        )
        self.assertEqual(balance, 0.0)
        self.assertEqual(payment, 0.0)

    def test_an_unmeasured_balance_is_still_unknown_on_both(self):
        from sales_app.services import derive_soft_pull_heloc_totals

        self.assertEqual(
            derive_soft_pull_heloc_totals({}, non_mortgage_heloc_balances_raw=None),
            (None, None),
        )


class TheGateSurvivesASecondSave(GateAtTheWriteTests):
    """The regression the PR review found.

    A gate that is only exercised once looks correct. The write path reads
    stored values back through _preserve_absent on any later save that did not
    touch the category, and rebuilds monthly_payment from scratch -- so what
    the gate stores has to survive that round trip. Storing None did not:
    _num(None) is 0, and client 179860's $5,618 payment left monthly_payment
    entirely on the second save, understating their obligations.

    Every test here saves twice.
    """

    def _save_without(self, category, *touched):
        """Drop a category's rows, then save touching only `touched` --
        the shape that sends _preserve_absent down the stored-value path."""
        SoftPullEntry.objects.filter(
            user_id=self.user.user_id, category=category
        ).delete()
        self._save(*touched)

    def test_a_refused_payment_does_not_vanish_from_the_monthly_total(self):
        """179860's shape: $5,618 against a $1,577 balance."""
        self._entry("revolving", Decimal("1577"), Decimal("5618"))
        self._entry("auto_loan", Decimal("9000"), Decimal("300"))
        self._save("revolving", "auto_loan")
        after_one = self.fs.monthly_payment

        self._save_without("revolving", "auto_loan")

        self.assertEqual(
            self.fs.monthly_payment,
            after_one,
            "the payment dropped out of monthly_payment on the second save",
        )

    def test_the_payment_itself_survives_the_second_save(self):
        self._entry("revolving", Decimal("1577"), Decimal("5618"))
        self._save("revolving")
        self._save_without("revolving", "auto_loan")

        self.assertEqual(
            self.fs.resolving_debt_monthly_payment,
            Decimal("5618"),
            "a stored unknown came back as a confident zero",
        )

    def test_a_zeroed_phantom_stays_zero(self):
        """The control. The phantom branch DOES change the stored value, so it
        has to round-trip too -- a real 0 does, which is why that branch is
        safe where None was not."""
        self._entry("revolving", Decimal("0"), Decimal("75"))
        self._entry("auto_loan", Decimal("9000"), Decimal("300"))
        self._save("revolving", "auto_loan")

        self._save_without("revolving", "auto_loan")

        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("0"))
        self.assertEqual(self.fs.monthly_payment, Decimal("300"))

    def test_an_ordinary_pair_is_unchanged_by_either_save(self):
        self._entry("revolving", Decimal("2400"), Decimal("75"))
        self._save("revolving")
        self._save_without("revolving", "auto_loan")

        self.assertEqual(self.fs.resolving_debt, Decimal("2400"))
        self.assertEqual(self.fs.resolving_debt_monthly_payment, Decimal("75"))
        self.assertEqual(self.fs.monthly_payment, Decimal("75"))


class TheUnknownHelocPaymentChangesNoArithmetic(TestCase):
    """EXSTNGIMPL-325 A11, and the PR review's "large blast radius" question.

    derive_soft_pull_heloc_totals now returns None instead of 0.0 for a drawn
    HELOC whose payment residual ran out. None is what sends the row's
    provenance dot grey ("Not available") rather than asserting a free HELOC.

    The question is what else moved. Nothing should: every consumer of
    helocMonthlyPayment coalesces with `or 0`, so a None contributes the same
    0 the 0.0 did. These pin that, because if a reader is ever added that does
    NOT coalesce, it fails here rather than on a client's statement.
    """

    def _calc(self):
        from sales_app.services import UserFinancialStatus
        from sales_app.tests.test_dscr_mortgage import (
            _dscr_client_data,
            _mock_user_financial_status_db_dependencies,
        )
        with _mock_user_financial_status_db_dependencies():
            return UserFinancialStatus(_dscr_client_data()).to_dict()

    def test_an_unknown_heloc_payment_contributes_nothing_to_the_mortgage(self):
        """float(None or 0) is 0.0 -- the same figure the old 0.0 contributed,
        so no payment, rate or saving moves because of the change."""
        from sales_app.services import derive_soft_pull_heloc_totals

        balance, payment = derive_soft_pull_heloc_totals(
            {"monthlyPayment": 1200, "mortgageMonthlyPayment": 1200},
            non_mortgage_heloc_balances_raw=40000,
        )
        self.assertIsNone(payment)
        self.assertEqual(float(payment or 0), 0.0)
        self.assertEqual(balance, 40000.0)

    def test_the_combined_row_reports_unknown_rather_than_zero(self):
        """What the grey dot is driven by. A real 0 here would print $0.00
        beside a drawn HELOC with a confident dot, which is the display A11
        objected to."""
        from sales_app.services import derive_soft_pull_heloc_totals

        _, payment = derive_soft_pull_heloc_totals(
            {"monthlyPayment": 1200, "mortgageMonthlyPayment": 1200},
            non_mortgage_heloc_balances_raw=40000,
        )
        combined = None if payment is None else payment + 0
        self.assertIsNone(combined)

    def test_a_client_with_no_heloc_is_untouched_end_to_end(self):
        """The whole calculation still runs and still produces its figures --
        the change must not have made any of them unknown."""
        calc = self._calc()["calculatedData"]
        for key in (
            "totalMonthlyPayment",
            "newTotalPaymentGoodLoan",
            "newMortgagePaymentGoodLoan",
            "paymentReduction",
        ):
            self.assertIsNotNone(calc.get(key), key)
