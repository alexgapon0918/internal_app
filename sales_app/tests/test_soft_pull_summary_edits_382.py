"""EXSTNGIMPL-382: the soft pull summary panel's edits, through the endpoints.

George asked for the left-hand panel on the Update Soft Pull screen to be
editable in place. These hold the ticket's acceptance criteria against the
real save and preview endpoints:

- an edit saves to the client record and is what the page shows on reload;
- invalid input is refused with a message naming the field, and nothing in
  the save is written;
- in a household, an edit lands on the person whose page it is and is never
  copied to the spouse;
- every edit is logged with who made it;
- a benefit card can be typed over and reset, and the preview shows an
  override without storing it.
"""

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.completeness import spouse_sync
from sales_app.models import (
    ClientFieldEdit,
    FieldProvenance,
    FinancialStatus,
    Household,
    HouseholdMember,
    SoftPullBenefitOverride,
    SoftPullEntry,
    Users,
)


@override_settings(SECURE_SSL_REDIRECT=False)
class SummaryEditsBase(TestCase):
    databases = ["default", "for_auth"]
    UID = 938201
    PARTNER_UID = 938202
    OTHER_UID = 938203
    REP = "rep382"

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID,
            first_name="Pat",
            last_name="Summary",
            email="pat382@example.com",
            phone_number="+19195550142",
            birth_date="196804",
            fico=700,
            address="1 Panel St",
            zip_code="27601",
            city="Raleigh",
            state="NC",
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            wife_husband_names="Old Spouse",
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username=self.REP, password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

    def save(self, **body):
        return self.client.post(
            f"/user/{self.UID}/soft_pull/save/", body, content_type="application/json"
        ).json()

    def preview(self, **body):
        return self.client.post(
            f"/user/{self.UID}/soft_pull/preview-benefits/",
            body,
            content_type="application/json",
        ).json()

    def reload_user(self):
        return Users.objects.get(pk=self.UID)

    def edits(self):
        return list(ClientFieldEdit.objects.filter(user_id=self.UID).order_by("id"))


class AnEditIsSaved(SummaryEditsBase):
    def test_the_fields_save_to_the_client_record(self):
        body = self.save(
            user_details={
                "first_name": "Patricia",
                "email": "patricia@example.com",
                "phone_number": "(919) 555-0177",
                "birth_date": "05/1970",
                "fico": "742",
                "address": "9 New Rd",
                "city": "Durham",
                "state": "nc",
                "zip_code": "27701",
            }
        )
        self.assertTrue(body["success"], body)
        user = self.reload_user()
        self.assertEqual(user.first_name, "Patricia")
        self.assertEqual(user.email, "patricia@example.com")
        self.assertEqual(user.phone_number, "+19195550177")
        self.assertEqual(user.birth_date, "197005")
        self.assertEqual(user.fico, 742)
        self.assertEqual(
            (user.address, user.city, user.state, user.zip_code),
            ("9 New Rd", "Durham", "NC", "27701"),
        )

    def test_the_reply_carries_the_stored_values_for_the_panel(self):
        body = self.save(user_details={"phone_number": "919-555-0177"})
        self.assertEqual(body["user_details"]["inputs"]["phone_number"], "+19195550177")
        self.assertEqual(body["user_details"]["displays"]["name"], "Pat Summary")

    def test_a_reload_shows_the_saved_value(self):
        self.save(user_details={"city": "Durham", "spouse_name": "Rebecca"})
        response = self.client.get(reverse("soft_pull_view", args=[self.UID]))
        self.assertContains(response, 'data-original="Durham"')
        self.assertContains(response, 'data-original="Rebecca"')

    def test_spouse_name_is_kept_from_the_next_title_sync(self):
        self.save(user_details={"spouse_name": "Rebecca"})
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.wife_husband_names, "Rebecca")
        row = FieldProvenance.objects.get(
            user_id=self.UID, field_key=spouse_sync.FIELD_KEY
        )
        self.assertEqual(row.note, spouse_sync.REP_NOTE)


class BadInputIsRefused(SummaryEditsBase):
    def test_a_bad_value_names_its_field_and_writes_nothing(self):
        body = self.save(user_details={"city": "Durham", "fico": "abc"})
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "fico")
        self.assertTrue(body["message"])
        self.assertEqual(self.reload_user().city, "Raleigh")
        self.assertEqual(self.edits(), [])

    def test_a_refused_field_rolls_back_the_rest_of_the_save(self):
        row = {
            "account_name": "TEST CU",
            "balance_amount": 1000,
            "payment_amount": 50,
            "category": "installment",
            "flag_for_including": True,
            "source": "manual",
            "client_token": None,
        }
        body = self.save(new_entries=[row], user_details={"birth_date": "1970-05"})
        self.assertFalse(body["success"])
        self.assertFalse(SoftPullEntry.objects.filter(user_id=self.UID).exists())

    def test_a_duplicate_email_is_refused_on_the_email_field(self):
        Users.objects.create(
            user_id=self.OTHER_UID,
            first_name="Other",
            last_name="Client",
            email="taken382@example.com",
        )
        body = self.save(user_details={"email": "taken382@example.com"})
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "email")
        self.assertEqual(self.reload_user().email, "pat382@example.com")

    def test_a_name_cannot_be_blanked(self):
        body = self.save(user_details={"last_name": ""})
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "last_name")


class HouseholdBase(SummaryEditsBase):
    """Pat and Rebecca, linked as a household."""

    def setUp(self):
        super().setUp()
        self.partner = Users.objects.create(
            user_id=self.PARTNER_UID,
            first_name="Rebecca",
            last_name="Summary",
            email="rebecca382@example.com",
            fico=690,
            address="1 Panel St",
            zip_code="27601",
            city="Raleigh",
            state="NC",
        )
        self.partner_fs = FinancialStatus.objects.create(
            user=self.partner,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            wife_husband_names="Pat",
        )
        self.household = household = Household.objects.create()
        for user_id, role in (
            (self.UID, HouseholdMember.Role.PRIMARY),
            (self.PARTNER_UID, HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.MANUAL,
            )


class HouseholdEditsStayOnTheirPerson(HouseholdBase):
    def test_edits_are_not_copied_to_the_spouse(self):
        """Personal fields stay on their person. The address is the
        household's since the household-dominant design (2026-10-21), so it
        is the one edit here that reaches the spouse -- logged on the spouse's
        file as a household sync, not as the rep's own edit."""
        body = self.save(
            user_details={
                "address": "9 New Rd",
                "fico": "760",
                "spouse_name": "Becky",
                "email": "pat.new382@example.com",
            }
        )
        self.assertTrue(body["success"], body)
        self.assertEqual(self.reload_user().address, "9 New Rd")
        partner = Users.objects.get(pk=self.PARTNER_UID)
        self.assertEqual(partner.address, "9 New Rd")
        self.assertEqual(partner.fico, 690)
        self.assertEqual(partner.email, "rebecca382@example.com")
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.wife_husband_names, "Pat")
        self.assertEqual(
            list(
                ClientFieldEdit.objects.filter(user_id=self.PARTNER_UID).values_list(
                    "field_key", "screen"
                )
            ),
            [("address", "household_sync")],
        )


class EveryEditIsLogged(SummaryEditsBase):
    def test_a_change_records_who_and_what(self):
        self.save(user_details={"city": "Durham", "birth_date": "05/1970"})
        logged = {e.field_key: e for e in self.edits()}
        self.assertEqual(set(logged), {"city", "birth_date"})
        self.assertEqual(
            (logged["city"].old_value, logged["city"].new_value), ("Raleigh", "Durham")
        )
        self.assertEqual(
            (logged["birth_date"].old_value, logged["birth_date"].new_value),
            ("04/1968", "05/1970"),
        )
        for edit in logged.values():
            self.assertEqual(edit.edited_by, self.REP)
            self.assertEqual(edit.screen, "soft_pull")

    def test_an_unchanged_value_is_not_an_edit(self):
        self.save(user_details={"city": "Raleigh", "spouse_name": "Old Spouse"})
        self.assertEqual(self.edits(), [])

    def test_affordability_changes_are_logged_too(self):
        self.save(affordability={"property_taxes": 4200})
        logged = [e for e in self.edits() if e.field_key == "property_taxes"]
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0].old_value, "")
        self.assertTrue(logged[0].new_value.startswith("4200"), logged[0].new_value)
        self.assertEqual(logged[0].financial_status_id, self.fs.pk)


class BenefitOverrides(SummaryEditsBase):
    def test_a_rep_can_type_over_a_card_and_reset_it(self):
        body = self.save(benefit_overrides={"payment_reduction": "700"})
        self.assertTrue(body["success"], body)
        override = SoftPullBenefitOverride.objects.get(user_id=self.UID)
        self.assertEqual(
            (override.benefit_key, str(override.value), override.set_by),
            ("payment_reduction", "700.00", self.REP),
        )
        self.assertIn("$700", body["benefits_html"])
        self.assertIn("Manual", body["benefits_html"])

        body = self.save(benefit_overrides={"payment_reduction": None})
        self.assertTrue(body["success"], body)
        self.assertFalse(
            SoftPullBenefitOverride.objects.filter(user_id=self.UID).exists()
        )
        self.assertNotIn("Manual", body["benefits_html"])

        logged = [
            e
            for e in self.edits()
            if e.field_key == "benefit_override.payment_reduction"
        ]
        self.assertEqual(
            [(e.old_value, e.new_value) for e in logged],
            [("", "700.00"), ("700.00", "")],
        )

    def test_a_negative_benefit_is_refused(self):
        body = self.save(benefit_overrides={"tax_difference": "-50"})
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "tax_difference")
        self.assertFalse(
            SoftPullBenefitOverride.objects.filter(user_id=self.UID).exists()
        )

    def test_the_page_shows_a_saved_override(self):
        self.save(benefit_overrides={"rate_reduction": "1.10"})
        response = self.client.get(reverse("soft_pull_view", args=[self.UID]))
        self.assertContains(response, "1.100%")
        self.assertContains(response, "soft-pull-benefit-card--manual")


class ThePreviewStoresNothing(SummaryEditsBase):
    def test_pending_edits_show_but_are_not_saved(self):
        body = self.preview(
            user_details={"city": "Durham", "fico": "780"},
            benefit_overrides={"payment_reduction": "650"},
        )
        self.assertTrue(body["success"], body)
        self.assertIn("$650", body["benefits_html"])
        self.assertIn("Manual", body["benefits_html"])
        user = self.reload_user()
        self.assertEqual((user.city, user.fico), ("Raleigh", 700))
        self.assertFalse(
            SoftPullBenefitOverride.objects.filter(user_id=self.UID).exists()
        )
        self.assertEqual(self.edits(), [])


class TheHouseholdViewEditsOnePersonAtATime(HouseholdBase):
    """The same edits from each person's card on the Household view.

    EXSTNGIMPL-383: "An edit to a person-specific field saves to that
    person's record only. Household totals are calculated and not typed in by
    hand." So there is a details form per person and no benefit override.
    """

    def save_member(self, user_id, **body):
        return self.client.post(
            reverse("household_member_details_save", args=[self.household.pk, user_id]),
            body,
            content_type="application/json",
        )

    def test_the_page_offers_each_person_their_own_details(self):
        response = self.client.get(reverse("household_view", args=[self.household.pk]))
        self.assertContains(response, f'data-member-id="{self.UID}"')
        self.assertContains(response, f'data-member-id="{self.PARTNER_UID}"')
        self.assertContains(response, 'data-original="rebecca382@example.com"')
        # The household cards stay calculated.
        self.assertNotContains(response, "data-benefit-edit")

    def test_an_edit_saves_to_that_person_only(self):
        body = self.save_member(
            self.PARTNER_UID,
            user_details={"email": "becky382@example.com", "fico": "735"},
        ).json()
        self.assertTrue(body["success"], body)
        partner = Users.objects.get(pk=self.PARTNER_UID)
        self.assertEqual((partner.email, partner.fico), ("becky382@example.com", 735))
        user = self.reload_user()
        self.assertEqual((user.email, user.fico), ("pat382@example.com", 700))
        self.assertEqual(body["user_details"]["inputs"]["fico"], "735")
        self.assertIn("softPullBenefitsPanel", body["benefits_html"])

    def test_the_edit_is_logged_as_made_on_the_household_view(self):
        self.save_member(self.PARTNER_UID, user_details={"city": "Cary"})
        logged = ClientFieldEdit.objects.get(user_id=self.PARTNER_UID)
        self.assertEqual(
            (
                logged.field_key,
                logged.old_value,
                logged.new_value,
                logged.screen,
                logged.edited_by,
            ),
            ("city", "Raleigh", "Cary", "household", self.REP),
        )
        # City is the household's (household-dominant design, 2026-10-21): it
        # reaches the other person too, logged there as a household sync.
        synced = ClientFieldEdit.objects.get(user_id=self.UID)
        self.assertEqual(
            (synced.field_key, synced.new_value, synced.screen, synced.edited_by),
            ("city", "Cary", "household_sync", self.REP),
        )

    def test_a_bad_value_names_its_field_and_writes_nothing(self):
        body = self.save_member(
            self.PARTNER_UID, user_details={"city": "Cary", "fico": "12"}
        ).json()
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "fico")
        self.assertEqual(Users.objects.get(pk=self.PARTNER_UID).city, "Raleigh")
        self.assertFalse(ClientFieldEdit.objects.exists())

    def test_someone_outside_the_household_cannot_be_edited_through_it(self):
        Users.objects.create(
            user_id=self.OTHER_UID,
            first_name="Other",
            last_name="Client",
            city="Durham",
        )
        response = self.save_member(self.OTHER_UID, user_details={"city": "Cary"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Users.objects.get(pk=self.OTHER_UID).city, "Durham")

    def test_an_unlinked_spouse_cannot_be_edited_through_it(self):
        from django.utils import timezone

        HouseholdMember.objects.filter(user_id=self.PARTNER_UID).update(
            unlinked_at=timezone.now(), unlinked_by=self.REP
        )
        response = self.save_member(self.PARTNER_UID, user_details={"city": "Cary"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Users.objects.get(pk=self.PARTNER_UID).city, "Raleigh")

    def test_only_a_post_saves(self):
        response = self.client.get(
            reverse(
                "household_member_details_save",
                args=[self.household.pk, self.PARTNER_UID],
            )
        )
        self.assertEqual(response.status_code, 405)
