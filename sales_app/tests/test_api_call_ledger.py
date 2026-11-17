"""Every RealEstateAPI call gets a ledger row, whoever made it.

The portal has always called PropertyDetail on each Property Data page view.
That spend was invisible, so "30,000 free calls a month" was a number no
backfill could be checked against.

TestCase: ApiCallLedger is managed=True so its table exists. Users is
managed=False, so the user is an unsaved in-memory instance and the HTTP call
is mocked -- no test here touches the vendor.
"""

from unittest.mock import patch

from django.test import TestCase

from sales_app.models import ApiCallLedger, Users
from sales_app.views import fetch_property_detail_api


# A real PropertyDetail hit classifies the parcel. Without a propertyType this
# payload is indistinguishable from the subdivision tract EXSTNGIMPL-325 A7
# searches past, so a bare {"currentMortgages": [...]} stub would send these
# ledger tests down the disambiguation path and record extra rows.
DWELLING_PAYLOAD = {
    "data": {
        "id": "3689327",
        "propertyType": "SFR",
        "estimatedValue": 766000,
        "propertyInfo": {"livingSquareFeet": 2502},
        "currentMortgages": [{}],
    }
}


def build_user():
    return Users(
        user_id=97513,
        first_name="STARR",
        last_name="HARRIS",
        address="30485 RIVER POINTE TRL",
        city="UNDERWOOD",
        state="MN",
        zip_code="56586",
    )


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class LedgerTests(TestCase):
    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_successful_call_is_recorded(self, post, _config):
        post.return_value = FakeResponse(DWELLING_PAYLOAD)
        fetch_property_detail_api(build_user())
        entry = ApiCallLedger.objects.get()
        self.assertEqual(entry.endpoint, "PropertyDetail")
        self.assertEqual(entry.user_id, 97513)

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_the_caller_defaults_to_page_view(self, post, _config):
        post.return_value = FakeResponse(DWELLING_PAYLOAD)
        fetch_property_detail_api(build_user())
        self.assertEqual(ApiCallLedger.objects.get().caller, "page_view")

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_the_backfill_identifies_itself(self, post, _config):
        post.return_value = FakeResponse(DWELLING_PAYLOAD)
        fetch_property_detail_api(build_user(), caller="backfill")
        self.assertEqual(ApiCallLedger.objects.get().caller, "backfill")

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_404_still_consumed_a_call_and_is_recorded(self, post, _config):
        post.return_value = FakeResponse(
            {"statusCode": 404, "statusMessage": "Not Found"}
        )
        fetch_property_detail_api(build_user())
        self.assertEqual(ApiCallLedger.objects.count(), 1)

    @patch("time.sleep", return_value=None)
    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_body_level_5xx_is_recorded_as_error_not_hit(self, post, _config, _sleep):
        """The vendor can return HTTP 200 with a 5xx statusCode in the body.

        The existing retry logic treats that as a server error and retries,
        but before this fix _record_api_call was still passed outcome="hit"
        for every one of those attempts, inflating the apparent hit rate.
        """
        post.return_value = FakeResponse(
            {"statusCode": 503, "statusMessage": "Service Unavailable"}
        )
        fetch_property_detail_api(build_user())
        outcomes = list(ApiCallLedger.objects.values_list("outcome", flat=True))
        self.assertTrue(outcomes, "expected at least one ledger row")
        self.assertTrue(all(o == "error" for o in outcomes), outcomes)
        self.assertNotIn("hit", outcomes)

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_ledger_failure_never_breaks_the_page(self, post, _config):
        """A rep opening a profile must not 500 because bookkeeping failed."""
        post.return_value = FakeResponse(DWELLING_PAYLOAD)
        with patch(
            "sales_app.views.ApiCallLedger.objects.create",
            side_effect=RuntimeError("db down"),
        ):
            result = fetch_property_detail_api(build_user())
        self.assertIsNotNone(result)
