"""EXSTNGIMPL-325 A7 -- the address returns two parcels, take the house.

PropertyDetail by address returns ONE parcel. At 7218 S UKRAINE ST, AURORA CO
80016 two APNs share the situs address and the one it returns is the Saddle
Rock subdivision tract, not user 178465's house. The fixtures here are the real
vendor payloads for that address, trimmed to the fields under test:

    parcel_tract_226913595.json   OTHER, $135, 0 sqft, owner "Saddle Rock"
    parcel_house_3689327.json     SFR, $766,000, 2502 sqft, owner "Heba Bandar"
    autocomplete_ukraine_st.json  both parcels, house ranked first

A2's sold-property test runs on whatever this returns, so getting it wrong here
does not produce a blank panel -- it produces a confident, wrong answer about
whether a client still owns their home.

No test here touches the vendor.
"""

import json
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from sales_app.models import ApiCallLedger, Users
from sales_app.property_parcel import (
    autocomplete_property_ids,
    parcel_is_a_dwelling,
)
from sales_app.views import fetch_property_detail_api

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


TRACT = _fixture("parcel_tract_226913595.json")
HOUSE = _fixture("parcel_house_3689327.json")
AUTOCOMPLETE = _fixture("autocomplete_ukraine_st.json")


def build_user():
    return Users(
        user_id=178465,
        first_name="DAVID",
        last_name="GALLAGHER",
        address="7218 S UKRAINE ST",
        city="AURORA",
        state="CO",
        zip_code="80016",
    )


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class Vendor:
    """Routes a mocked requests.post by URL and payload, and counts calls."""

    def __init__(self, detail_by_address, autocomplete=None, detail_by_id=None):
        self.detail_by_address = detail_by_address
        self.autocomplete = autocomplete
        self.detail_by_id = detail_by_id or {}
        self.calls = []

    def __call__(self, url, json=None, headers=None, timeout=None):
        payload = json or {}
        if "AutoComplete" in url:
            self.calls.append(("AutoComplete", payload.get("search")))
            if self.autocomplete is None:
                raise RuntimeError("AutoComplete is down")
            return FakeResponse(self.autocomplete)
        if "id" in payload:
            self.calls.append(("PropertyDetail:id", payload["id"]))
            return FakeResponse(self.detail_by_id.get(payload["id"], {"statusCode": 404}))
        self.calls.append(("PropertyDetail:address", payload.get("address")))
        return FakeResponse(self.detail_by_address)

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


class TheHeuristicTests(SimpleTestCase):
    def test_the_subdivision_tract_is_not_a_dwelling(self):
        self.assertFalse(parcel_is_a_dwelling(TRACT["data"]))

    def test_the_house_is_a_dwelling(self):
        self.assertTrue(parcel_is_a_dwelling(HOUSE["data"]))

    def test_a_classified_dwelling_survives_a_missing_estimate(self):
        """A vendor gap is not evidence of the wrong parcel. Rejecting on it
        would spend two extra calls on every view of any thin record."""
        self.assertTrue(parcel_is_a_dwelling({"propertyType": "SFR"}))
        self.assertTrue(
            parcel_is_a_dwelling({"propertyType": "CONDO", "estimatedValue": None})
        )

    def test_nothing_at_all_is_not_a_dwelling(self):
        self.assertFalse(parcel_is_a_dwelling({}))
        self.assertFalse(parcel_is_a_dwelling(None))

    def test_the_house_is_ranked_first_and_the_tract_is_excluded(self):
        self.assertEqual(
            autocomplete_property_ids(AUTOCOMPLETE, exclude_id="226913595"),
            ["3689327"],
        )

    def test_a_payload_that_is_not_a_search_result_yields_nothing(self):
        """PropertyDetail puts an object under "data" where AutoComplete puts a
        list. Reading the wrong one must return nothing, not raise: an
        exception here was swallowed by the caller's retry loop and turned a
        working page into a None."""
        self.assertEqual(autocomplete_property_ids(TRACT), [])
        self.assertEqual(autocomplete_property_ids({"data": "nonsense"}), [])
        self.assertEqual(autocomplete_property_ids(None), [])


class TheRepairTests(TestCase):
    """Driving fetch_property_detail_api, which is what the page calls."""

    def _run(self, vendor):
        with patch("sales_app.views.config", return_value="test-key"), patch(
            "sales_app.views.requests.post", side_effect=vendor
        ):
            return fetch_property_detail_api(build_user())

    def test_the_tract_is_replaced_by_the_house(self):
        vendor = Vendor(TRACT, AUTOCOMPLETE, {"3689327": HOUSE})
        result = self._run(vendor)
        self.assertEqual(result["data"]["id"], 3689327)
        self.assertEqual(result["data"]["propertyType"], "SFR")

    def test_the_replacement_carries_the_sale_that_proves_the_client_sold(self):
        """The point of A7 is not a prettier parcel, it is that A2 gets to ask
        its question of the right record. On the tract the seller is
        "D R Horton Inc" and the sold test returns a confident negative."""
        vendor = Vendor(TRACT, AUTOCOMPLETE, {"3689327": HOUSE})
        result = self._run(vendor)
        sellers = result["data"]["lastSale"]["sellerNames"]
        self.assertIn("Gallagher", sellers)
        self.assertNotIn("Horton", sellers)

    def test_a_good_parcel_costs_no_extra_calls(self):
        """The allowance is 30,000 a month and shared with the backfill. A
        page view of a normal client must still be exactly one call."""
        vendor = Vendor(HOUSE)
        result = self._run(vendor)
        self.assertEqual(result["data"]["id"], 3689327)
        self.assertEqual(vendor.count("PropertyDetail:address"), 1)
        self.assertEqual(vendor.count("AutoComplete"), 0)
        self.assertEqual(vendor.count("PropertyDetail:id"), 0)

    def test_the_search_is_never_asked_for_the_parcel_we_already_rejected(self):
        vendor = Vendor(TRACT, AUTOCOMPLETE, {"3689327": HOUSE})
        self._run(vendor)
        asked = [ref for kind, ref in vendor.calls if kind == "PropertyDetail:id"]
        self.assertEqual(asked, ["3689327"])
        self.assertNotIn("226913595", asked)

    def test_a_failed_search_keeps_the_parcel_we_have(self):
        """Wrong data beats no data: the page still renders."""
        vendor = Vendor(TRACT, autocomplete=None)
        result = self._run(vendor)
        self.assertEqual(result["data"]["id"], 226913595)

    def test_a_candidate_that_is_no_better_is_not_substituted(self):
        vendor = Vendor(TRACT, AUTOCOMPLETE, {"3689327": TRACT})
        result = self._run(vendor)
        self.assertEqual(result["data"]["id"], 226913595)

    def test_a_candidate_that_404s_is_not_substituted(self):
        vendor = Vendor(TRACT, AUTOCOMPLETE, {})
        result = self._run(vendor)
        self.assertEqual(result["data"]["id"], 226913595)

    def test_the_by_id_fetch_does_not_search_again(self):
        """It is the repair. Letting it recurse would loop."""
        vendor = Vendor(TRACT, AUTOCOMPLETE, {"3689327": TRACT})
        self._run(vendor)
        self.assertEqual(vendor.count("AutoComplete"), 1)


class TheLedgerTests(TestCase):
    """The repair spends real money; the count has to stay honest."""

    def _run(self, vendor):
        with patch("sales_app.views.config", return_value="test-key"), patch(
            "sales_app.views.requests.post", side_effect=vendor
        ):
            return fetch_property_detail_api(build_user())

    def test_the_second_detail_call_is_recorded_as_propertydetail(self):
        """completeness/budget.py counts endpoint="PropertyDetail" to decide
        what a backfill may spend. A by-id call the portal made and did not
        record would leave the month under-counted."""
        self._run(Vendor(TRACT, AUTOCOMPLETE, {"3689327": HOUSE}))
        self.assertEqual(
            ApiCallLedger.objects.filter(endpoint="PropertyDetail").count(), 2
        )

    def test_autocomplete_is_recorded_under_its_own_endpoint(self):
        """Not as PropertyDetail. Folding a different endpoint into that name
        would silently shrink the backfill's budget."""
        self._run(Vendor(TRACT, AUTOCOMPLETE, {"3689327": HOUSE}))
        self.assertEqual(
            ApiCallLedger.objects.filter(endpoint="AutoComplete").count(), 1
        )

    def test_a_failed_search_is_still_recorded(self):
        self._run(Vendor(TRACT, autocomplete=None))
        row = ApiCallLedger.objects.get(endpoint="AutoComplete")
        self.assertEqual(row.outcome, "error")

    def test_an_untouched_good_parcel_records_exactly_one_call(self):
        self._run(Vendor(HOUSE))
        self.assertEqual(ApiCallLedger.objects.count(), 1)
