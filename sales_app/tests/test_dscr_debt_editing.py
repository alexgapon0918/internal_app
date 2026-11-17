"""EXSTNGIMPL-299: editing debts and properties from the DSCR dashboard.

The regression that matters most in this file is TestBusinessDebtIsolation.
Zaur's constraint on the DSCR calc work was "so nothing changes for levels
1/2/3/4/6/7". Entity-held debt is entered here so the DSCR picture is right; if
it leaked into FinancialStatus it would inflate the consolidation figures
quoted to that same client on every other product, and on their printed book.

Everything else pins the save contract. The dashboard writes through
_apply_soft_pull_batch -- the same function the soft-pull page uses -- so it
inherits _preserve_absent and the 2026-07-24 mortgage-wipe safeguard rather
than reimplementing them.
"""

import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, PropertyEntry, SoftPullEntry, Users

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class EditingBase(TestCase):
    def setUp(self):
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = User.objects.create_user(
            username="dscredit", password="TestPass123!@#", email="rep2@example.com"
        )
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        self.lead = Users.objects.create(
            first_name="Marcus",
            last_name="Bennett",
            email="marcus-edit@example.com",
            phone_number="1234567890",
            address="88 Lakeview Dr, Columbus, OH 43221",
        )
        self.uid = self.lead.user_id
        self.fs = FinancialStatus.objects.create(
            user=self.lead,
            created_at=date.today(),
            home_market_value=Decimal("465000.00"),
            mortgage_overall_balance=Decimal("291687.00"),
            mortgage_monthly_payment=Decimal("1499.00"),
            mortgage_current_rate=Decimal("2.75"),
            mortgage_term_length=360,
            new_term_with_goodloan=360,
            level=5,
        )
        self.debts_url = reverse("save_dscr_debts", args=[self.uid])
        self.property_url = reverse("save_dscr_property", args=[self.uid])

    def post(self, url, payload):
        return self.client.post(
            url, data=json.dumps(payload), content_type="application/json"
        )


class TestDebtEditing(EditingBase):
    def test_a_rep_can_add_a_business_line_of_credit(self):
        """The debt a consumer credit pull does not carry. The whole point."""
        resp = self.post(
            self.debts_url,
            {
                "new_entries": [
                    {
                        "category": "business_loc",
                        "balance_amount": 75000,
                        "payment_amount": 1200,
                        "interest_rate": "9.5",
                        "account_name": "Huntington",
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)

        row = SoftPullEntry.objects.get(user_id=self.uid, category="business_loc")
        self.assertEqual(row.balance_amount, Decimal("75000"))
        self.assertEqual(row.interest_rate, Decimal("9.500"))

    def test_a_business_category_implies_business_ownership(self):
        """The rep set the type and not the flag. Filing it as personal would
        put entity debt into the consumer totals."""
        self.post(
            self.debts_url,
            {
                "new_entries": [
                    {
                        "category": "equipment_loan",
                        "balance_amount": 40000,
                        "payment_amount": 800,
                    }
                ]
            },
        )
        row = SoftPullEntry.objects.get(user_id=self.uid, category="equipment_loan")
        self.assertEqual(row.ownership, SoftPullEntry.Ownership.BUSINESS)

    def test_editing_a_row_updates_its_rate(self):
        row = SoftPullEntry.objects.create(
            user_id=self.uid,
            category="revolving",
            balance_amount=Decimal("12000"),
            payment_amount=Decimal("350"),
        )
        resp = self.post(
            self.debts_url,
            {
                "updated_entries": [
                    {
                        "id": row.id,
                        "balance_amount": 12000,
                        "payment_amount": 350,
                        "interest_rate": "22.99",
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.interest_rate, Decimal("22.990"))

    def test_a_blank_rate_clears_to_unknown_not_zero(self):
        """An unknown rate is not a 0% rate, and a zero would drag the blended
        rate down in proportion to how little we know."""
        row = SoftPullEntry.objects.create(
            user_id=self.uid,
            category="revolving",
            balance_amount=Decimal("12000"),
            payment_amount=Decimal("350"),
            interest_rate=Decimal("22.99"),
        )
        self.post(
            self.debts_url,
            {
                "updated_entries": [
                    {
                        "id": row.id,
                        "balance_amount": 12000,
                        "payment_amount": 350,
                        "interest_rate": "",
                    }
                ]
            },
        )
        row.refresh_from_db()
        self.assertIsNone(row.interest_rate)

    def test_an_out_of_range_rate_is_refused_with_a_message(self):
        """725 is a fat finger for 7.25. Clamping it to 100 would put a number
        on the dashboard the rep never typed and cannot see is wrong."""
        resp = self.post(
            self.debts_url,
            {
                "new_entries": [
                    {
                        "category": "revolving",
                        "balance_amount": 1000,
                        "payment_amount": 50,
                        "interest_rate": "725",
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("between 0 and 100", resp.json()["error"])

    def test_amounts_arrive_as_strings_from_the_page_and_are_parsed(self):
        """Every field on the dashboard posts as a string, including "12,000"."""
        row = SoftPullEntry.objects.create(
            user_id=self.uid,
            category="revolving",
            balance_amount=Decimal("1"),
            payment_amount=Decimal("1"),
        )
        resp = self.post(
            self.debts_url,
            {
                "updated_entries": [
                    {
                        "id": row.id,
                        "balance_amount": "12,000",
                        "payment_amount": "$350",
                    }
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.balance_amount, Decimal("12000"))
        self.assertEqual(row.payment_amount, Decimal("350"))

    def test_a_cleared_balance_becomes_null_rather_than_raising(self):
        """A cleared box posts "". The column is nullable, and an amount nobody
        entered is not $0."""
        row = SoftPullEntry.objects.create(
            user_id=self.uid,
            category="revolving",
            balance_amount=Decimal("12000"),
            payment_amount=Decimal("350"),
        )
        resp = self.post(
            self.debts_url,
            {
                "updated_entries": [
                    {"id": row.id, "balance_amount": "", "payment_amount": ""}
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)
        row.refresh_from_db()
        self.assertIsNone(row.balance_amount)
        self.assertIsNone(row.payment_amount)

    def test_a_rep_can_remove_a_debt(self):
        row = SoftPullEntry.objects.create(
            user_id=self.uid,
            category="revolving",
            balance_amount=Decimal("12000"),
            payment_amount=Decimal("350"),
        )
        resp = self.post(self.debts_url, {"deleted_entries": [row.id]})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(SoftPullEntry.objects.filter(id=row.id).exists())

    def test_the_response_carries_rerendered_partials(self):
        """Every dependent figure is recomputed server-side and swapped in, so
        the screen and the database cannot disagree."""
        resp = self.post(
            self.debts_url,
            {
                "new_entries": [
                    {
                        "category": "business_loan",
                        "balance_amount": 10000,
                        "payment_amount": 200,
                    }
                ]
            },
        )
        body = resp.json()
        for key in ("summary_html", "portfolio_html", "debts_html"):
            self.assertIn(key, body)


class TestBusinessDebtIsolation(EditingBase):
    """Entity-held debt must never reach the consumer aggregates.

    Zaur: "so nothing changes for levels 1/2/3/4/6/7".

    These tests assert what the business balance does NOT do, rather than that
    FinancialStatus is untouched -- it is touched on any save, because
    _preserve_absent folds the client's existing mortgage back into the
    aggregates and this fixture starts with those columns NULL. Asserting "no
    field moved" would therefore fail for a reason that has nothing to do with
    the split, and would keep failing once it was fixed.

    The mortgage on the fixture is $291,687 / $1,499. That figure is the
    control: it is what the aggregates should hold after a business-debt save,
    and the business amount must be nowhere in them.
    """

    MORTGAGE_BALANCE = Decimal("291687.00")
    MORTGAGE_PAYMENT = Decimal("1499.00")

    def _add(self, **overrides):
        entry = {
            "category": "business_loc",
            "balance_amount": 250000,
            "payment_amount": 4000,
        }
        entry.update(overrides)
        self.post(self.debts_url, {"new_entries": [entry]})
        self.fs.refresh_from_db()

    def test_a_business_balance_is_not_added_to_the_consumer_aggregates(self):
        self._add()
        # The preserved mortgage, and nothing else. 541,687 here would mean the
        # business line had been folded into the client's personal debt.
        self.assertEqual(self.fs.all_balances, self.MORTGAGE_BALANCE)
        self.assertEqual(self.fs.monthly_payment, self.MORTGAGE_PAYMENT)

    def test_a_business_balance_does_not_reach_the_consolidation_totals(self):
        """current_balances and non_mortgage_heloc_balances are what the
        consolidation figures are sized from."""
        self._add()
        self.assertEqual(self.fs.current_balances or Decimal("0"), Decimal("0"))
        self.assertEqual(
            self.fs.non_mortgage_heloc_balances or Decimal("0"), Decimal("0")
        )

    def test_an_entity_held_card_is_excluded_even_in_an_ordinary_category(self):
        """`revolving` marked business-held. Only the ownership flag can say
        so, and the consumer totals must still leave it out."""
        self._add(category="revolving", ownership="business", balance_amount=90000)
        self.assertEqual(self.fs.all_balances, self.MORTGAGE_BALANCE)
        self.assertEqual(self.fs.resolving_debt or Decimal("0"), Decimal("0"))

    def test_the_same_debt_marked_personal_DOES_reach_the_aggregates(self):
        """The control that gives the three tests above their meaning.

        Without it they would also pass if the save silently wrote nothing at
        all -- which would be a different bug, not the absence of one.
        """
        self._add(category="revolving", ownership="personal", balance_amount=90000)
        self.assertEqual(
            self.fs.all_balances, self.MORTGAGE_BALANCE + Decimal("90000")
        )
        self.assertEqual(self.fs.resolving_debt, Decimal("90000.00"))


class TestPropertyEditing(EditingBase):
    def setUp(self):
        super().setUp()
        self.prop = PropertyEntry.objects.create(
            user_id=self.uid,
            address="1428 Maple Ave",
            address_normalized="1428 MAPLE AVE",
            estimated_value=Decimal("400000"),
        )

    def test_a_rep_can_record_the_escrow_figures_pitia_needs(self):
        """Per-property taxes, insurance and HOA dues -- the gap Zaur listed on
        EXSTNGIMPL-313 as outstanding."""
        resp = self.post(
            self.property_url,
            {
                "property_id": self.prop.id,
                "monthly_taxes": "410",
                "monthly_insurance": "95",
                "monthly_hoa": "0",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.prop.refresh_from_db()
        self.assertEqual(self.prop.monthly_taxes, Decimal("410"))
        self.assertIsNotNone(self.prop.expenses_captured_at)

    def test_clearing_every_escrow_figure_clears_the_capture_time(self):
        """A capture time with no figures would read as "someone entered
        this", the opposite of true."""
        self.post(
            self.property_url,
            {"property_id": self.prop.id, "monthly_taxes": "410",
             "monthly_insurance": "95", "monthly_hoa": "10"},
        )
        self.post(
            self.property_url,
            {"property_id": self.prop.id, "monthly_taxes": "",
             "monthly_insurance": "", "monthly_hoa": ""},
        )
        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_taxes)
        self.assertIsNone(self.prop.expenses_captured_at)

    def test_a_rep_added_property_is_labelled_manual(self):
        """EXSTNGIMPL-299 requires user-entered rows stay distinguishable from
        pulled ones; it is also what decides what a re-pull may overwrite."""
        resp = self.post(
            self.property_url,
            {"action": "create", "address": "77 Investor Way, Columbus OH"},
        )
        self.assertEqual(resp.status_code, 200)
        added = PropertyEntry.objects.get(user_id=self.uid, address__startswith="77")
        self.assertEqual(added.source, PropertyEntry.SOURCE_MANUAL)

    def test_adding_a_duplicate_address_is_refused_readably(self):
        resp = self.post(
            self.property_url, {"action": "create", "address": "1428 maple ave"}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("already in the portfolio", resp.json()["error"])

    def test_a_rep_can_remove_a_property(self):
        resp = self.post(
            self.property_url, {"action": "delete", "property_id": self.prop.id}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(PropertyEntry.objects.filter(id=self.prop.id).exists())

    def test_another_clients_property_cannot_be_written_through_this_url(self):
        """The scoped lookup is the security property, and it is the reason
        save_property_rent documents the same check."""
        other = Users.objects.create(
            first_name="Other", last_name="Client", email="other-dscr@example.com"
        )
        theirs = PropertyEntry.objects.create(
            user_id=other.user_id,
            address="9 Elsewhere Rd",
            address_normalized="9 ELSEWHERE RD",
        )
        resp = self.post(
            self.property_url,
            {"property_id": theirs.id, "monthly_taxes": "999"},
        )
        self.assertEqual(resp.status_code, 404)
        theirs.refresh_from_db()
        self.assertIsNone(theirs.monthly_taxes)

    def test_a_negative_escrow_figure_is_refused(self):
        resp = self.post(
            self.property_url,
            {"property_id": self.prop.id, "monthly_taxes": "-50"},
        )
        self.assertEqual(resp.status_code, 400)
