"""An entered HELOC must count once, not twice.

The bureau aggregates already carry any HELOC line: revolving debt (REV16 ->
``resolving_debt``) and its payment (REV24 -> ``resolving_debt_monthly_payment``)
include it. On 435 soft-pulled clients with a HELOC the vendor revolving
balance ran a median $59k above the real card balance, and the payment $467
above.

When a rep states the HELOC -- in the Edit Profile "HELOC Balance" box or as a
HELOC row on the soft-pull page -- ``resolve_heloc_totals`` returns it as
"measured" and ``UserFinancialStatus`` adds it to the mortgage side. The same
dollars were still sitting in ``revolvingDebt``, so total debt, the payoff,
the new loan and cash available all went up by the HELOC a second time. On the
soft-pull path the HELOC payment was doubled too, because the vendor REV24 is
preserved for a client with no itemized revolving rows.

The fix peels the HELOC back out of revolving when a rep supplies one, using
the card balance (bankcard_balance) to see how much of revolving is not cards,
exactly as ``split_revolving`` already does for interest pricing.

All fixtures share one shape so the arithmetic can be read off the page:

    mortgage    250,000   payment 1,800
    cards        20,000   payment   600   (bankcard_balance)
    HELOC        60,000   payment   467   (inside vendor revolving for "A")
    installment  10,000   payment   300

    true total debt = 340,000; true monthly outlay = 3,167
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, SoftPullEntry, Users
from sales_app.services import peel_heloc_from_revolving
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.views import (
    extract_financial_status_data,
    get_user_financial_data,
    update_financial_status_from_soft_pull,
)

TRUE_TOTAL_DEBT = 340000.0
TRUE_MONTHLY_OUTLAY = 3167.0


def _create_financial_status(**overrides):
    """One row with the shape in the module docstring. Signal off: see below."""
    fields = dict(
        created_at="2026-06-03",
        level=1,
        new_term_with_goodloan=360,
        home_market_value=Decimal("600000.00"),
        home_market_value_source="manual",
        purchase_price=Decimal("400000.00"),
        mortgage_overall_balance=Decimal("250000.00"),
        mortgage_highest_balance=Decimal("250000.00"),
        mortgage_monthly_payment=Decimal("1800.00"),
        mortgage_current_rate=Decimal("4.00"),
        mortgage_term_length=360,
        installment_debt=Decimal("10000.00"),
        installment_debt_wo_student_loan=Decimal("10000.00"),
        installment_estimated_monthly_payment=Decimal("300.00"),
        student_loan_balance=Decimal("0.00"),
        student_loan_payment=Decimal("0.00"),
        auto_loan_total_balance=Decimal("0.00"),
        heloc_balance=None,
    )
    fields.update(overrides)
    # The cached-savings receiver aborts the transaction on a bare test DB.
    post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
    try:
        return FinancialStatus.objects.create(**fields)
    finally:
        post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)


# Vendor revolving that CONTAINS the HELOC: 20k cards + 60k HELOC, 600 + 467.
HELOC_IN_REVOLVING = dict(
    resolving_debt=Decimal("80000.00"),
    resolving_debt_monthly_payment=Decimal("1067.00"),
    bankcard_balance=Decimal("20000.00"),
    non_mortgage_heloc_balances=Decimal("90000.00"),
    current_balances=Decimal("340000.00"),
    all_balances=Decimal("340000.00"),
    monthly_payment=Decimal("3167.00"),
)

# Vendor revolving that is cards only (bankcard ~ revolving) -- no HELOC on file.
NO_HELOC_IN_REVOLVING = dict(
    resolving_debt=Decimal("20000.00"),
    resolving_debt_monthly_payment=Decimal("600.00"),
    bankcard_balance=Decimal("20000.00"),
    non_mortgage_heloc_balances=Decimal("30000.00"),
    current_balances=Decimal("280000.00"),
    all_balances=Decimal("280000.00"),
    monthly_payment=Decimal("2700.00"),
)


class _HelocClientCase(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 0
    ROW = {}

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="HELOC",
            address="1 MAIN ST", city="NEWARK", state="NJ", zip_code="07001",
            fico=720,
        )
        _create_financial_status(user_id=self.USER_ID, **self.ROW)

    def _calc(self):
        return get_user_financial_data(self.USER_ID)["calculated_data"]

    def _set_column(self, **fields):
        """Write the HELOC columns the way the edit-form save does."""
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(**fields)

    def assertCountedOnce(self, calc, heloc_balance, heloc_payment):
        fd, cd = calc["financialData"], calc["calculatedData"]
        self.assertAlmostEqual(fd["helocBalance"], heloc_balance, places=2)
        self.assertAlmostEqual(fd["helocMonthlyPayment"], heloc_payment, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], TRUE_TOTAL_DEBT, places=2)
        self.assertAlmostEqual(cd["totalMonthlyPayment"], TRUE_MONTHLY_OUTLAY, places=2)


class TestRepEntersAHelocAlreadyInsideRevolving(_HelocClientCase):
    """Client A: the bureau revolving balance already contains the HELOC."""

    USER_ID = 910001
    ROW = HELOC_IN_REVOLVING

    def test_baseline_counts_the_heloc_once_inside_revolving(self):
        calc = self._calc()
        self.assertEqual(calc["financialData"]["helocProvenance"], "derived")
        self.assertAlmostEqual(
            calc["calculatedData"]["totalCurrentBalance"], TRUE_TOTAL_DEBT, places=2
        )

    def test_entered_balance_counts_once_and_comes_out_of_revolving(self):
        self._set_column(heloc_balance=Decimal("60000"), heloc_payment=Decimal("467"))
        calc = self._calc()
        fd = calc["financialData"]
        self.assertEqual(fd["helocProvenance"], "measured")
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 20000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 600.0, places=2)
        self.assertCountedOnce(calc, 60000.0, 467.0)

    def test_entered_balance_without_a_payment_takes_its_share_of_rev24(self):
        """No payment typed: the HELOC's share of REV24 moves with its balance.

        Pro rata on balance: 1,067 x 60,000 / 80,000 = 800.25. Whatever the
        split, the monthly outlay must not change: the same REV24 dollars are
        only being relabelled.
        """
        self._set_column(heloc_balance=Decimal("60000"))
        calc = self._calc()
        fd, cd = calc["financialData"], calc["calculatedData"]
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 20000.0, places=2)
        self.assertAlmostEqual(fd["helocMonthlyPayment"], 800.25, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 266.75, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], TRUE_TOTAL_DEBT, places=2)
        self.assertAlmostEqual(cd["totalMonthlyPayment"], TRUE_MONTHLY_OUTLAY, places=2)

    def test_debt_figures_match_the_unentered_baseline_when_the_figure_agrees(self):
        """Typing in the HELOC the bureau already had must not move the debt.

        The debt is the same 340,000 either way; only its label changes. Before
        the fix total debt and the new loan both moved by about 60,000.

        Cash available and the tax delta DO still move, by design: a stated
        HELOC sits on the mortgage side, which cash available does not count as
        cleared debt and the interest deduction does. That is how main already
        treats every stated HELOC (TestRepEntersAHelocNotInRevolving lands on
        the same figures), so it is classification, not a second count.
        """
        before = self._calc()["calculatedData"]
        self._set_column(heloc_balance=Decimal("60000"), heloc_payment=Decimal("467"))
        after = self._calc()["calculatedData"]
        for key in (
            "totalCurrentBalance",
            "totalMonthlyPayment",
            "newLoanAmountGoodLoan",
            "leftoverBalance",
        ):
            self.assertAlmostEqual(after[key], before[key], places=2, msg=key)

    def test_editing_the_heloc_replaces_it(self):
        self._set_column(heloc_balance=Decimal("60000"), heloc_payment=Decimal("467"))
        self._set_column(heloc_balance=Decimal("50000"), heloc_payment=Decimal("400"))
        calc = self._calc()
        fd, cd = calc["financialData"], calc["calculatedData"]
        self.assertAlmostEqual(fd["helocBalance"], 50000.0, places=2)
        self.assertAlmostEqual(fd["helocMonthlyPayment"], 400.0, places=2)
        # Only the 50k the rep stated leaves revolving; the other 10k of
        # non-card revolving is not theirs to reassign.
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 30000.0, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], TRUE_TOTAL_DEBT, places=2)

    def test_clearing_the_field_reverts_to_the_estimate(self):
        baseline = self._calc()
        self._set_column(heloc_balance=Decimal("60000"), heloc_payment=Decimal("467"))
        self._set_column(heloc_balance=None, heloc_payment=None)
        calc = self._calc()
        self.assertEqual(calc["financialData"]["helocProvenance"], "derived")
        self.assertAlmostEqual(float(calc["financialData"]["revolvingDebt"]), 80000.0, places=2)
        self.assertEqual(calc["calculatedData"], baseline["calculatedData"])


class TestRepEntersAHelocNotInRevolving(_HelocClientCase):
    """Client B: cards only in revolving. The HELOC is new information."""

    USER_ID = 910002
    ROW = NO_HELOC_IN_REVOLVING

    def test_entered_heloc_counts_once_and_revolving_is_untouched(self):
        self._set_column(heloc_balance=Decimal("60000"), heloc_payment=Decimal("467"))
        calc = self._calc()
        self.assertAlmostEqual(float(calc["financialData"]["revolvingDebt"]), 20000.0, places=2)
        self.assertAlmostEqual(
            float(calc["financialData"]["revolvingDebtMonthlyPayment"]), 600.0, places=2
        )
        self.assertCountedOnce(calc, 60000.0, 467.0)


class TestHelocSoftPullEntry(_HelocClientCase):
    """A HELOC row on the soft-pull page, for a client whose revolving is vendor."""

    USER_ID = 910003
    ROW = HELOC_IN_REVOLVING

    def _add_heloc_entry(self):
        fin_id = FinancialStatus.objects.get(user_id=self.USER_ID).financial_status_id
        SoftPullEntry.objects.create(
            user_id=self.USER_ID,
            user_fin_id=fin_id,
            category=SoftPullEntry.Category.HELOC,
            balance_amount=Decimal("60000.00"),
            payment_amount=Decimal("467.00"),
            flag_for_including=True,
        )
        post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        try:
            ok, _ = update_financial_status_from_soft_pull(
                self.USER_ID, fin_id, touched_categories={"heloc"}
            )
        finally:
            post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        self.assertTrue(ok)

    def test_entry_counts_once_in_balance_and_payment(self):
        self._add_heloc_entry()
        self.assertCountedOnce(self._calc(), 60000.0, 467.0)

    def test_entry_does_not_also_count_through_the_column_or_the_residual(self):
        # A stale rep figure in the column, and a monthly_payment with a 500
        # residual nobody has explained. Neither may add to the entry.
        self._set_column(heloc_balance=Decimal("75000"), heloc_payment=Decimal("900"))
        self._add_heloc_entry()
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(
            monthly_payment=Decimal("4134.00")
        )
        self.assertCountedOnce(self._calc(), 60000.0, 467.0)

    def test_itemized_revolving_is_never_peeled(self):
        """Revolving rows from a soft pull are cards; Pre-Fi files HELOCs apart.

        Here revolving (35k) exceeds the stale vendor bankcard figure (20k), but
        the excess is store cards, not the HELOC -- the HELOC has its own row.
        """
        fin_id = FinancialStatus.objects.get(user_id=self.USER_ID).financial_status_id
        SoftPullEntry.objects.create(
            user_id=self.USER_ID, user_fin_id=fin_id,
            category=SoftPullEntry.Category.REVOLVING,
            balance_amount=Decimal("35000.00"), payment_amount=Decimal("900.00"),
            flag_for_including=True,
        )
        self._add_heloc_entry()
        update_financial_status_from_soft_pull(
            self.USER_ID, fin_id, touched_categories={"revolving"}
        )
        fd = self._calc()["financialData"]
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 35000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 900.0, places=2)


class TestNoHelocClientIsUnchanged(_HelocClientCase):
    """Constraint: a client with no HELOC sees the same figures as before.

    Pinned against main (95e7a72) before the fix was written.
    """

    USER_ID = 910004
    ROW = NO_HELOC_IN_REVOLVING

    PINNED = {
        "totalCurrentBalance": 280000.0,
        "totalMonthlyPayment": 2700.0,
        "nonMortgageBalance": 30000.0,
    }

    def test_figures_match_main(self):
        calc = self._calc()
        self.assertEqual(calc["financialData"]["helocProvenance"], "derived")
        for key, value in self.PINNED.items():
            self.assertAlmostEqual(calc["calculatedData"][key], value, places=2, msg=key)
        self.assertAlmostEqual(float(calc["financialData"]["revolvingDebt"]), 20000.0, places=2)


class TestPeelHelocFromRevolving(TestCase):
    """The arithmetic on its own, including the conservative edges."""

    def test_unknown_bankcard_peels_nothing(self):
        # Without a card balance we cannot tell cards from HELOC (split_revolving's rule).
        self.assertEqual(
            peel_heloc_from_revolving(80000, 1067, None, 60000, 467),
            (80000.0, 1067.0, 0.0, 0.0),
        )

    def test_never_peels_more_than_the_non_card_part(self):
        rev, pmt, moved, moved_pmt = peel_heloc_from_revolving(80000, 1067, 20000, 90000, 700)
        self.assertEqual((rev, moved), (20000.0, 60000.0))
        # 60k of a 90k HELOC sat in revolving, so two thirds of its payment did.
        self.assertAlmostEqual(moved_pmt, 466.67, places=2)
        self.assertAlmostEqual(pmt, 600.33, places=2)

    def test_payment_peel_is_capped_at_rev24(self):
        rev, pmt, moved, moved_pmt = peel_heloc_from_revolving(80000, 300, 20000, 60000, 467)
        self.assertEqual((pmt, moved_pmt), (0.0, 300.0))


class TestHelocPaymentExtractedFromThePost(TestCase):
    def test_heloc_payment_maps_onto_the_column(self):
        result = extract_financial_status_data({"heloc_payment": "$467.00"})
        self.assertEqual(result["heloc_payment"], Decimal("467.00"))

    def test_an_empty_box_clears_the_column(self):
        result = extract_financial_status_data({"heloc_payment": ""})
        self.assertIn("heloc_payment", result)
        self.assertIsNone(result["heloc_payment"])


@override_settings(SECURE_SSL_REDIRECT=False)
class TestEditPageShowsTheEstimate(_HelocClientCase):
    """The rep must see the figure their entry replaces."""

    USER_ID = 910005
    ROW = dict(HELOC_IN_REVOLVING, non_mortgage_heloc_balances=Decimal("143006.00"))

    def setUp(self):
        super().setUp()
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp_patch = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def _page(self):
        response = self.client.get(f"/user/{self.USER_ID}/edit/")
        self.assertEqual(response.status_code, 200)
        return response

    def test_payment_box_is_offered(self):
        self.assertContains(self._page(), 'name="heloc_payment"')

    def test_estimate_is_the_placeholder(self):
        # Derived residual: 143,006 - 80,000 - 10,000 - 0 = 53,006.
        self.assertContains(self._page(), 'placeholder="Est. $53,006"')

    def test_save_round_trips_the_payment(self):
        response = self.client.post(
            f"/user/{self.USER_ID}/edit/save/",
            {
                "first_name": "TEST", "last_name": "HELOC", "address": "1 MAIN ST",
                "city": "NEWARK", "state": "NJ", "zip": "07001",
                "heloc_balance": "60000", "heloc_payment": "467",
            },
        )
        self.assertTrue(response.json()["success"], response.json())
        row = FinancialStatus.objects.get(user_id=self.USER_ID)
        self.assertEqual(row.heloc_payment, Decimal("467"))
        self.assertContains(self._page(), 'name="heloc_payment" value="467')
