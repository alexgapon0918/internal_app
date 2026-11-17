"""
Tests for soft pull financial status update logic.
Covers calculate_soft_pull_totals() and update_financial_status_from_soft_pull().
"""

from decimal import Decimal
from datetime import date

from django.test import TestCase

from sales_app.models import Users, FinancialStatus, SoftPullEntry
from sales_app.views import (
    calculate_soft_pull_totals,
    get_soft_pull_unchecked_totals,
    update_financial_status_from_soft_pull,
)


class TestCalculateSoftPullTotals(TestCase):
    """Tests for calculate_soft_pull_totals function."""
    databases = ['default', 'for_auth']

    @classmethod
    def setUpTestData(cls):
        cls.user = Users.objects.create(
            first_name="SoftPull",
            last_name="TestUser",
        )

    def test_empty_queryset_returns_all_zeros(self):
        """Empty queryset should return all zero totals."""
        totals = calculate_soft_pull_totals(SoftPullEntry.objects.none())
        for key, value in totals.items():
            self.assertEqual(value, 0, f"Expected 0 for '{key}', got {value}")

    def test_no_flagged_entries_returns_all_zeros(self):
        """Entries with flag_for_including=False should produce all zero totals."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
            payment_amount=Decimal("1500.00"),
            flag_for_including=False,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        for key, value in totals.items():
            self.assertEqual(value, 0, f"Expected 0 for '{key}', got {value}")

    def test_mixed_categories_correct_totals(self):
        """Verify totals calculated correctly for mortgage, revolving, installment entries."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
            payment_amount=Decimal("1500.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.INSTALLMENT,
            balance_amount=Decimal("15000.00"),
            payment_amount=Decimal("300.00"),
            flag_for_including=True,
        )

        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals['all_balances'], Decimal("220000.00"))
        self.assertEqual(totals['mortgage_overall_balance'], Decimal("200000.00"))
        self.assertEqual(totals['resolving_debt'], Decimal("5000.00"))
        self.assertEqual(totals['installment_debt'], Decimal("15000.00"))
        self.assertEqual(totals['monthly_payment'], Decimal("1950.00"))
        self.assertEqual(totals['mortgage_monthly_payment'], Decimal("1500.00"))
        self.assertEqual(totals['resolving_debt_monthly_payment'], Decimal("150.00"))
        self.assertEqual(totals['installment_total_monthly_payment'], Decimal("300.00"))

    def test_second_mortgage_and_student_loan_totals(self):
        """Second mortgage and student loan entries map to dedicated fields."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("300000.00"),
            payment_amount=Decimal("2000.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.SECOND_MORTGAGE,
            balance_amount=Decimal("50000.00"),
            payment_amount=Decimal("400.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.HELOC,
            balance_amount=Decimal("25000.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("15000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )

        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals['mortgage_overall_balance'], Decimal("300000.00"))
        self.assertEqual(totals['second_mortgage_balance'], Decimal("50000.00"))
        self.assertEqual(totals['student_loan_balance'], Decimal("15000.00"))
        self.assertEqual(totals['current_balances'], Decimal("25000.00"))
        self.assertNotIn(Decimal("15000.00"), [totals['installment_debt']])

    def test_current_balances_excludes_mortgage(self):
        """current_balances should only include non-mortgage entries."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
            payment_amount=Decimal("1500.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )

        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals['current_balances'], Decimal("5000.00"))
        self.assertEqual(totals['all_balances'], Decimal("205000.00"))
        self.assertNotEqual(totals['current_balances'], totals['all_balances'])

    def test_unticked_student_loan_is_recorded_but_not_consolidated(self):
        """Excluded means 'not consolidated', never 'does not exist'."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["student_loan_balance"], Decimal("17506.00"))
        self.assertEqual(totals["student_loan_payment"], Decimal("213.00"))
        self.assertEqual(totals["all_balances"], 0)
        self.assertEqual(totals["monthly_payment"], 0)

    def test_ticked_student_loan_counts_everywhere(self):
        """Ticking one adds it to the consolidation aggregates too."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["student_loan_balance"], Decimal("17506.00"))
        self.assertEqual(totals["all_balances"], Decimal("17506.00"))
        self.assertEqual(totals["monthly_payment"], Decimal("213.00"))

    def test_unticked_non_student_row_is_still_ignored_entirely(self):
        """The new rule is student-only; other categories are unchanged."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.AUTO_LOAN,
            balance_amount=Decimal("9000.00"),
            payment_amount=Decimal("300.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["auto_loan_total_balance"], 0)
        self.assertEqual(totals["all_balances"], 0)

    def test_mixed_ticked_and_unticked_student_loans(self):
        """Both rows are recorded; only the ticked one is consolidated."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("10000.00"),
            payment_amount=Decimal("100.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("7506.00"),
            payment_amount=Decimal("113.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["student_loan_balance"], Decimal("17506.00"))
        self.assertEqual(totals["student_loan_payment"], Decimal("213.00"))
        self.assertEqual(totals["all_balances"], Decimal("10000.00"))
        self.assertEqual(totals["monthly_payment"], Decimal("100.00"))


class TestGetSoftPullUncheckedTotals(TestCase):
    """The excluded-only pass that _build_full_financial_result ADDS on top of
    FinancialStatus to build the PDF book's current state."""
    databases = ['default', 'for_auth']

    @classmethod
    def setUpTestData(cls):
        cls.user = Users.objects.create(
            first_name="Unchecked",
            last_name="TestUser",
        )

    def test_unticked_student_loan_is_not_contributed_twice(self):
        """Regression: must NOT report student_loan_balance.

        calculate_soft_pull_totals already writes unticked student loans onto
        FinancialStatus, and _build_full_financial_result adds this dict on top
        of it. Reporting the balance here too doubled the student debt shown in
        the client-facing book. all_balances/monthly_payment must still be
        reported, because FinancialStatus genuinely excludes unticked rows there.
        """
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )

        totals = get_soft_pull_unchecked_totals(self.user.user_id, None)

        self.assertEqual(totals["student_loan_balance"], Decimal("0"))
        self.assertEqual(totals["student_loan_payment"], Decimal("0"))
        self.assertEqual(totals["all_balances"], Decimal("17506.00"))
        self.assertEqual(totals["monthly_payment"], Decimal("213.00"))

    def test_ticked_rows_are_not_reported_at_all(self):
        """This pass covers excluded rows only."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )

        totals = get_soft_pull_unchecked_totals(self.user.user_id, None)

        self.assertEqual(totals["all_balances"], Decimal("0"))
        self.assertEqual(totals["resolving_debt"], Decimal("0"))


class TestUpdateFinancialStatusFromSoftPull(TestCase):
    """Tests for update_financial_status_from_soft_pull function."""
    databases = ['default', 'for_auth']

    @classmethod
    def setUpTestData(cls):
        cls.user = Users.objects.create(
            first_name="Update",
            last_name="TestUser",
        )

    def _create_financial_status(self, **kwargs):
        """Helper to create a FinancialStatus with sensible defaults."""
        defaults = {
            "user": self.user,
            "created_at": date.today(),
            "new_term_with_goodloan": 180,
            "all_balances": Decimal("466229.00"),
            "current_balances": Decimal("61297.00"),
            "non_mortgage_heloc_balances": Decimal("61297.00"),
            "mortgage_overall_balance": Decimal("404932.00"),
            "monthly_payment": Decimal("2992.91"),
            "resolving_debt": Decimal("36366.00"),
            "resolving_debt_monthly_payment": Decimal("652.00"),
            "installment_debt": Decimal("24931.00"),
            "installment_debt_wo_student_loan": Decimal("24931.00"),
            "installment_total_monthly_payment": Decimal("267.91"),
            "installment_max_payment": Decimal("267.91"),
            "auto_loan_total_balance": Decimal("0.00"),
            "auto_loan_max_payment": Decimal("0.00"),
            "mortgage_highest_balance": Decimal("404932.00"),
            "mortgage_monthly_payment": Decimal("2073.00"),
            "mortgage_highest_payment": Decimal("2073.00"),
            "student_loan_balance": Decimal("25000.00"),
            "student_loan_payment": Decimal("300.00"),
        }
        defaults.update(kwargs)
        return FinancialStatus.objects.create(**defaults)

    def test_no_flagged_entries_zeros_soft_pull_fields(self):
        """When no entries are included, all soft-pull-derived fields are set to 0."""
        fs = self._create_financial_status()

        # Create entries with flag_for_including=False
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=False,
        )

        update_financial_status_from_soft_pull(self.user.user_id, fs.financial_status_id)

        fs.refresh_from_db()
        self.assertEqual(fs.all_balances, Decimal("0.00"))
        self.assertEqual(fs.current_balances, Decimal("0.00"))
        self.assertEqual(fs.mortgage_overall_balance, Decimal("0.00"))
        self.assertEqual(fs.resolving_debt, Decimal("0.00"))
        self.assertEqual(fs.monthly_payment, Decimal("0.00"))
        self.assertEqual(fs.installment_debt, Decimal("0.00"))
        self.assertEqual(fs.auto_loan_total_balance, Decimal("0.00"))
        self.assertEqual(fs.second_mortgage_balance, Decimal("0.00"))
        self.assertEqual(fs.second_mortgage_monthly_payment, Decimal("0.00"))
        self.assertEqual(fs.student_loan_balance, Decimal("0.00"))
        self.assertEqual(fs.student_loan_payment, Decimal("0.00"))

    def test_student_loans_zeroed_when_removed_from_soft_pull(self):
        """Removing all student-loan entries resets FS student loan fields to 0."""
        fs = self._create_financial_status(
            student_loan_balance=Decimal("25000.00"),
            student_loan_payment=Decimal("300.00"),
        )

        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )

        update_financial_status_from_soft_pull(self.user.user_id, fs.financial_status_id)

        fs.refresh_from_db()
        self.assertEqual(fs.student_loan_balance, Decimal("0.00"))
        self.assertEqual(fs.student_loan_payment, Decimal("0.00"))

    def test_updates_student_loan_fields_from_soft_pull(self):
        fs = self._create_financial_status()

        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("12000.00"),
            payment_amount=Decimal("125.00"),
            flag_for_including=True,
        )

        update_financial_status_from_soft_pull(self.user.user_id, fs.financial_status_id)

        fs.refresh_from_db()
        self.assertEqual(fs.student_loan_balance, Decimal("12000.00"))
        self.assertEqual(fs.student_loan_payment, Decimal("125.00"))

    def test_updates_second_mortgage_fields_from_soft_pull(self):
        fs = self._create_financial_status()

        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.SECOND_MORTGAGE,
            balance_amount=Decimal("75000.00"),
            payment_amount=Decimal("550.00"),
            flag_for_including=True,
        )

        update_financial_status_from_soft_pull(self.user.user_id, fs.financial_status_id)

        fs.refresh_from_db()
        self.assertEqual(fs.second_mortgage_balance, Decimal("75000.00"))
        self.assertEqual(fs.second_mortgage_monthly_payment, Decimal("550.00"))

    def test_uses_current_balances_not_all(self):
        """current_balances should use non-mortgage totals, not all_balances."""
        fs = self._create_financial_status()

        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=Decimal("200000.00"),
            payment_amount=Decimal("1500.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )

        update_financial_status_from_soft_pull(self.user.user_id, fs.financial_status_id)

        fs.refresh_from_db()
        self.assertEqual(fs.current_balances, Decimal("5000.00"))
        self.assertEqual(fs.all_balances, Decimal("205000.00"))
        self.assertNotEqual(fs.current_balances, fs.all_balances)

    def test_untouched_category_is_not_wiped(self):
        """Regression (2026-07-24 mortgage wipe): a save that does NOT touch the
        mortgage must not zero it, even with no mortgage soft-pull rows."""
        fs = self._create_financial_status(
            mortgage_overall_balance=Decimal("233272.00"),
            mortgage_highest_balance=Decimal("233272.00"),
            mortgage_monthly_payment=Decimal("1961.00"),
            mortgage_highest_payment=Decimal("1961.00"),
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("8000.00"),
            payment_amount=Decimal("160.00"),
            flag_for_including=True,
        )

        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id,
            touched_categories={"revolving"},
        )

        fs.refresh_from_db()
        self.assertEqual(fs.mortgage_highest_balance, Decimal("233272.00"))
        self.assertEqual(fs.mortgage_monthly_payment, Decimal("1961.00"))
        self.assertEqual(fs.resolving_debt, Decimal("8000.00"))
        # preserved mortgage is folded back into the aggregate balance
        self.assertGreaterEqual(fs.all_balances, Decimal("241272.00"))

    def test_preserved_installment_stays_net_of_student_loans(self):
        """Regression (user 370514): a bureau-loaded row holds installment_debt
        GROSS of student loans. A save touching only student loans, with no
        installment rows, must preserve the NET figure -- not write the gross
        one into installment_debt_wo_student_loan, which the profile shows as
        "Total Installment (No Edu)"."""
        fs = self._create_financial_status(
            installment_debt=Decimal("114145.00"),
            installment_debt_wo_student_loan=Decimal("896.00"),
            student_loan_balance=Decimal("113249.00"),
            current_balances=Decimal("896.00"),
            non_mortgage_heloc_balances=Decimal("896.00"),
            resolving_debt=Decimal("0.00"),
            resolving_debt_monthly_payment=Decimal("0.00"),
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("113249.00"),
            payment_amount=Decimal("523.00"),
            flag_for_including=False,
        )

        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id,
            touched_categories={"student_loan"},
        )

        fs.refresh_from_db()
        self.assertEqual(fs.installment_debt, Decimal("896.00"))
        self.assertEqual(fs.installment_debt_wo_student_loan, Decimal("896.00"))
        self.assertEqual(fs.current_balances, Decimal("896.00"))
        self.assertEqual(fs.student_loan_balance, Decimal("113249.00"))

        # A second save reads back the net figure it wrote and keeps it.
        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertEqual(fs.installment_debt_wo_student_loan, Decimal("896.00"))

    def test_preserved_installment_falls_back_to_the_subtraction(self):
        """A legacy row with no stored net figure preserves gross - student."""
        fs = self._create_financial_status(
            installment_debt=Decimal("30000.00"),
            installment_debt_wo_student_loan=None,
            student_loan_balance=Decimal("25000.00"),
        )
        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id,
            touched_categories={"revolving"},
        )
        fs.refresh_from_db()
        self.assertEqual(fs.installment_debt, Decimal("5000.00"))
        self.assertEqual(fs.installment_debt_wo_student_loan, Decimal("5000.00"))

    def test_touched_category_still_zeroes(self):
        """Touching a category (e.g. removing its last row) still zeroes it, so a
        rep can intentionally clear a debt."""
        fs = self._create_financial_status(
            mortgage_overall_balance=Decimal("233272.00"),
            mortgage_highest_balance=Decimal("233272.00"),
        )

        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id,
            touched_categories={"mortgage"},
        )

        fs.refresh_from_db()
        self.assertEqual(fs.mortgage_highest_balance, Decimal("0.00"))
        self.assertEqual(fs.mortgage_overall_balance, Decimal("0.00"))

    def test_unticked_student_loan_is_not_zeroed_on_save(self):
        """Regression: an unticked student loan must survive a save.

        The touched_categories guard does not protect this case -- the category
        HAS rows, they are just unticked -- so the protection has to come from
        calculate_soft_pull_totals recording student debt regardless of the tick.
        """
        fs = self._create_financial_status(
            student_loan_balance=Decimal("17506.00"),
            student_loan_payment=Decimal("213.00"),
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )

        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )

        fs.refresh_from_db()
        self.assertEqual(fs.student_loan_balance, Decimal("17506.00"))
        self.assertEqual(fs.student_loan_payment, Decimal("213.00"))

    def test_ticked_student_loan_sets_the_consolidation_flag(self):
        fs = self._create_financial_status(consolidate_student_loans=False)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)

    def test_unticked_student_loan_clears_the_consolidation_flag(self):
        fs = self._create_financial_status(consolidate_student_loans=True)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertFalse(fs.consolidate_student_loans)
        # The balance is still recorded -- excluded never means "does not exist".
        self.assertEqual(fs.student_loan_balance, Decimal("17506.00"))

    def test_untouched_student_category_preserves_the_rep_decision(self):
        """A pull that returns no student data must not undo a rep's opt-in."""
        fs = self._create_financial_status(consolidate_student_loans=True)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="revolving",
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"revolving"},
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)

    def test_present_but_untouched_student_rows_still_sync_the_flag(self):
        """Ticked student rows exist but this save's touched_categories omits
        'student_loan' (e.g. a diff-only caller that only reports the categories
        it actually changed). present_categories must still catch this, or the
        flag goes stale while calculate_soft_pull_totals -- which ignores
        touched_categories entirely -- recomputes student_loan_balance/payment
        from those same rows. That mismatch is exactly the within-save
        contradiction this branch exists to prevent.
        """
        fs = self._create_financial_status(consolidate_student_loans=False)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"revolving"},
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)

    def test_removing_every_student_row_clears_the_flag(self):
        """A rep deleting all student rows must not leave the opt-in stranded.

        Distinct from the unticked case: .exists() is False because there are no
        rows at all, not because the rows present are unticked.
        """
        fs = self._create_financial_status(consolidate_student_loans=True)
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertFalse(fs.consolidate_student_loans)

    def test_legacy_caller_with_no_touched_categories_recomputes(self):
        """touched_categories=None is the pre-safeguard full-recompute path.

        Direct/older callers pass None (views.py:6008 docstring). That branch of
        the guard is otherwise unexercised, so a change to the condition could
        drop it silently.
        """
        fs = self._create_financial_status(consolidate_student_loans=False)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)


class TestSoftPullHelocPaymentRecovery(TestCase):
    """HELOC has no FS column; detail page must match soft-pull entry payments."""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.user = Users.objects.create(
            first_name="Heloc",
            last_name="PaymentUser",
        )

    def test_entry_totals_match_soft_pull_page_payment(self):
        from sales_app.services import soft_pull_heloc_totals_from_entries

        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.HELOC,
            balance_amount=Decimal("46474.00"),
            payment_amount=Decimal("356.00"),
            flag_for_including=True,
        )
        bal, pmt = soft_pull_heloc_totals_from_entries(self.user.user_id)
        self.assertEqual(bal, 46474.0)
        self.assertEqual(pmt, 356.0)

    def test_no_heloc_rows_returns_none(self):
        from sales_app.services import soft_pull_heloc_totals_from_entries

        self.assertIsNone(soft_pull_heloc_totals_from_entries(self.user.user_id))

    def test_residual_still_subtracts_auto_payment2(self):
        """Fallback residual must honor a real second auto payment when present."""
        from sales_app.services import derive_soft_pull_heloc_totals

        financial_data = {
            "nonMortgageHelocBalances": 46474.0,
            "revolvingDebt": 0.0,
            "installmentDebt": 0.0,
            "autoLoanTotalBalance": 0.0,
            "monthlyPayment": 682.0,
            "mortgageMonthlyPayment": 0.0,
            "secondMortgageMonthlyPayment": 0.0,
            "revolvingDebtMonthlyPayment": 0.0,
            "installmentTotalMonthlyPayment": 0.0,
            "installmentEstimatedMonthlyPayment": 0.0,
            "autoLoanMaxPayment": 100.0,
            "autoLoanMaxPayment2": 226.0,
            "studentLoanPayment": 0.0,
            "consolidateStudentLoans": False,
        }
        bal, pmt = derive_soft_pull_heloc_totals(
            financial_data,
            non_mortgage_heloc_balances_raw=46474.0,
        )
        self.assertEqual(bal, 46474.0)
        self.assertEqual(pmt, 356.0)

    def test_null_nmh_returns_none_not_zero(self):
        """NULL non_mortgage_heloc_balances must not collapse to a zero balance."""
        from sales_app.services import derive_soft_pull_heloc_totals

        bal, pmt = derive_soft_pull_heloc_totals(
            {"monthlyPayment": 7005.0},
            non_mortgage_heloc_balances_raw=None,
        )
        self.assertIsNone(bal)
        self.assertIsNone(pmt)

    def test_resolve_unknown_when_nmh_null(self):
        """User-38 case: payment total exists but HELOC balance column is NULL."""
        from sales_app.services import resolve_heloc_totals

        financial_data = {
            "monthlyPayment": 7005.0,
            "mortgageMonthlyPayment": 1454.0,
            "secondMortgageMonthlyPayment": 0.0,
            "revolvingDebtMonthlyPayment": 2994.0,
            "installmentTotalMonthlyPayment": 0.0,
            "installmentEstimatedMonthlyPayment": 0.0,
            "autoLoanMaxPayment": 1209.0,
            "autoLoanMaxPayment2": 0.0,
            "studentLoanPayment": 0.0,
            "consolidateStudentLoans": False,
        }
        bal, pmt, provenance = resolve_heloc_totals(
            financial_data,
            self.user.user_id,
            non_mortgage_heloc_balances_raw=None,
        )
        self.assertIsNone(bal)
        self.assertIsNone(pmt)
        self.assertEqual(provenance, "unknown")

    def test_unknown_heloc_excluded_from_mortgage_aggregate(self):
        """EXSTNGIMPL-314: unclassified remainder stays in total outlay, not mortgage."""
        from unittest.mock import patch
        from sales_app.services import UserFinancialStatus

        data = [0] * 60
        data[0] = self.user.user_id
        data[13] = self.user.user_id
        data[20] = 7005.0
        data[22] = 0  # positional normalized NULL
        data[23] = 250000.0
        data[27] = 1454.0
        # Balances behind the payments: the payment gate zeroes a payment
        # against a $0 balance, and these are real debts.
        data[34] = 99800.0
        data[35] = 2994.0
        data[43] = 52000.0
        data[44] = 1209.0
        data[50] = 1

        with patch("sales_app.services.FinancialMetrics") as mock_fm, patch(
            "sales_app.services.FhaCalculation"
        ) as mock_fha, patch(
            "sales_app.services.soft_pull_heloc_totals_from_entries",
            return_value=None,
        ), patch("sales_app.services.get_base_rate", return_value=0.0575), patch(
            "sales_app.services.get_cpi_data_for_year", return_value={}
        ):
            mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = []
            mock_fha.objects.filter.return_value.first.return_value = None
            ufs = UserFinancialStatus(
                data,
                non_mortgage_heloc_balances=None,
            )

        self.assertEqual(ufs.financial_data["helocProvenance"], "unknown")
        self.assertIsNone(ufs.financial_data["helocSecondMortgageMonthlyPayment"])
        self.assertEqual(ufs._mortgage_payment, 1454.0)
        self.assertEqual(ufs.total_monthly_payment, 7005.0)

    def test_residual_skips_excluded_student_payment(self):
        """Unchecked soft-pull student loans stay on studentLoanPayment but not monthly."""
        from sales_app.services import derive_soft_pull_heloc_totals

        financial_data = {
            "nonMortgageHelocBalances": 46474.0,
            "revolvingDebt": 0.0,
            "installmentDebt": 0.0,
            "autoLoanTotalBalance": 0.0,
            "monthlyPayment": 356.0,
            "mortgageMonthlyPayment": 0.0,
            "secondMortgageMonthlyPayment": 0.0,
            "revolvingDebtMonthlyPayment": 0.0,
            "installmentTotalMonthlyPayment": 0.0,
            "installmentEstimatedMonthlyPayment": 0.0,
            "autoLoanMaxPayment": 0.0,
            "autoLoanMaxPayment2": 0.0,
            "studentLoanPayment": 326.0,
            "consolidateStudentLoans": False,
        }
        _, pmt = derive_soft_pull_heloc_totals(
            financial_data,
            non_mortgage_heloc_balances_raw=46474.0,
        )
        self.assertEqual(pmt, 356.0)

    def test_soft_pull_update_clears_auto_loan_max_payment2(self):
        fs = FinancialStatus.objects.create(
            user=self.user,
            created_at=date.today(),
            auto_loan_max_payment=Decimal("100.00"),
            auto_loan_max_payment_2=Decimal("326.00"),
            auto_loan_total_balance=Decimal("5000.00"),
            monthly_payment=Decimal("100.00"),
            current_balances=Decimal("5000.00"),
            non_mortgage_heloc_balances=Decimal("5000.00"),
            all_balances=Decimal("5000.00"),
            new_term_with_goodloan=360,
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.AUTO_LOAN,
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("100.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"auto_loan"},
        )
        fs.refresh_from_db()
        self.assertEqual(fs.auto_loan_max_payment, Decimal("100.00"))
        self.assertEqual(fs.auto_loan_max_payment_2, Decimal("0.00"))
