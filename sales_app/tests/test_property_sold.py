"""EXSTNGIMPL-325 A2 -- do not quote a mortgage on a house the client sold.

Zaur's Bucket A test: CRM name in lastSale.sellerNames AND not in
ownerInfo.owner1/2 -> sold.

User 178465 sold 7218 S UKRAINE ST on 2026-06-16 for $772,000. The portal went
on showing $336,203 at 2.75% with $1,678.15/mo of savings, because the vendor
record still carries the Gallaghers' own $378,375 Freedom VA lien -- discharged
by the sale, indistinguishable from a live one in the panel.

The fixtures are the real vendor payloads for that address. The tract fixture
is here for a reason: it is the parcel detail-by-address returns, and the sold
test gives a confident WRONG answer on it. That is the whole of why A7 ships
first, and there is a test below that pins it.
"""

import json
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users
from sales_app.property_sold import (
    client_has_sold,
    person_is_named_in,
    sale_summary,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


HOUSE = _fixture("parcel_house_3689327.json")
TRACT = _fixture("parcel_tract_226913595.json")
STILL_OWNED = _fixture("property_detail_hit.json")


class TheNameMatchTests(SimpleTestCase):
    """Commas separate PEOPLE in this vendor's name fields, never name parts.

    Every owner and party name observed is "First [Middle] Last":
    'Tammy N Gallagher, David E Gallagher', 'QUINN A SAMPLE', 'D R Horton Inc'.
    """

    def test_a_middle_initial_does_not_hide_the_client(self):
        self.assertTrue(
            person_is_named_in("DAVID", "GALLAGHER", "Tammy N Gallagher, David E Gallagher")
        )

    def test_case_and_punctuation_do_not_matter(self):
        self.assertTrue(person_is_named_in("david", "o'brien", "DAVID P OBRIEN"))

    def test_a_suffix_does_not_hide_the_client(self):
        self.assertTrue(person_is_named_in("DAVID", "GALLAGHER", "David Gallagher Jr"))

    def test_two_strangers_are_not_assembled_into_our_client(self):
        """The reason the match is per person rather than across the whole
        string. A first name from one seller and a surname from another is not
        our client, and treating it as one would suppress a live mortgage."""
        self.assertFalse(
            person_is_named_in("DAVID", "GALLAGHER", "David Smith, Jane Gallagher")
        )

    def test_a_compound_surname_matches_however_it_is_split(self):
        self.assertTrue(
            person_is_named_in("CORTENIA", "JUSTBOURGEOIS", "Cortenia Just Bourgeois")
        )
        self.assertTrue(
            person_is_named_in("Cortenia", "Just Bourgeois", "CORTENIA JUSTBOURGEOIS")
        )

    def test_a_surname_inside_another_word_does_not_match(self):
        self.assertFalse(person_is_named_in("JOHN", "SMITH", "John Goldsmith"))

    def test_a_surname_alone_is_not_enough(self):
        self.assertFalse(person_is_named_in("", "GALLAGHER", "Tammy N Gallagher"))
        self.assertFalse(person_is_named_in("DAVID", "", "David Smith"))

    def test_nothing_matches_nothing(self):
        self.assertFalse(person_is_named_in("DAVID", "GALLAGHER", None))
        self.assertFalse(person_is_named_in("DAVID", "GALLAGHER", ""))


class TheSoldTestTests(SimpleTestCase):
    def test_the_client_who_sold_is_detected(self):
        self.assertTrue(client_has_sold(HOUSE["data"], "DAVID", "GALLAGHER"))

    def test_the_spouse_on_the_same_deed_is_detected(self):
        self.assertTrue(client_has_sold(HOUSE["data"], "TAMMY", "GALLAGHER"))

    def test_the_buyer_has_not_sold(self):
        self.assertFalse(client_has_sold(HOUSE["data"], "HEBA", "BANDAR"))

    def test_an_owner_on_their_own_record_has_not_sold(self):
        self.assertFalse(client_has_sold(STILL_OWNED["data"], "QUINN", "SAMPLE"))

    def test_a_seller_who_is_still_an_owner_has_not_sold(self):
        """A refinance or an interspousal transfer can leave a current owner
        named on the last sale. Both halves of the test are required."""
        parcel = {
            "lastSale": {"sellerNames": "David E Gallagher"},
            "ownerInfo": {"owner1FullName": "David E Gallagher"},
        }
        self.assertFalse(client_has_sold(parcel, "DAVID", "GALLAGHER"))

    def test_silence_is_not_evidence_of_a_sale(self):
        self.assertFalse(client_has_sold({}, "DAVID", "GALLAGHER"))
        self.assertFalse(client_has_sold(None, "DAVID", "GALLAGHER"))
        self.assertFalse(
            client_has_sold({"ownerInfo": {}}, "DAVID", "GALLAGHER")
        )

    def test_the_wrong_parcel_gives_a_confident_wrong_answer(self):
        """This is why A7 must run first, stated as a test rather than a
        comment. Detail-by-address returns the subdivision tract for this
        client's address; on it the sellers are "D R Horton Inc", so the sold
        test returns False for a sale that certainly happened."""
        self.assertFalse(client_has_sold(TRACT["data"], "DAVID", "GALLAGHER"))
        self.assertTrue(client_has_sold(HOUSE["data"], "DAVID", "GALLAGHER"))

    def test_the_sale_facts_are_reported(self):
        summary = sale_summary(HOUSE["data"])
        self.assertEqual(summary["sale_amount"], 772000)
        self.assertEqual(summary["buyers"], "Heba Bandar")
        self.assertIn("Gallagher", summary["sellers"])


@override_settings(SECURE_SSL_REDIRECT=False)
class ThePageTests(TestCase):
    """What a rep actually sees, rendered."""

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(
            user_id=178465, first_name="DAVID", last_name="GALLAGHER",
            address="7218 S UKRAINE ST", city="AURORA", state="CO",
            zip_code="80016",
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep325", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _render(self, payload):
        """Seed the stored record the page now reads.

        EXSTNGIMPL-47 moved property_detail_view off a per-view vendor call
        ("each rep click was billed") onto PropertyRecord + fetch_and_store.
        This used to patch fetch_property_detail_api, which the view no longer
        calls -- so the patch became inert and the page rendered from an empty
        store. The A2 wiring itself is untouched; the view still computes
        property_sold from client_has_sold.
        """
        from django.utils import timezone

        from sales_app.models import PropertyRecord

        PropertyRecord.objects.update_or_create(
            user_id=self.user.user_id,
            defaults={
                "address_used": f"{self.user.address}, {self.user.city} "
                                f"{self.user.state} {self.user.zip_code}",
                "outcome": PropertyRecord.Outcome.HIT,
                "payload": payload,
                "name_confirmed": True,
                "fetched_at": timezone.now(),
            },
        )
        response = self.client.get(f"/property-detail/{self.user.user_id}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.content.decode()

    def test_a_sold_property_reports_the_sale(self):
        html = self._render(HOUSE)
        self.assertIn("Property sold", html)
        self.assertIn("Heba Bandar", html)

    def test_a_sold_property_shows_no_mortgage_balance(self):
        """The figure a rep would otherwise read off and quote."""
        html = self._render(HOUSE)
        self.assertNotIn("Open Mortgage Balance", html)
        self.assertNotIn("Additional Mortgage Details", html)

    def test_a_sold_property_still_shows_the_property_facts(self):
        """Suppress the mortgage, not the page. Estimated value and property
        type remain true and are what the rep uses to close the record out."""
        html = self._render(HOUSE)
        self.assertIn("Estimated Value", html)
        self.assertIn("Property Type", html)

    def test_a_property_the_client_still_owns_is_untouched(self):
        html = self._render(STILL_OWNED)
        self.assertIn("Open Mortgage Balance", html)
        self.assertIn("Additional Mortgage Details", html)
        self.assertNotIn("Property sold", html)
