"""A home value a human typed must beat the vendor estimate.

Regression, introduced 2026-09-22 and shipped: preferring the Pre-Fi property
record over `financial_status.home_market_value` was implemented as "the vendor
always wins". Nothing recorded that a human had entered a value, so a rep could
edit the field, watch it save, and have the page keep ignoring it. Measured on
client 356150: typing 1,250,000 or 700,000 both rendered 836,000 and left cash
available unmoved at $306,485.64.

The vendor AVM is a better DEFAULT than a pipeline placeholder -- that is why it
was preferred in the first place, and 356150's stored $1,000,000 is an exact
multiple of 100k, true of only 578 of 229,064 rows. But it is only a default.

Precedence, pinned here:  rep entry  >  vendor AVM  >  stored pipeline value.

`home_market_value_source = 'manual'` is what records the human. It cannot be
inferred: a placeholder and a considered entry look identical in the column.
"""
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from sales_app.models import FinancialStatus, Users
from sales_app.services import MANUAL_SOURCE, UserFinancialStatus
from sales_app.tests.test_fha_loan_amount import _fha_data
from sales_app.views import apply_home_market_value

VENDOR = 836_000.0
STORED = 1_000_000  # _fha_data()'s data[15]


@contextmanager
def _mocked_db(property_value=VENDOR):
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = []
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = None
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch(
                    "sales_app.services.property_estimated_value",
                    return_value=property_value,
                ):
                    with patch(
                        "sales_app.services.get_base_rate", return_value=0.0675
                    ):
                        with patch(
                            "sales_app.services.get_cpi_data_for_year", return_value={}
                        ):
                            yield


def _home_value(**kwargs):
    with _mocked_db(kwargs.pop("property_value", VENDOR)):
        ufs = UserFinancialStatus(_fha_data(), **kwargs)
    return float(ufs.financial_data["homeMarketValue"])


class HomeValuePrecedenceTests(SimpleTestCase):
    def test_a_manual_entry_beats_the_vendor(self):
        """The reported requirement: what we type must be what is used."""
        self.assertEqual(
            _home_value(home_market_value_source=MANUAL_SOURCE), float(STORED)
        )

    def test_a_manual_entry_beats_the_vendor_in_both_directions(self):
        """Not just 'higher wins' -- a lower typed value must stick too."""
        data = _fha_data()
        data[15] = 700_000
        with _mocked_db():
            ufs = UserFinancialStatus(data, home_market_value_source=MANUAL_SOURCE)
        self.assertEqual(float(ufs.financial_data["homeMarketValue"]), 700_000.0)

    def test_without_a_manual_marker_the_vendor_still_wins(self):
        """The 2026-09-22 decision stands for untouched rows."""
        self.assertEqual(_home_value(), VENDOR)
        self.assertEqual(_home_value(home_market_value_source=None), VENDOR)

    def test_with_no_vendor_record_the_stored_value_is_used(self):
        self.assertEqual(_home_value(property_value=None), float(STORED))

    def test_an_unknown_marker_is_not_treated_as_manual(self):
        self.assertEqual(_home_value(home_market_value_source="pipeline"), VENDOR)

    def test_a_manual_entry_moves_cash_available(self):
        """Precedence is worthless if it does not reach the figures."""
        with _mocked_db():
            vendor = UserFinancialStatus(_fha_data()).to_dict()["calculatedData"]
        with _mocked_db():
            typed = UserFinancialStatus(
                _fha_data(), home_market_value_source=MANUAL_SOURCE
            ).to_dict()["calculatedData"]

        self.assertNotAlmostEqual(
            typed["totalAvailableCashOut"], vendor["totalAvailableCashOut"], places=2
        )


class ApplyHomeMarketValueTests(TestCase):
    """Typing a value anywhere must write it AND mark it as ours."""

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Home", last_name="Value")
        self.fs = FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            home_market_value=1_000_000,
        )

    def _apply(self, raw):
        return apply_home_market_value(
            self.user.user_id, self.fs.financial_status_id, raw
        )

    def test_it_overwrites_the_stored_value_and_marks_it_manual(self):
        ok, err = self._apply(925_000)
        self.fs.refresh_from_db()
        self.assertTrue(ok, err)
        self.assertEqual(float(self.fs.home_market_value), 925_000.0)
        self.assertEqual(self.fs.home_market_value_source, MANUAL_SOURCE)

    def test_a_lower_value_overwrites_too(self):
        self._apply(600_000)
        self.fs.refresh_from_db()
        self.assertEqual(float(self.fs.home_market_value), 600_000.0)

    def test_zero_and_negative_are_refused(self):
        for bad in (0, -5):
            ok, err = self._apply(bad)
            self.assertFalse(ok, f"{bad} should be refused")
            self.assertIn("positive", err.lower())
        self.fs.refresh_from_db()
        self.assertEqual(float(self.fs.home_market_value), 1_000_000.0)
        self.assertIsNone(self.fs.home_market_value_source)

    def test_nonsense_is_refused(self):
        ok, err = self._apply("not a number")
        self.assertFalse(ok)
        self.assertIn("number", err.lower())

    def test_clearing_it_drops_back_to_the_vendor(self):
        self._apply(925_000)
        ok, _ = self._apply(None)
        self.fs.refresh_from_db()
        self.assertTrue(ok)
        self.assertIsNone(self.fs.home_market_value_source)


class NewClientHomeValueTests(TestCase):
    """Intake is the third place a rep can type a home value.

    A brand-new client has no property record, so an unmarked value looks
    harmless -- it starts mattering the moment a Pre-Fi pull runs for them, and
    by then the vendor AVM is silently overriding what was typed at intake.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.rep = get_user_model().objects.create_user(
            username="intake-rep@example.com", password="test-pass-12345"
        )

    def _post(self, **extra):
        from sales_app.views import save_new_client_view

        payload = {
            "first_name": "Intake",
            "last_name": "Tester",
            "address": "1 Main St",
            "city": "Franklin",
            "state": "TN",
            "zip_code": "37067",
            "home_market_value": "925000",
            # financial_metrics.created_date is NOT NULL and the view takes it
            # from the form, so the create fails without it.
            "created_date": "01/15/2026",
            # financial_status.new_term_with_goodloan is NOT NULL too.
            "new_term_with_goodloan": "360",
        }
        payload.update(extra)
        request = self.factory.post("/save-new-client", payload)
        request.user = self.rep
        # messages framework needs a backend on a RequestFactory request.
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.middleware import SessionMiddleware

        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)
        return save_new_client_view(request)

    def test_a_home_value_typed_at_intake_is_marked_manual(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        fs = FinancialStatus.objects.filter(
            user__first_name="Intake", user__last_name="Tester"
        ).first()
        self.assertIsNotNone(fs, "the client should have been created")
        self.assertEqual(float(fs.home_market_value), 925_000.0)
        self.assertEqual(fs.home_market_value_source, MANUAL_SOURCE)

    def test_no_home_value_leaves_the_marker_unset(self):
        """Nothing typed -> nothing claimed, so the vendor still wins."""
        self._post(home_market_value="")
        fs = FinancialStatus.objects.filter(
            user__first_name="Intake", user__last_name="Tester"
        ).first()
        self.assertIsNotNone(fs)
        self.assertIsNone(fs.home_market_value_source)


class EditPageHomeValueTests(TestCase):
    """The edit page is the path that was already live when this was asked.

    It does not go through apply_home_market_value -- it writes the column
    inline from the form mapping -- so it needs its own test. Without the
    marker the write lands in the column and every figure keeps using the
    vendor's number: the edit looks saved and changes nothing.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.rep = get_user_model().objects.create_user(
            username="edit-rep@example.com", password="test-pass-12345"
        )
        self.client_row = Users.objects.create(
            first_name="Edit", last_name="Target", address="3 Main St",
            city="Franklin", state="TN", zip_code="37067",
        )
        self.fs = FinancialStatus.objects.create(
            user_id=self.client_row.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            home_market_value=1_000_000,
        )

    def _post(self, **extra):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.middleware import SessionMiddleware

        from sales_app.views import save_user_edit_view

        payload = {
            "first_name": "Edit",
            "last_name": "Target",
            "address": "3 Main St",
            "city": "Franklin",
            "state": "TN",
            "zip_code": "37067",
            "new_term_with_goodloan": "360",
            "home_market_value": "780000",
        }
        payload.update(extra)
        request = self.factory.post(f"/user/{self.client_row.user_id}/edit/save/", payload)
        request.user = self.rep
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)
        return save_user_edit_view(request, self.client_row.user_id)

    def test_editing_the_home_value_marks_it_manual(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.fs.refresh_from_db()
        self.assertEqual(float(self.fs.home_market_value), 780_000.0)
        self.assertEqual(self.fs.home_market_value_source, MANUAL_SOURCE)

    def test_leaving_it_blank_does_not_claim_a_manual_value(self):
        """Blank means 'leave alone', so nothing should be claimed."""
        self._post(home_market_value="")
        self.fs.refresh_from_db()
        self.assertEqual(float(self.fs.home_market_value), 1_000_000.0)
        self.assertIsNone(self.fs.home_market_value_source)
