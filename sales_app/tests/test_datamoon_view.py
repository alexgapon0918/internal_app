"""The DataMoon enrichment button on the client detail page.

One endpoint, one client, one vendor call, on demand. What matters here is
what the endpoint REFUSES to do:

* it will not return a household member's data as if it were the client's
  (the Lawson case, end-to-end)
* it will not put ECOA-sensitive fields in a response body
* it will not call the vendor at all when there is no phone on file or the
  daily cap is spent

Users is managed=False, so these rows exist only because keepdb=True runs
against isa_test_db where the table is already present. No test here touches
the vendor -- the transport is patched at the client boundary.
"""

import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users
from sales_app.utils.datamoon.errors import DataMoonQuotaError

# Trimmed copies of the real 2026-09-28 responses.
WIKLE_PAYLOAD = {
    "success": True,
    "data": {
        "identities": [
            {
                "firstName": "Dawn",
                "lastName": "Wikle",
                "data": {
                    "homeValue": 281200,
                    "veteranHh": 0,
                    "creditMidpoints": 675,
                    "gender": "Female",
                    "maritalStatus": "Single",
                    "age": 63,
                },
                "phones": [{"phone": "2298544348", "dnc": 1}],
            }
        ]
    },
}

# uid 371797 is VICTORIA Lawson; the vendor returns RONALD Lawson at the same
# address. Real result, not a hypothetical.
LAWSON_PAYLOAD = {
    "success": True,
    "data": {
        "identities": [
            {
                "firstName": "Ronald",
                "lastName": "Lawson",
                "data": {"homeValue": 725800, "creditMidpoints": 775, "veteranHh": 1},
                "phones": [],
            }
        ]
    },
}

EMPTY_PAYLOAD = {"success": True, "data": {"identities": []}}


@override_settings(SECURE_SSL_REDIRECT=False)
class EnrichEndpointTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="dm-rep", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patch.start()
        self.addCleanup(patch.stop)

    def _client_row(self, user_id, first, last, phone="+12298544348"):
        Users.objects.create(
            user_id=user_id,
            first_name=first,
            last_name=last,
            phone_number=phone,
            email=f"{first}.{last}@example.com".lower(),
            address="106 SHERRY LN",
            city="NASHVILLE",
            state="GA",
            zip_code=31639,
        )

    def _post(self, user_id):
        return self.client.post(reverse("datamoon_enrich", args=(user_id,)))

    def test_a_matching_identity_returns_the_allowlisted_fields(self):
        self._client_row(900001, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=WIKLE_PAYLOAD,
        ):
            response = self._post(900001)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertTrue(body["matched"])
        self.assertEqual(body["fields"]["homeValue"], 281200)
        self.assertEqual(body["dnc"], ["2298544348"])

    def test_the_response_carries_display_ready_rows(self):
        """Labels live on the server, not in the template.

        templates/ is policed by test_print_copy for hardcoded program words,
        and 'Veteran in household' is one. The label is rep-facing data rather
        than client copy, but the guard is right that a template is the wrong
        home for it -- so the server sends label and value together and the
        page just renders them.
        """
        self._client_row(900008, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=WIKLE_PAYLOAD,
        ):
            response = self._post(900008)
        rows = json.loads(response.content)["rows"]
        by_label = {r["label"]: r["value"] for r in rows}
        self.assertEqual(by_label["Est. home value"], 281200)
        # Rendered on the server so the template needs no boolean branch.
        self.assertEqual(by_label["Veteran in household"], "No")

    def test_every_returned_field_has_a_label(self):
        self._client_row(900009, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=WIKLE_PAYLOAD,
        ):
            response = self._post(900009)
        body = json.loads(response.content)
        self.assertEqual(len(body["rows"]), len(body["fields"]))
        self.assertTrue(all(r["label"] for r in body["rows"]))

    def test_a_household_member_is_not_returned_as_the_client(self):
        """The whole point of the identity guard. A rep must not see Ronald's
        credit and veteran status on Victoria's page."""
        self._client_row(900002, "Victoria", "Lawson")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=LAWSON_PAYLOAD,
        ):
            response = self._post(900002)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertFalse(body["matched"])
        self.assertNotIn("fields", body)
        self.assertNotIn("725800", response.content.decode())

    def test_ecoa_sensitive_fields_never_reach_the_response(self):
        self._client_row(900003, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=WIKLE_PAYLOAD,
        ):
            response = self._post(900003)
        text = response.content.decode()
        for banned in ("gender", "maritalStatus", "Female", "Single"):
            self.assertNotIn(banned, text)

    def test_no_match_at_all_is_reported_plainly(self):
        self._client_row(900004, "TIFFANY", "DICKSON")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=EMPTY_PAYLOAD,
        ):
            response = self._post(900004)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(json.loads(response.content)["matched"])

    def test_a_client_with_no_phone_is_not_looked_up(self):
        """No phone means the call could only miss, and a miss may still be
        billed -- the vendor has not told us."""
        self._client_row(900005, "NOPHONE", "CLIENT", phone="")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone"
        ) as lookup:
            response = self._post(900005)
            lookup.assert_not_called()
        self.assertEqual(response.status_code, 400)

    def test_the_daily_cap_is_reported_as_429_not_as_no_data(self):
        """A rep who sees 'no data found' when we simply never called would
        draw a false conclusion about the client."""
        self._client_row(900006, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            side_effect=DataMoonQuotaError("cap spent"),
        ):
            response = self._post(900006)
        self.assertEqual(response.status_code, 429)

    def test_an_unknown_client_is_404_not_a_vendor_call(self):
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone"
        ) as lookup:
            response = self._post(999999)
            lookup.assert_not_called()
        self.assertEqual(response.status_code, 404)

    def test_get_is_rejected(self):
        self._client_row(900007, "DAWN", "WIKLE")
        response = self.client.get(reverse("datamoon_enrich", args=(900007,)))
        self.assertEqual(response.status_code, 405)


@override_settings(SECURE_SSL_REDIRECT=False)
class ButtonOnClientDetailTests(TestCase):
    """The button has to be on the page a rep actually opens, not merely
    routable. Asserting the URL appears in the rendered client detail page is
    what proves that."""

    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="dm-button-rep", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patch.start()
        self.addCleanup(patch.stop)

        # Opening a profile pulls the title record from the paid vendor.
        pull_patch = mock.patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

    def test_the_enrich_button_renders_on_the_client_detail_page(self):
        from sales_app.tests.test_household_linking import make_client

        make_client(900101, "Dawn", "Wikle", "106 SHERRY LN", 31639, "")
        response = self.client.get(reverse("user_detail", args=(900101,)))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            reverse("datamoon_enrich", args=(900101,)), response.content.decode()
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class AnonymousAccessTests(TestCase):
    databases = ["default", "for_auth"]

    def test_an_anonymous_request_cannot_reach_the_vendor(self):
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone"
        ) as lookup:
            response = self.client.post(reverse("datamoon_enrich", args=(900001,)))
            lookup.assert_not_called()
        self.assertIn(response.status_code, (302, 403))
