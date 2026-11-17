"""The Household view does what a client file does (2026-10-22).

- Every client-file action (edit, property data, emails, documents,
  marketing, base rate) is on the household page.
- Cash to Borrower is one of the household benefits.
- Every debt row is editable; a joint row writes both spouses' entries.
- A folded category still shows its balance and payment.

Also the Financial Details fix: an unticked installment row reached the
profile's installment payment but not its balance.

Run this module on its own -- see test_add_spouse_356 for why.
"""

import json
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.urls import reverse

from sales_app.models import FinancialStatus, SoftPullEntry, Users
from sales_app.services import installment_debt_excluding_student
from sales_app.tests.test_household_benefits import HouseholdBenefitsBase
from sales_app.views import calculate_soft_pull_totals, unchecked_totals_from_entries


class TestTheHouseholdHasTheClientActions(HouseholdBenefitsBase):
    def test_the_action_bar_runs_on_the_mortgage_holders_file(self):
        response = self.get_household()
        anchor = response.context["household_benefits"]["anchor"].user_id
        self.assertEqual(response.context["action_user"].user_id, anchor)
        for name in (
            "user_edit",
            "property_detail_view",
            "enriched_data_view",
            "generate_email",
            "generate_pdf",
            "generate_second_letter",
        ):
            self.assertContains(response, reverse(name, args=[anchor]))
        self.assertContains(response, "Marketing")
        self.assertContains(response, 'id="percentage-display"')

    def test_delete_is_left_to_each_persons_file(self):
        self.rep.user_permissions.add(
            *Permission.objects.filter(codename="can_delete_client")
        )
        self.client.force_login(self.rep)
        response = self.get_household()
        self.assertNotContains(response, 'data-target="#deleteClientModal"')


class TestCashToBorrower(HouseholdBenefitsBase):
    def test_it_is_a_household_benefit(self):
        response = self.get_household()
        benefits = response.context["household_benefits"]
        self.assertIn("cash_to_borrower", benefits)
        self.assertContains(response, "Cash to Borrower")

    def test_the_soft_pull_page_does_not_gain_the_card(self):
        response = self.client.get(f"/user/{self.primary.user_id}/soft_pull/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Cash to Borrower")


class TestFoldedCategoriesShowTheirTotals(HouseholdBenefitsBase):
    def test_household_headers_carry_the_group_totals(self):
        self.row(self.primary, self.primary_file, balance="12000", payment="360")
        response = self.get_household()
        header = response.content.decode().split('id="headingHousehold1"')[1]
        header = header.split('id="collapseHousehold1"')[0]
        self.assertIn("entry-header-total", header)
        self.assertIn("$12,000", header)
        self.assertIn("$360", header)

    def test_soft_pull_headers_carry_the_category_totals(self):
        self.row(self.primary, self.primary_file, balance="12000", payment="360")
        response = self.client.get(f"/user/{self.primary.user_id}/soft_pull/")
        header = response.content.decode().split('id="headingRevolving"')[1]
        header = header.split('id="collapseRevolving"')[0]
        self.assertIn("entry-header-total", header)
        self.assertIn("$12,000", header)
        self.assertIn("$360", header)


class TestDebtsAreEditable(HouseholdBenefitsBase):
    def save(self, entries, **change):
        return self.client.post(
            reverse("household_debt_save", args=[self.household.id]),
            data=json.dumps({"entry_ids": [e.id for e in entries], **change}),
            content_type="application/json",
        )

    def test_every_row_has_an_edit_control(self):
        self.row(self.primary, self.primary_file, lender="A BANK", mask="1111")
        self.row(self.spouse, self.spouse_file, lender="B BANK", mask="2222")
        response = self.get_household()
        self.assertEqual(
            response.content.decode().count('household-debt-edit" data-debt-edit'), 2
        )

    def test_an_edit_saves_and_recomputes_the_owners_file(self):
        entry = self.row(self.spouse, self.spouse_file, balance="8000", payment="240")
        response = self.save(
            [entry],
            balance_amount="5000",
            payment_amount="150",
            flag_for_including=True,
        )
        self.assertTrue(response.json()["success"], response.json())
        entry.refresh_from_db()
        self.assertEqual(entry.balance_amount, Decimal("5000"))
        self.assertEqual(entry.payment_amount, Decimal("150"))
        spouse_file = FinancialStatus.objects.get(pk=self.spouse_file.pk)
        self.assertEqual(spouse_file.resolving_debt, Decimal("5000"))

    def test_a_joint_row_writes_both_reports(self):
        mine = self.row(self.primary, self.primary_file, account_responsibility="J")
        theirs = self.row(self.spouse, self.spouse_file, account_responsibility="J")
        response = self.save(
            [mine, theirs],
            balance_amount="9000",
            payment_amount="270",
            flag_for_including=False,
        )
        self.assertTrue(response.json()["success"], response.json())
        for entry in (mine, theirs):
            entry.refresh_from_db()
            self.assertEqual(entry.balance_amount, Decimal("9000"))
            self.assertFalse(entry.flag_for_including)

    def test_a_debt_outside_the_household_is_refused(self):
        stranger = Users.objects.create(first_name="NOT", last_name="MEMBER")
        file = FinancialStatus.objects.get(user_id=self.primary.user_id)
        foreign = SoftPullEntry.objects.create(
            user_id=stranger.user_id,
            user_fin_id=file.pk,
            category="revolving",
            balance_amount=Decimal("100"),
            payment_amount=Decimal("10"),
        )
        response = self.save([foreign], balance_amount="1", payment_amount="1")
        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertEqual(foreign.balance_amount, Decimal("100"))


class TestUntickedInstallmentReachesTheBalance(HouseholdBenefitsBase):
    """User 371825: Financial Details showed Installment $0 / $4,908."""

    def test_the_balance_column_the_profile_reads_carries_it(self):
        entry = self.row(
            self.primary,
            self.primary_file,
            category="installment",
            balance="586739",
            payment="4908",
            flag_for_including=False,
        )
        totals = unchecked_totals_from_entries([entry])
        self.assertEqual(totals["installment_debt_wo_student_loan"], Decimal("586739"))
        self.assertEqual(totals["installment_total_monthly_payment"], Decimal("4908"))

    def test_with_a_ticked_installment_too_both_count(self):
        # Before the fix the stored (ticked) net figure was positive, so
        # installment_debt_excluding_student returned it and dropped the
        # unticked balance, while the payment still carried it.
        ticked, unticked = Decimal("1000"), Decimal("586739")
        totals = unchecked_totals_from_entries(
            [
                self.row(
                    self.primary,
                    self.primary_file,
                    category="installment",
                    balance=str(unticked),
                    payment="4908",
                    flag_for_including=False,
                ),
            ]
        )
        all_debts = {
            "installmentDebt": ticked + totals["installment_debt"],
            "installmentDebtWoStudentDebt": ticked
            + totals["installment_debt_wo_student_loan"],
            "studentLoanBalance": 0,
        }
        self.assertEqual(
            installment_debt_excluding_student(all_debts), float(ticked + unticked)
        )


class TestOmittedDebts(HouseholdBenefitsBase):
    """2026-10-22: a debt is paid off (ticked), left in the DTI (unticked), or
    omitted (unticked and in no total)."""

    def test_an_omitted_row_is_not_in_the_dti_totals(self):
        kept = self.row(
            self.primary,
            self.primary_file,
            category="installment",
            balance="1000",
            payment="100",
            flag_for_including=False,
        )
        gone = self.row(
            self.primary,
            self.primary_file,
            category="installment",
            balance="9000",
            payment="900",
            flag_for_including=False,
            omitted=True,
            mask="9999",
        )
        totals = unchecked_totals_from_entries([kept, gone])
        self.assertEqual(totals["installment_debt"], Decimal("1000"))
        self.assertEqual(totals["installment_total_monthly_payment"], Decimal("100"))

    def test_an_omitted_student_loan_is_not_recorded(self):
        self.row(
            self.primary,
            self.primary_file,
            category="student_loan",
            balance="20000",
            payment="200",
            flag_for_including=False,
            omitted=True,
        )
        totals = calculate_soft_pull_totals(
            SoftPullEntry.objects.filter(user_id=self.primary.user_id)
        )
        self.assertEqual(totals["student_loan_balance"], 0)

    def test_the_soft_pull_save_stores_it_and_ticking_clears_it(self):
        entry = self.row(self.primary, self.primary_file, flag_for_including=False)
        url = reverse("save_soft_pull_entry", args=[self.primary.user_id])

        def save(**fields):
            payload = {
                "updated_entries": [
                    {
                        "id": entry.id,
                        "account_name": "SAMPLE BANK",
                        "balance_amount": 12000,
                        "payment_amount": 360,
                        "category": "revolving",
                        **fields,
                    }
                ]
            }
            response = self.client.post(
                url, json.dumps(payload), content_type="application/json"
            )
            self.assertTrue(response.json()["success"], response.json())
            entry.refresh_from_db()

        save(flag_for_including=False, omitted=True)
        self.assertTrue(entry.omitted)
        save(flag_for_including=True, omitted=True)
        self.assertTrue(entry.flag_for_including)
        self.assertFalse(entry.omitted)

    def test_the_soft_pull_page_shows_it_and_leaves_it_out_of_the_subtotal(self):
        self.row(self.primary, self.primary_file, balance="12000", payment="360")
        self.row(
            self.primary,
            self.primary_file,
            balance="5000",
            payment="150",
            flag_for_including=False,
            mask="2222",
        )
        self.row(
            self.primary,
            self.primary_file,
            balance="700",
            payment="25",
            flag_for_including=False,
            omitted=True,
            mask="3333",
        )
        response = self.client.get(f"/user/{self.primary.user_id}/soft_pull/")
        self.assertEqual(response.context["revolving_balance_total"], Decimal("17000"))
        self.assertContains(response, 'data-omitted="1"', count=1)
        self.assertContains(response, ">In DTI</button>")
        self.assertContains(response, ">Omitted</button>")

    def test_the_household_editor_can_omit_a_debt(self):
        entry = self.row(self.spouse, self.spouse_file)
        response = self.client.post(
            reverse("household_debt_save", args=[self.household.id]),
            data=json.dumps(
                {
                    "entry_ids": [entry.id],
                    "balance_amount": "12000",
                    "payment_amount": "360",
                    "flag_for_including": False,
                    "omitted": True,
                }
            ),
            content_type="application/json",
        )
        self.assertTrue(response.json()["success"], response.json())
        entry.refresh_from_db()
        self.assertTrue(entry.omitted)
        self.assertFalse(entry.flag_for_including)
        page = self.get_household()
        self.assertEqual(page.context["profile"]["totals"]["balance"], Decimal("0"))
