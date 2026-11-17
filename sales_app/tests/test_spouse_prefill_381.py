"""EXSTNGIMPL-381: the Add spouse dialog opens pre-filled.

First name from the Spouse Name on file (else the co-owner on title), last
name from the co-owner on title, phone and email from the client's own -- each
blank when its source has nothing. The soft-pull page pulls the title record
itself when there is none, as the profile does. Email is also required now, because the spouse's soft pull refuses to
run without one.
Plus the ticket's watch-out: pre-filling the client's phone must not make the
client come back as "we may already hold this person".

Tested on the three cases the ticket names: spouse name and title search both
present, no title search, and a title that lists only one owner.

Run this module on its own -- see test_add_spouse_356 for why.
"""

import copy
import html
import json
import re
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse

from sales_app import title_spouse
from sales_app.models import Household, HouseholdMember, PropertyRecord, Users
from sales_app.tests.test_add_spouse_356 import AddSpouseBase, make_fin, make_user

FIXTURES = Path(__file__).parent / "fixtures"
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))
SOLE_OWNER = json.loads(
    (FIXTURES / "property_detail_no_mortgage.json").read_text(encoding="utf-8")
)


def title_payload(owner1=("QUINN", "SAMPLE"), owner2=("RILEY", "SAMPLE"), **owner_info):
    """The recorded hit with its owner block replaced. owner2=None: sole owner."""
    payload = copy.deepcopy(HIT)
    info = payload["data"]["ownerInfo"]
    for prefix, owner in (("owner1", owner1), ("owner2", owner2)):
        first, last = owner if owner else (None, None)
        info[f"{prefix}FirstName"] = first
        info[f"{prefix}LastName"] = last
        info[f"{prefix}FullName"] = f"{first} {last}" if owner else None
    info.update(owner_info)
    return payload


def household(payload, first="QUINN", last="SAMPLE"):
    return title_spouse.read_title_household(payload.get("data"), first, last)


class TestWhoTheTitleNames(SimpleTestCase):
    def test_the_other_owner_on_the_recorded_hit_is_the_spouse(self):
        result = household(HIT)
        self.assertTrue(result.client_on_title)
        self.assertEqual(result.spouse, title_spouse.TitleSpouse("RILEY", "SAMPLE"))

    def test_the_client_can_be_either_owner(self):
        result = household(HIT, first="RILEY", last="SAMPLE")
        self.assertEqual(result.spouse, title_spouse.TitleSpouse("QUINN", "SAMPLE"))

    def test_a_different_surname_comes_through_as_recorded(self):
        result = household(title_payload(owner2=("RILEY", "MORENO")))
        self.assertEqual(result.spouse.last_name, "MORENO")

    def test_a_sole_owner_has_no_spouse_on_title(self):
        result = household(SOLE_OWNER)
        self.assertTrue(result.client_on_title)
        self.assertIsNone(result.spouse)

    def test_a_title_the_client_is_not_on_says_nothing(self):
        # Someone else's household: their co-owner is not this client's spouse.
        self.assertEqual(
            household(HIT, first="MORGAN", last="EXAMPLE"), title_spouse.NOT_ON_TITLE
        )

    def test_no_owner_block_says_nothing(self):
        self.assertEqual(
            title_spouse.read_title_household({}, "QUINN", "SAMPLE"),
            title_spouse.NOT_ON_TITLE,
        )
        self.assertEqual(
            title_spouse.read_title_household(None, "QUINN", "SAMPLE"),
            title_spouse.NOT_ON_TITLE,
        )

    def test_a_company_or_trust_co_owner_is_not_a_spouse(self):
        self.assertIsNone(household(title_payload(owner2Type="Company")).spouse)
        self.assertIsNone(
            household(title_payload(companyName="SAMPLE FAMILY TRUST")).spouse
        )

    def test_a_missing_first_or_last_name_is_not_guessed_from_the_full_name(self):
        payload = title_payload()
        payload["data"]["ownerInfo"]["owner2LastName"] = None
        self.assertIsNone(household(payload).spouse)

    def test_two_owners_who_both_read_as_the_client_are_not_a_spouse(self):
        # A JR and SR: the suffix is ignored, so neither is distinguishable.
        payload = title_payload(owner2=("QUINN", "SAMPLE"))
        payload["data"]["ownerInfo"]["owner2FullName"] = "QUINN SAMPLE JR"
        self.assertIsNone(household(payload).spouse)


class TestStoredSpouseFirstName(SimpleTestCase):
    def first(self, value, surnames=("JOHNSON",)):
        return title_spouse.stored_spouse_first_name(
            value, client_first_name="JAMES", surnames=surnames
        )

    def test_a_first_name_is_used_as_stored(self):
        self.assertEqual(self.first("Rebecca"), "Rebecca")

    def test_a_known_surname_is_dropped(self):
        self.assertEqual(self.first("REBECCA JOHNSON"), "REBECCA")
        self.assertEqual(
            self.first("REBECCA MORENO", surnames=("JOHNSON", "MORENO")), "REBECCA"
        )

    def test_a_two_word_first_name_is_kept(self):
        self.assertEqual(self.first("MARY ANN"), "MARY ANN")

    def test_several_people_in_one_value_give_nothing(self):
        for value in (
            "REBECCA & JAMES",
            "PORFIRIO/TUBENS",
            "Rebecca and James",
            "REBECCA, JAMES",
        ):
            with self.subTest(value=value):
                self.assertEqual(self.first(value), "")

    def test_the_clients_own_first_name_gives_nothing(self):
        # 1,710 production files carry it; it names nobody.
        self.assertEqual(self.first("James"), "")
        self.assertEqual(self.first("JAMES JOHNSON"), "")

    def test_blank_gives_nothing(self):
        self.assertEqual(self.first(None), "")
        self.assertEqual(self.first("   "), "")


class SpousePrefillPageBase(AddSpouseBase):
    """The primary is JAMES JOHNSON at +19195550100 (AddSpouseBase)."""

    def deed(self, payload, outcome=PropertyRecord.Outcome.HIT):
        PropertyRecord.objects.create(
            user_id=self.primary.user_id,
            address_used="14 COPPER LOOP, SANFORD NC 27332",
            outcome=outcome,
            payload=payload,
        )

    def spouse_title(self, owner2=("REBECCA", "JOHNSON")):
        self.deed(title_payload(owner1=("JAMES", "JOHNSON"), owner2=owner2))

    def prefill(self):
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        self.assertEqual(response.status_code, 200)
        button = re.search(
            r'<button id="addSpouseBtn"[^>]*>', response.content.decode()
        )
        self.assertIsNotNone(button, "Add spouse button not rendered")
        attrs = dict(re.findall(r'data-prefill-([a-z-]+)="([^"]*)"', button.group(0)))
        return {key: html.unescape(value) for key, value in attrs.items()}


class TestTheDialogOpensPrefilled(SpousePrefillPageBase):
    def setUp(self):
        super().setUp()
        Users.objects.filter(pk=self.primary.pk).update(
            email="james.johnson@example.com"
        )

    def test_spouse_name_and_title_search_both_present(self):
        self.primary_fin.wife_husband_names = "REBECCA"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.spouse_title(owner2=("REBECCA", "MORENO"))

        self.assertEqual(
            self.prefill(),
            {
                "first-name": "REBECCA",
                "last-name": "MORENO",
                "phone": "+1 (919) 555-0100",
                "email": "james.johnson@example.com",
            },
        )

    def test_no_title_search_leaves_only_the_last_name_blank(self):
        self.primary_fin.wife_husband_names = "REBECCA"
        self.primary_fin.save(update_fields=["wife_husband_names"])

        self.assertEqual(
            self.prefill(),
            {
                "first-name": "REBECCA",
                "last-name": "",
                "phone": "+1 (919) 555-0100",
                "email": "james.johnson@example.com",
            },
        )

    def test_a_title_with_only_one_owner_leaves_the_last_name_blank(self):
        self.primary_fin.wife_husband_names = "REBECCA"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.deed(title_payload(owner1=("JAMES", "JOHNSON"), owner2=None))

        self.assertEqual(self.prefill()["last-name"], "")

    def test_a_failed_or_empty_title_search_fills_nothing(self):
        self.deed(None, outcome=PropertyRecord.Outcome.ERROR)
        self.assertEqual(self.prefill()["last-name"], "")

    def test_a_title_the_client_is_not_on_fills_nothing(self):
        # A sold house: the owners are the buyers, not this household.
        self.deed(title_payload(owner1=("HEBA", "BANDAR"), owner2=("SAMI", "BANDAR")))
        self.assertEqual(self.prefill()["last-name"], "")

    def test_a_scrambled_initial_only_owner_gives_no_last_name(self):
        # User 2160: owner 2 is first 'J', last 'Diana' -- the spouse's first
        # name in the last-name field. The dialog must not open as Diana Diana.
        self.primary_fin.wife_husband_names = "REBECCA"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.deed(title_payload(owner1=("JAMES", "JOHNSON"), owner2=("J", "REBECCA")))
        prefill = self.prefill()
        self.assertEqual((prefill["first-name"], prefill["last-name"]), ("REBECCA", ""))

    def test_no_stored_spouse_name_takes_the_first_name_from_the_title(self):
        self.spouse_title()
        prefill = self.prefill()
        self.assertEqual(
            (prefill["first-name"], prefill["last-name"]), ("REBECCA", "JOHNSON")
        )

    def test_a_stored_spouse_name_outranks_the_title(self):
        # The file is what a rep may have corrected by hand (EXSTNGIMPL-395).
        self.primary_fin.wife_husband_names = "BECKY"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.spouse_title()
        self.assertEqual(self.prefill()["first-name"], "BECKY")

    def test_several_people_in_the_stored_name_fall_back_to_the_title(self):
        self.primary_fin.wife_husband_names = "REBECCA & JAMES"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.spouse_title(owner2=("REBECCA ANN", "MORENO"))
        prefill = self.prefill()
        self.assertEqual(
            (prefill["first-name"], prefill["last-name"]), ("REBECCA", "MORENO")
        )

    def test_an_initial_only_title_owner_gives_neither_name(self):
        self.spouse_title(owner2=("J", "REBECCA"))
        prefill = self.prefill()
        self.assertEqual((prefill["first-name"], prefill["last-name"]), ("", ""))

    def test_a_co_owner_with_the_clients_first_name_is_not_the_first_name(self):
        # NICKOLA LAMPLEY and NICKOLA CURRY on one deed: the client again.
        self.spouse_title(owner2=("JAMES", "CURRY"))
        self.assertEqual(self.prefill()["first-name"], "")

    def test_the_clients_own_name_in_the_spouse_field_is_not_offered(self):
        self.primary_fin.wife_husband_names = "JAMES"
        self.primary_fin.save(update_fields=["wife_husband_names"])
        self.assertEqual(self.prefill()["first-name"], "")

    def test_no_usable_phone_leaves_the_phone_blank(self):
        for stored in (None, "", "555-01"):
            with self.subTest(stored=stored):
                Users.objects.filter(pk=self.primary.pk).update(phone_number=stored)
                self.assertEqual(self.prefill()["phone"], "")

    def test_no_usable_email_leaves_the_email_blank(self):
        for stored in (None, "", "   ", "not-an-email"):
            with self.subTest(stored=stored):
                Users.objects.filter(pk=self.primary.pk).update(email=stored)
                self.assertEqual(self.prefill()["email"], "")

    def test_every_field_stays_editable(self):
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        body = response.content.decode()
        for field in (
            "spouseFirstName",
            "spouseLastName",
            "spousePhone",
            "spouseEmail",
        ):
            tag = re.search(rf'<input[^>]*id="{field}"[^>]*>', body).group(0)
            self.assertNotIn("readonly", tag)
            self.assertNotIn("disabled", tag)


STORE = "sales_app.completeness.store.fetch_and_store"


class TestTheSoftPullPagePullsTheTitle(SpousePrefillPageBase):
    """A rep who opens soft pull before the profile still gets the title names."""

    @patch(STORE)
    def test_no_title_record_is_pulled_and_the_dialog_opens_on_it(self, fetch):
        fetch.side_effect = lambda user, caller: self.spouse_title(
            owner2=("REBECCA", "MORENO")
        )
        prefill = self.prefill()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["caller"], "page_view")
        self.assertEqual(
            (prefill["first-name"], prefill["last-name"]), ("REBECCA", "MORENO")
        )

    @patch(STORE)
    def test_a_stored_title_record_is_not_pulled_again(self, fetch):
        self.spouse_title()
        self.prefill()
        fetch.assert_not_called()

    @patch(STORE, side_effect=RuntimeError("vendor down"))
    def test_a_failed_pull_still_renders_the_page(self, _fetch):
        self.assertEqual(self.prefill()["last-name"], "")


class TestTheSharedPhoneDoesNotMatchTheClient(AddSpouseBase):
    """The watch-out: the pre-filled phone IS the client's phone."""

    def test_searching_with_the_clients_own_phone_does_not_offer_the_client(self):
        response = self.post(
            action="search",
            first_name="REBECCA",
            last_name="JOHNSON",
            phone="+1 (919) 555-0100",
        )
        self.assertEqual(response.status_code, 200)
        offered = [c["user_id"] for c in response.json()["candidates"]]
        self.assertNotIn(self.primary.user_id, offered)
        self.assertEqual(offered, [])

    def test_one_confirm_creates_the_spouse_with_the_shared_phone(self):
        # Nothing to review, so the create the dialog's single click sends
        # goes straight through.
        response = self.post(
            action="create",
            first_name="REBECCA",
            last_name="JOHNSON",
            phone="+1 (919) 555-0100",
        )
        self.assertEqual(response.status_code, 200, response.json())
        spouse = Users.objects.get(pk=response.json()["spouse_user_id"])
        self.assertEqual(spouse.phone_number, "+19195550100")

    def test_someone_else_sharing_the_phone_is_still_offered(self):
        # Excluding the client must not blind the search: a spouse we already
        # hold under the same number is exactly who it is there to find.
        existing = make_user("REBECCA", "JOHNSON", address="9 ELSEWHERE RD")
        make_fin(existing)
        response = self.post(
            action="search",
            first_name="REBECCA",
            last_name="JOHNSON",
            phone="+1 (919) 555-0100",
        )
        offered = [c["user_id"] for c in response.json()["candidates"]]
        self.assertEqual(offered, [existing.user_id])


class TestEmailIsRequired(AddSpouseBase):
    """The spouse's soft pull refuses to run without an email."""

    def setUp(self):
        super().setUp()
        Users.objects.filter(pk=self.primary.pk).update(
            email="james.johnson@example.com"
        )
        self.primary.refresh_from_db()

    def test_a_missing_email_is_refused_before_anything_is_saved(self):
        for action in ("search", "create"):
            with self.subTest(action=action):
                response = self.post(action=action, email="")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["field"], "email")
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 0)

    def test_a_malformed_email_is_refused(self):
        response = self.post(action="create", email="rebecca@")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["field"], "email")

    def test_the_created_spouse_carries_the_email(self):
        response = self.post(action="create", email="  rebecca.j@example.com ")
        self.assertEqual(response.status_code, 200, response.json())
        spouse = Users.objects.get(pk=response.json()["spouse_user_id"])
        self.assertEqual(spouse.email, "rebecca.j@example.com")

    def test_the_clients_own_email_is_allowed_on_the_spouse(self):
        # What the dialog pre-fills: a couple commonly shares one.
        response = self.post(action="create", email="JAMES.JOHNSON@example.com")
        self.assertEqual(response.status_code, 200, response.json())
        spouse = Users.objects.get(pk=response.json()["spouse_user_id"])
        self.assertEqual(spouse.email, "JAMES.JOHNSON@example.com")

    def test_another_clients_email_is_refused(self):
        # One email per client (EXSTNGIMPL-143); the only exception is the primary's.
        make_user(
            "PAT",
            "STRANGER",
            address="9 ELSEWHERE RD",
            phone_number="+13365550123",
            email="pat@example.com",
        )
        response = self.post(action="create", email="Pat@Example.com")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["field"], "email")
        self.assertFalse(Users.objects.filter(first_name="REBECCA").exists())


class TestLinkingFillsABlankEmail(AddSpouseBase):
    """A linked client with no email takes the dialog's, so they can be pulled."""

    def setUp(self):
        super().setUp()
        Users.objects.filter(pk=self.primary.pk).update(
            email="james.johnson@example.com"
        )
        self.primary.refresh_from_db()
        self.existing = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(self.existing)

    def link(self, email):
        return self.post(action="link", link_user_id=self.existing.user_id, email=email)

    def test_a_blank_email_is_filled(self):
        for blank in (None, "", "   "):
            with self.subTest(blank=blank):
                Household.objects.all().delete()  # each pass links afresh
                Users.objects.filter(pk=self.existing.pk).update(email=blank)
                response = self.link("rebecca.j@example.com")
                self.assertEqual(response.status_code, 200, response.json())
                self.assertTrue(response.json()["email_filled"])
                self.existing.refresh_from_db()
                self.assertEqual(self.existing.email, "rebecca.j@example.com")

    def test_the_clients_shared_email_fills_it_too(self):
        # What the dialog pre-fills.
        response = self.link("james.johnson@example.com")
        self.assertEqual(response.status_code, 200, response.json())
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.email, "james.johnson@example.com")

    def test_an_email_they_already_have_is_never_overwritten(self):
        Users.objects.filter(pk=self.existing.pk).update(email="own@example.com")
        response = self.link("rebecca.j@example.com")
        self.assertEqual(response.status_code, 200, response.json())
        self.assertFalse(response.json()["email_filled"])
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.email, "own@example.com")

    def test_another_clients_email_is_refused_and_nothing_is_linked(self):
        make_user(
            "PAT",
            "STRANGER",
            address="9 ELSEWHERE RD",
            phone_number="+13365550123",
            email="pat@example.com",
        )
        response = self.link("pat@example.com")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["field"], "email")
        self.existing.refresh_from_db()
        self.assertIsNone(self.existing.email)
        self.assertFalse(
            HouseholdMember.objects.filter(user_id=self.existing.user_id).exists()
        )
