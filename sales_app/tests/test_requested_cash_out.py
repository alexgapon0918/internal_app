"""The Cash available block's "Add Cash" button must reach the quote.

EXSTNGIMPL-334 shipped the block with the acceptance criterion "Button adds the
total cash" and was closed Done. The button did not add anything: its handler
relabelled itself to "Added", showed "$X cash added to this quote.", and wrote
`data-added-cash` on the container -- an attribute nothing in the codebase ever
read. No request was made and no figure moved. That is the "when we click cash
available ... it does not move the payment" half of the 2026-09-22 report on
client 356150, and it is why the rep hand-built a fake $195,000 second-mortgage
row to force the cash in.

Two rules pinned here:

1. Requested cash-out is money the new loan hands the borrower, so it raises the
   loan and the payment -- but it is NOT current debt, so it must not inflate
   what they pay today or the savings they are compared against.
2. The running total covers the CASH rows only. Summing the estimated home value
   with them made the button read "Add $1,072,617 Cash" for a client whose home
   is worth $836,000.
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings

from sales_app.models import FinancialStatus, Users
from sales_app.services import UserFinancialStatus, build_cash_available_block
from sales_app.views import apply_requested_cash_out
from sales_app.tests.test_fha_loan_amount import _fha_data


@contextmanager
def _mocked_db():
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
            []
        )
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = None
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch(
                    "sales_app.services.property_estimated_value", return_value=None
                ):
                    with patch("sales_app.services.get_base_rate", return_value=0.0675):
                        with patch(
                            "sales_app.services.get_cpi_data_for_year", return_value={}
                        ):
                            yield


CASH = 216_774.64  # her Additional row


class RequestedCashOutTests(SimpleTestCase):
    def test_cash_request_raises_the_loan(self):
        """Cash-out is covered by the new loan, so it is financed like debt.

        $100,000 rather than her $216,774.64: since ISA-08 FHA is capped at
        80% LTV, and her full request would take this $1M home past the
        $800,000 ceiling, where the loan stops growing.
        """
        cash = 100_000.0
        with _mocked_db():
            without = UserFinancialStatus(_fha_data())
        with _mocked_db():
            with_cash = UserFinancialStatus(_fha_data(), requested_cash_out=cash)

        # Same 4% closing-cost adjustment the rest of the debt carries.
        self.assertAlmostEqual(
            with_cash.new_loan_amount - without.new_loan_amount,
            cash * 1.04,
            places=2,
        )

    def test_cash_request_raises_the_new_payment(self):
        with _mocked_db():
            without = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db():
            with_cash = UserFinancialStatus(
                _fha_data(), requested_cash_out=CASH
            ).to_dict()["calculatedData"]

        self.assertGreater(
            with_cash["newPaymentGoodLoanNoEscrow"],
            without["newPaymentGoodLoanNoEscrow"] + 100,
        )

    def test_cash_request_is_not_current_debt(self):
        """It must not inflate what the client pays today, or savings lie."""
        with _mocked_db():
            without = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db():
            with_cash = UserFinancialStatus(
                _fha_data(), requested_cash_out=CASH
            ).to_dict()["calculatedData"]

        self.assertAlmostEqual(
            with_cash["totalMonthlyPayment"], without["totalMonthlyPayment"], places=2
        )

    def test_no_request_changes_nothing(self):
        """NULL is the existing behaviour, to the cent."""
        with _mocked_db():
            baseline = UserFinancialStatus(_fha_data()).new_loan_amount
        with _mocked_db():
            explicit_none = UserFinancialStatus(
                _fha_data(), requested_cash_out=None
            ).new_loan_amount
        with _mocked_db():
            zero = UserFinancialStatus(
                _fha_data(), requested_cash_out=0
            ).new_loan_amount

        self.assertAlmostEqual(explicit_none, baseline, places=2)
        self.assertAlmostEqual(zero, baseline, places=2)

    def test_a_negative_request_is_ignored(self):
        """Never let a stray minus sign shrink the loan."""
        with _mocked_db():
            baseline = UserFinancialStatus(_fha_data()).new_loan_amount
        with _mocked_db():
            negative = UserFinancialStatus(
                _fha_data(), requested_cash_out=-50_000
            ).new_loan_amount

        self.assertAlmostEqual(negative, baseline, places=2)


class CashAvailableTotalTests(SimpleTestCase):
    """The total is cash, so the home value does not belong in it."""

    def _block(self):
        return build_cash_available_block(
            {
                "financialData": {
                    "homeMarketValue": 836_000,
                    "newTermWithGoodloan": 360,
                },
                "calculatedData": {
                    "newLoanAmountGoodLoan": 619_225.36,
                    "extraCashWithScenario2": CASH,
                    "twoDeferredPayments": 17_744.33,
                    "estimatedMonthlyEscrow": 419.584,
                    "newRateGoodLoan": 0.0675,
                },
            }
        )

    def test_home_value_is_still_shown(self):
        self.assertAlmostEqual(self._block()["home_value"], 836_000.0, places=2)

    def test_total_excludes_the_home_value(self):
        block = self._block()
        self.assertAlmostEqual(
            block["total"],
            block["additional_cash"] + block["deferred_and_escrow"],
            places=2,
        )

    def test_total_is_not_the_old_inflated_figure(self):
        block = self._block()
        self.assertLess(block["total"], block["home_value"])


class RequestedCashOutIsPersistedTests(TestCase):
    """The rep's click has to survive a page load."""

    databases = ["default", "for_auth"]

    def test_column_round_trips(self):
        user = Users.objects.create(first_name="Cash", last_name="Request")
        fs = FinancialStatus.objects.create(
            user_id=user.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            requested_cash_out=Decimal("216774.64"),
        )
        fs.refresh_from_db()
        self.assertEqual(fs.requested_cash_out, Decimal("216774.64"))

    def test_defaults_to_null(self):
        user = Users.objects.create(first_name="No", last_name="Request")
        fs = FinancialStatus.objects.create(
            user_id=user.user_id, created_at=date.today(), new_term_with_goodloan=360
        )
        fs.refresh_from_db()
        self.assertIsNone(fs.requested_cash_out)


class ApplyRequestedCashOutTests(TestCase):
    """The server half of the button."""

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Apply", last_name="Cash")
        self.fs = FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
        )

    def _apply(self, raw):
        return apply_requested_cash_out(
            self.user.user_id, self.fs.financial_status_id, raw
        )

    def test_stores_a_request(self):
        ok, err = self._apply(205938)
        self.fs.refresh_from_db()
        self.assertTrue(ok, err)
        self.assertEqual(self.fs.requested_cash_out, Decimal("205938"))

    def test_none_clears_the_request(self):
        """Unticking every cash row has to be able to undo it."""
        self._apply(205938)
        ok, _ = self._apply(None)
        self.fs.refresh_from_db()
        self.assertTrue(ok)
        self.assertIsNone(self.fs.requested_cash_out)

    def test_negative_is_refused(self):
        ok, err = self._apply(-1)
        self.fs.refresh_from_db()
        self.assertFalse(ok)
        self.assertIn("negative", err.lower())
        self.assertIsNone(self.fs.requested_cash_out)

    def test_nonsense_is_refused(self):
        ok, err = self._apply("not a number")
        self.assertFalse(ok)
        self.assertIn("number", err.lower())

    def test_missing_record_is_reported(self):
        ok, err = apply_requested_cash_out(99_999_999, None, 1000)
        self.assertFalse(ok)
        self.assertIn("not found", err.lower())


@override_settings(SECURE_SSL_REDIRECT=False)
class TheSaveEndpointHonoursTheFieldTests(TestCase):
    """EXSTNGIMPL-359 review: the payload -> view contract, which nothing
    covered.

    The tests above call apply_requested_cash_out() directly and the ones in
    test_cash_available_add read template source. Between those two sits the
    layer where the bug actually was: the page omitted the key when the rep
    cleared the field, so the view read "__absent__", never called
    apply_requested_cash_out, and the OLD saved amount survived. Both existing
    layers stayed green through it.

    Three cases, because "absent" and "empty" mean different things here and
    only one of them clears.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        from datetime import date

        from django.contrib.auth import get_user_model
        from django_otp.plugins.otp_totp.models import TOTPDevice

        from sales_app.models import FinancialStatus, Users

        self.user_id = 951001
        FinancialStatus.objects.filter(user_id=self.user_id).delete()
        Users.objects.filter(user_id=self.user_id).delete()
        Users.objects.create(
            user_id=self.user_id,
            first_name="Cash",
            last_name="Saver",
            address="1 Save St",
            city="Austin",
            state="TX",
            zip_code="78701",
        )
        self.fs = FinancialStatus.objects.create(
            user_id=self.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            level=1,
            home_market_value=Decimal("800000.00"),
        )
        debug = patch("auth_app.signals.DEBUG", True)
        debug.start()
        self.addCleanup(debug.stop)
        rep = get_user_model().objects.create_user(
            username="cash-save-rep@example.com", password="test-pass-12345"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _save(self, payload):
        import json

        from django.urls import reverse

        return self.client.post(
            reverse("save_soft_pull_entry", args=[self.user_id]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def _stored(self):
        self.fs.refresh_from_db()
        return self.fs.requested_cash_out

    def test_a_typed_amount_is_stored(self):
        self._save({"requested_cash_out": 60000})
        self.assertEqual(self._stored(), Decimal("60000.00"))

    def test_an_empty_string_clears_it(self):
        """The bug. A rep who deletes their figure and saves must not keep the
        old one -- so the page has to SEND the key, empty, rather than omit
        it."""
        self._save({"requested_cash_out": 60000})
        self.assertEqual(self._stored(), Decimal("60000.00"))

        self._save({"requested_cash_out": ""})
        self.assertIsNone(self._stored())

    def test_omitting_the_key_leaves_it_untouched(self):
        """The other half, and why an empty string cannot simply be swapped
        for omission: a save that never touched the field must not wipe it."""
        self._save({"requested_cash_out": 25000})
        self.assertEqual(self._stored(), Decimal("25000.00"))

        self._save({"affordability": {}})
        self.assertEqual(self._stored(), Decimal("25000.00"))
