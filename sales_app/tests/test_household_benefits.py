"""The household page shows the soft-pull benefits panel, for the household.

Owner decision 2026-10-14: one panel, the same four figures as the soft-pull
page (Time Savings, Payment Reduction, Rate Reduction, Tax Difference),
calculated on the mortgage holder's loan with both spouses' included debts
consolidated -- joint accounts once, an unpulled spouse's debts left out.

The page is read-only, so every test that renders it also holds that nothing
was written.

Run this module on its own -- see test_add_spouse_356 for why.
"""

from decimal import Decimal

from django.forms.models import model_to_dict

from sales_app.models import FinancialStatus, SoftPullEntry
from sales_app.tests.test_household_back_nav_356 import HouseholdBackNavBase
from sales_app.views import update_financial_status_from_soft_pull

BENEFIT_KEYS = (
    "termReductionWithSavingsAppliedToRemainingTerm",
    "paymentReduction",
    "yearlyTaxBenefitDifference",
)


class HouseholdBenefitsBase(HouseholdBackNavBase):
    """JAMES (primary) and REBECCA, both with the same default file."""

    def setUp(self):
        super().setUp()
        self.primary_file = FinancialStatus.objects.get(user_id=self.primary.user_id)
        self.spouse_file = FinancialStatus.objects.get(user_id=self.spouse.user_id)

    def row(
        self,
        user,
        file,
        category="revolving",
        balance="12000",
        payment="360",
        lender="SAMPLE BANK",
        mask="1234",
        **extra,
    ):
        fields = dict(
            user_id=user.user_id,
            user_fin_id=file.pk,
            category=category,
            lender=lender,
            account_mask=mask,
            balance_amount=Decimal(balance),
            payment_amount=Decimal(payment),
            flag_for_including=True,
        )
        fields.update(extra)
        return SoftPullEntry.objects.create(**fields)

    def benefits(self):
        before = self.snapshot()
        response = self.get_household()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot(), before, "the household page wrote something")
        return response, response.context["household_benefits"]

    def snapshot(self):
        return (
            [model_to_dict(f) for f in FinancialStatus.objects.order_by("pk")],
            list(SoftPullEntry.objects.order_by("pk").values()),
        )


class TestThePanelRenders(HouseholdBenefitsBase):
    def test_the_soft_pull_panel_is_on_the_household_page(self):
        response, benefits = self.benefits()
        self.assertContains(response, 'id="householdBenefits"')
        self.assertContains(response, 'id="softPullBenefitsPanel"')
        for label in ("Time Savings", "Rate Reduction", "Tax Difference"):
            self.assertContains(response, label)
        # An IRRRL household's card reads "Total monthly reduction" (2026-10-22).
        self.assertRegex(
            response.content.decode(), "Payment Reduction|Total monthly reduction"
        )
        self.assertContains(response, "On JAMES JOHNSON's mortgage")

    def test_an_unpulled_spouse_is_called_out(self):
        self.row(self.primary, self.primary_file)
        response, benefits = self.benefits()
        self.assertFalse(benefits["both_pulled"])
        self.assertContains(response, "One of the two borrowers has no soft pull yet")

    def test_with_both_pulled_there_is_no_caveat(self):
        self.row(self.primary, self.primary_file, lender="A BANK", mask="1111")
        self.row(self.spouse, self.spouse_file, lender="B BANK", mask="2222")
        response, benefits = self.benefits()
        self.assertTrue(benefits["both_pulled"])
        self.assertNotContains(
            response, "One of the two borrowers has no soft pull yet"
        )


class TestItIsTheSoftPullCalculation(HouseholdBenefitsBase):
    def soft_pull_figures(self, user):
        response = self.client.get(f"/user/{user.user_id}/soft_pull/")
        self.assertEqual(response.status_code, 200)
        data = response.context["calculated_data"]["calculatedData"]
        return [data[k] for k in BENEFIT_KEYS] + [response.context["rate_difference"]]

    def household_figures(self, benefits):
        data = benefits["calculated_data"]["calculatedData"]
        return [data[k] for k in BENEFIT_KEYS] + [benefits["rate_difference"]]

    def test_with_only_the_holders_debts_it_matches_their_soft_pull_page(self):
        # The same rows, saved through the soft pull's own path: the two pages
        # must then show the same four figures.
        self.row(self.primary, self.primary_file)
        update_financial_status_from_soft_pull(
            self.primary.user_id, self.primary_file.pk, touched_categories={"revolving"}
        )
        _response, benefits = self.benefits()
        self.assertEqual(
            self.household_figures(benefits), self.soft_pull_figures(self.primary)
        )

    def test_the_spouses_debts_are_consolidated_too(self):
        self.row(
            self.primary,
            self.primary_file,
            balance="12000",
            payment="360",
            lender="A BANK",
            mask="1111",
        )
        self.row(
            self.spouse,
            self.spouse_file,
            balance="8000",
            payment="240",
            lender="B BANK",
            mask="2222",
        )
        _response, benefits = self.benefits()
        financial = benefits["calculated_data"]["financialData"]
        self.assertEqual(Decimal(str(financial["revolvingDebt"])), Decimal("20000"))
        self.assertEqual(
            Decimal(str(financial["revolvingDebtMonthlyPayment"])), Decimal("600")
        )

    def test_a_joint_account_is_counted_once(self):
        # The same card on both reports.
        self.row(self.primary, self.primary_file, lender="SHARED CARD", mask="9999")
        self.row(self.spouse, self.spouse_file, lender="SHARED CARD", mask="9999")
        _response, benefits = self.benefits()
        financial = benefits["calculated_data"]["financialData"]
        self.assertEqual(Decimal(str(financial["revolvingDebt"])), Decimal("12000"))

    def test_an_excluded_row_is_left_out(self):
        """Left out of the plan, kept as leftover debt (Salvador, 2026-10-21:
        "the unticked is left over debt to be included in the DTI"). Since
        every surface reads views.get_user_financial_data, financialData is
        today's state -- every account -- and the unticked row is its own
        line beside the plan."""
        self.row(self.primary, self.primary_file, lender="A BANK", mask="1111")
        self.row(
            self.spouse,
            self.spouse_file,
            lender="B BANK",
            mask="2222",
            flag_for_including=False,
        )
        _response, benefits = self.benefits()
        calculated = benefits["calculated_data"]["calculatedData"]
        self.assertEqual(
            Decimal(str(calculated["planNonMortgageBalance"])), Decimal("12000")
        )
        self.assertEqual(
            Decimal(str(calculated["untickedDebtBalance"])), Decimal("12000")
        )
        self.assertEqual(
            Decimal(str(calculated["untickedDebtPayment"])), Decimal("360")
        )

    def test_business_debt_stays_out_of_the_consumer_figures(self):
        self.row(self.primary, self.primary_file, lender="A BANK", mask="1111")
        self.row(
            self.spouse,
            self.spouse_file,
            lender="LLC CARD",
            mask="2222",
            ownership=SoftPullEntry.Ownership.BUSINESS,
        )
        _response, benefits = self.benefits()
        financial = benefits["calculated_data"]["financialData"]
        self.assertEqual(Decimal(str(financial["revolvingDebt"])), Decimal("12000"))


class TestWhoseMortgage(HouseholdBenefitsBase):
    def test_the_member_with_the_larger_mortgage_is_the_holder(self):
        FinancialStatus.objects.filter(pk=self.primary_file.pk).update(
            mortgage_overall_balance=0
        )
        FinancialStatus.objects.filter(pk=self.spouse_file.pk).update(
            mortgage_overall_balance=410000
        )
        response, benefits = self.benefits()
        self.assertEqual(benefits["anchor"].user_id, self.spouse.user_id)
        self.assertContains(response, "On REBECCA JOHNSON's mortgage")

    def test_a_tie_goes_to_the_primary(self):
        _response, benefits = self.benefits()
        self.assertEqual(benefits["anchor"].user_id, self.primary.user_id)

    def test_a_member_with_no_file_is_skipped(self):
        FinancialStatus.objects.filter(pk=self.primary_file.pk).delete()
        _response, benefits = self.benefits()
        self.assertEqual(benefits["anchor"].user_id, self.spouse.user_id)
