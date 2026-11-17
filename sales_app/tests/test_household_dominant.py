"""The Household is the dominant profile (2026-10-21).

docs/superpowers/specs/2026-10-21-household-dominant-profile-design.md

Covers sales_app/household_sync.py and the paths hooked into it: seeding at
link time (primary wins, spouse fills blanks, per-person fields untouched),
write-through in both directions with its ClientFieldEdit log, unlink, the
household_profiles numbers (mortgage once, joint card once, prescreen sums,
lower FICO, NULL stays null), the portal overlay (positions unchanged,
non-household clients byte-for-byte unchanged) and the link_households
command (seeded, idempotent, never pulls credit).

TestCase: these need the database. Run this module by name; the full suite
hangs in test_database.
"""

import json
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models.signals import post_save
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import UserFavoriteClient
from sales_app import household_sync
from sales_app.models import (
    ClientBaseRateOverride,
    ClientFieldEdit,
    ClientOwner,
    FinancialStatus,
    Household,
    HouseholdMember,
    HouseholdProfile,
    PreFiPrequalification,
    SoftPullEntry,
    TitleCheckResolution,
    Users,
)
from sales_app.signals import financial_status_refresh_cached_savings

CONTRACT_DEBT_KEYS = {
    "all_balances",
    "monthly_payment",
    "current_balances",
    "non_mortgage_heloc_balances",
    "resolving_debt",
    "resolving_debt_monthly_payment",
    "bankcard_trade_balance",
    "bankcard_balance",
    "personal_finance_total_balance",
    "installment_debt",
    "installment_debt_wo_student_loan",
    "installment_total_monthly_payment",
    "installment_estimated_monthly_payment",
    "installment_max_payment",
    "auto_loan_total_balance",
    "auto_loan_max_payment",
    "auto_loan_max_payment_2",
    "student_loan_balance",
    "student_loan_payment",
}


def make_user(first, last="JOHNSON", **overrides):
    fields = dict(
        first_name=first,
        last_name=last,
        email=f"{first.lower()}@example.com",
        phone_number="+19195550100",
        address="14 COPPER LOOP",
        city="SANFORD",
        state="NC",
        zip_code="27332",
    )
    fields.update(overrides)
    return Users.objects.create(**fields)


def make_fin(user, **overrides):
    """created_at, new_term_with_goodloan and level are NOT NULL with no
    default. The cached-savings receiver aborts the transaction on a bare test
    database, so it is disconnected around the insert (same as the other
    household test modules)."""
    fields = dict(
        user=user,
        level=1,
        created_at=date(2026, 9, 24),
        new_term_with_goodloan=360,
        home_market_value=Decimal("400000.00"),
        purchase_price=Decimal("300000.00"),
        purchase_date="20180601",
        mortgage_overall_balance=Decimal("250000.00"),
        mortgage_monthly_payment=Decimal("1800.00"),
        mortgage_current_rate=Decimal("6.00"),
        mortgage_term_length=360,
        original_loan_date="20180601",
    )
    fields.update(overrides)
    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        return FinancialStatus.objects.create(**fields)
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )


def link(primary, spouse, seed=True):
    household = Household.objects.create()
    HouseholdMember.objects.create(
        household=household,
        user_id=primary.user_id,
        role=HouseholdMember.Role.PRIMARY,
        link_source=HouseholdMember.LinkSource.MANUAL,
        linked_by="rep",
    )
    HouseholdMember.objects.create(
        household=household,
        user_id=spouse.user_id,
        role=HouseholdMember.Role.SPOUSE,
        link_source=HouseholdMember.LinkSource.MANUAL,
        linked_by="rep",
    )
    if seed:
        household_sync.seed_household(household, "rep")
    return household


def entry(user, fin, category, lender, balance, payment, **extra):
    return SoftPullEntry.objects.create(
        user_id=user.user_id,
        user_fin_id=fin.financial_status_id,
        category=category,
        lender=lender,
        balance_amount=Decimal(str(balance)),
        payment_amount=Decimal(str(payment)),
        flag_for_including=extra.pop("flag_for_including", True),
        **extra,
    )


def fs(user):
    return FinancialStatus.objects.get(user=user)


def fields_of(household):
    return HouseholdProfile.objects.get(household=household).fields


class SeedPrecedenceTests(TestCase):
    def setUp(self):
        self.primary = make_user("JAMES", email="james@example.com")
        self.spouse = make_user(
            "REBECCA",
            email="rebecca@example.com",
            phone_number="+19195550199",
            city="",
            fico=640,
        )
        Users.objects.filter(pk=self.primary.pk).update(city=None, fico=720)
        self.primary_fin = make_fin(
            self.primary,
            purchase_price=None,
            all_balances=Decimal("9000.00"),
            wife_husband_names="REBECCA",
        )
        self.spouse_fin = make_fin(
            self.spouse,
            home_market_value=Decimal("350000.00"),
            purchase_price=Decimal("280000.00"),
            mortgage_overall_balance=Decimal("249000.00"),
            all_balances=Decimal("4000.00"),
            wife_husband_names="JAMES",
            level=3,
        )
        Users.objects.filter(pk=self.spouse.pk).update(city="LILLINGTON")
        self.household = link(self.primary, self.spouse)

    def test_the_primarys_value_wins(self):
        for row in (fs(self.primary), fs(self.spouse)):
            self.assertEqual(row.level, 1)

    def test_the_spouse_fills_only_what_the_primary_has_empty(self):
        self.assertEqual(Users.objects.get(pk=self.primary.pk).city, "LILLINGTON")
        self.assertEqual(Users.objects.get(pk=self.spouse.pk).city, "LILLINGTON")

    def test_house_figures_and_balances_are_not_this_modules(self):
        """Reconciled with main (2026-10-24): household_property is the one
        writer of the house figures, and balances and payments are never
        copied, so the seed leaves every one of them as each file holds it."""
        self.assertEqual(fs(self.primary).home_market_value, Decimal("400000.00"))
        self.assertEqual(fs(self.spouse).home_market_value, Decimal("350000.00"))
        self.assertIsNone(fs(self.primary).purchase_price)
        self.assertEqual(
            fs(self.primary).mortgage_overall_balance, Decimal("250000.00")
        )
        self.assertEqual(fs(self.spouse).mortgage_overall_balance, Decimal("249000.00"))

    def test_per_person_fields_are_never_copied(self):
        primary = Users.objects.get(pk=self.primary.pk)
        spouse = Users.objects.get(pk=self.spouse.pk)
        self.assertEqual((primary.first_name, spouse.first_name), ("JAMES", "REBECCA"))
        self.assertEqual(primary.email, "james@example.com")
        self.assertEqual(spouse.email, "rebecca@example.com")
        self.assertEqual(spouse.phone_number, "+19195550199")
        self.assertEqual((primary.fico, spouse.fico), (720, 640))
        # Each names the OTHER person: copying it would make one name themself.
        self.assertEqual(fs(self.primary).wife_husband_names, "REBECCA")
        self.assertEqual(fs(self.spouse).wife_husband_names, "JAMES")
        # Each person's own debt aggregates stay theirs.
        self.assertEqual(fs(self.primary).all_balances, Decimal("9000.00"))
        self.assertEqual(fs(self.spouse).all_balances, Decimal("4000.00"))

    def test_every_change_is_logged_on_the_file_it_changed(self):
        spouse_edits = ClientFieldEdit.objects.filter(user_id=self.spouse.user_id)
        keys = set(spouse_edits.values_list("field_key", flat=True))
        self.assertIn("level", keys)
        self.assertNotIn("home_market_value", keys)
        self.assertNotIn("mortgage_overall_balance", keys)
        self.assertNotIn("wife_husband_names", keys)
        self.assertNotIn("fico", keys)
        for edit in ClientFieldEdit.objects.filter(
            user_id__in=[self.primary.user_id, self.spouse.user_id]
        ):
            self.assertEqual(edit.screen, "household_sync")
            self.assertIn(f"household {self.household.id}", edit.note)
            self.assertIn("source user", edit.note)
        primary_keys = set(
            ClientFieldEdit.objects.filter(user_id=self.primary.user_id).values_list(
                "field_key", flat=True
            )
        )
        self.assertEqual(primary_keys, {"city"})
        city = ClientFieldEdit.objects.get(
            user_id=self.primary.user_id, field_key="city"
        )
        self.assertIn(f"source user {self.spouse.user_id}", city.note)

    def test_seeding_again_changes_nothing(self):
        before = ClientFieldEdit.objects.count()
        self.assertEqual(household_sync.seed_household(self.household, "rep"), [])
        self.assertEqual(ClientFieldEdit.objects.count(), before)

    def test_a_household_profile_is_written(self):
        profile = HouseholdProfile.objects.get(household=self.household)
        self.assertEqual(
            profile.member_user_ids, [self.primary.user_id, self.spouse.user_id]
        )
        self.assertEqual(profile.version, 1)


class SeedSidecarTests(TestCase):
    def setUp(self):
        self.primary = make_user("JAMES")
        self.spouse = make_user("REBECCA", phone_number="+19195550199")
        make_fin(self.primary)
        make_fin(self.spouse)
        ClientBaseRateOverride.objects.create(
            user_id=self.primary.user_id, base_rate=Decimal("0.06250"), set_by="rep"
        )
        ClientBaseRateOverride.objects.create(
            user_id=self.spouse.user_id, base_rate=Decimal("0.07000"), set_by="rep"
        )
        ClientOwner.objects.create(
            user_id=self.spouse.user_id,
            owner_rep_id=7,
            owner_username="george",
            source="quick_register",
        )
        self.rep = get_user_model().objects.create_user(username="fav", password="x")
        UserFavoriteClient.objects.create(user=self.rep, client_id=self.spouse.user_id)
        self.household = link(self.primary, self.spouse)

    def test_the_primarys_base_rate_wins(self):
        rates = dict(ClientBaseRateOverride.objects.values_list("user_id", "base_rate"))
        self.assertEqual(rates[self.spouse.user_id], Decimal("0.06250"))
        self.assertEqual(rates[self.primary.user_id], Decimal("0.06250"))

    def test_the_spouses_owner_fills_an_unowned_primary(self):
        owner = ClientOwner.objects.get(user_id=self.primary.user_id)
        self.assertEqual(owner.owner_username, "george")

    def test_a_favorite_on_either_file_holds_for_both(self):
        self.assertTrue(
            UserFavoriteClient.objects.filter(
                user=self.rep, client_id=self.primary.user_id
            ).exists()
        )


class WriteThroughTests(TestCase):
    def setUp(self):
        self.primary = make_user("JAMES")
        self.spouse = make_user("REBECCA", phone_number="+19195550199")
        make_fin(self.primary)
        make_fin(self.spouse)
        self.household = link(self.primary, self.spouse)
        ClientFieldEdit.objects.all().delete()

    def test_an_edit_on_the_spouse_reaches_the_primary(self):
        before = household_sync.shared_snapshot(self.spouse.user_id)
        FinancialStatus.objects.filter(user=self.spouse).update(
            quoted_rate=Decimal("6.125"), campaign="FALL-MAILER"
        )
        edits = household_sync.sync_after_save(
            self.spouse.user_id, before, "rep", "client_edit"
        )
        self.assertEqual(fs(self.primary).quoted_rate, Decimal("6.125"))
        self.assertEqual(fs(self.primary).campaign, "FALL-MAILER")
        self.assertEqual({e.field_key for e in edits}, {"quoted_rate", "campaign"})
        logged = ClientFieldEdit.objects.get(
            user_id=self.primary.user_id, field_key="campaign"
        )
        self.assertEqual(logged.screen, "household_sync")
        self.assertEqual(logged.edited_by, "rep")
        self.assertEqual(logged.old_value, "")
        self.assertEqual(logged.new_value, "FALL-MAILER")
        self.assertIn(f"source user {self.spouse.user_id}", logged.note)
        self.assertIn("client_edit", logged.note)

    def test_house_figures_are_left_to_household_property(self):
        """Reconciled with main (2026-10-24): one writer per field."""
        before = household_sync.shared_snapshot(self.spouse.user_id)
        FinancialStatus.objects.filter(user=self.spouse).update(
            home_market_value=Decimal("455000.00"), disability_verified="yes"
        )
        edits = household_sync.sync_after_save(
            self.spouse.user_id, before, "rep", "client_edit"
        )
        self.assertEqual(edits, [])
        self.assertEqual(fs(self.primary).home_market_value, Decimal("400000.00"))
        self.assertIsNone(fs(self.primary).disability_verified)

    def test_an_edit_on_the_primary_reaches_the_spouse(self):
        before = household_sync.shared_snapshot(self.primary.user_id)
        Users.objects.filter(pk=self.primary.pk).update(address="9 NEW RD")
        household_sync.sync_after_save(
            self.primary.user_id, before, "rep", "client_edit"
        )
        self.assertEqual(Users.objects.get(pk=self.spouse.pk).address, "9 NEW RD")

    def test_per_person_fields_are_ignored_even_when_named(self):
        Users.objects.filter(pk=self.primary.pk).update(fico=777, email="x@example.com")
        FinancialStatus.objects.filter(user=self.primary).update(
            wife_husband_names="SOMEONE", all_balances=Decimal("1.00")
        )
        edits = household_sync.write_through(
            self.primary.user_id,
            ["fico", "email", "wife_husband_names", "all_balances"],
            "rep",
            "client_edit",
        )
        self.assertEqual(edits, [])
        spouse = Users.objects.get(pk=self.spouse.pk)
        self.assertNotEqual(spouse.fico, 777)
        self.assertEqual(spouse.email, "rebecca@example.com")
        self.assertIsNone(fs(self.spouse).wife_husband_names)

    def test_an_unchanged_save_writes_nothing(self):
        before = household_sync.shared_snapshot(self.primary.user_id)
        self.assertEqual(
            household_sync.sync_after_save(self.primary.user_id, before, "rep", "x"), []
        )
        self.assertFalse(ClientFieldEdit.objects.exists())

    def test_a_soft_pull_save_never_writes_its_mortgage_through(self):
        """Reconciled with main (2026-10-24): balances and payments are never
        copied between the two files; the household profile counts the
        mortgage once instead."""
        from sales_app.views import update_financial_status_from_soft_pull

        spouse_fin = fs(self.spouse)
        entry(self.spouse, spouse_fin, "mortgage", "LOANCARE", 240000, 1795)
        ok, _message = update_financial_status_from_soft_pull(
            self.spouse.user_id,
            spouse_fin.financial_status_id,
            touched_categories={"mortgage"},
            synced_by="rep",
        )
        self.assertTrue(ok)
        self.assertEqual(fs(self.spouse).mortgage_overall_balance, Decimal("240000.00"))
        self.assertEqual(
            fs(self.primary).mortgage_overall_balance, Decimal("250000.00")
        )
        self.assertEqual(fs(self.primary).mortgage_monthly_payment, Decimal("1800.00"))
        self.assertFalse(
            ClientFieldEdit.objects.filter(user_id=self.primary.user_id).exists()
        )

    def test_a_preserved_category_is_never_written_through(self):
        """The 2026-07-24 guard: a save that did not touch the mortgage and
        holds no mortgage rows keeps this file's figure -- and must not copy
        anything about the mortgage to the partner."""
        from sales_app.views import update_financial_status_from_soft_pull

        FinancialStatus.objects.filter(user=self.primary).update(
            mortgage_overall_balance=Decimal("251000.00")
        )
        spouse_fin = fs(self.spouse)
        entry(self.spouse, spouse_fin, "revolving", "CHASE", 1200, 40)
        update_financial_status_from_soft_pull(
            self.spouse.user_id,
            spouse_fin.financial_status_id,
            touched_categories={"revolving"},
        )
        self.assertEqual(
            fs(self.primary).mortgage_overall_balance, Decimal("251000.00")
        )
        self.assertEqual(fs(self.spouse).mortgage_overall_balance, Decimal("250000.00"))

    def test_a_base_rate_is_mirrored(self):
        ClientBaseRateOverride.objects.create(
            user_id=self.spouse.user_id, base_rate=Decimal("0.05875"), set_by="rep"
        )
        household_sync.write_through(
            self.spouse.user_id,
            [household_sync.SIDECAR_BASE_RATE],
            "rep",
            "client_page",
        )
        self.assertEqual(
            ClientBaseRateOverride.objects.get(user_id=self.primary.user_id).base_rate,
            Decimal("0.05875"),
        )
        ClientBaseRateOverride.objects.filter(user_id=self.spouse.user_id).delete()
        household_sync.write_through(
            self.spouse.user_id,
            [household_sync.SIDECAR_BASE_RATE],
            "rep",
            "client_page",
        )
        self.assertFalse(
            ClientBaseRateOverride.objects.filter(user_id=self.primary.user_id).exists()
        )

    def test_a_title_check_answer_is_mirrored(self):
        TitleCheckResolution.objects.create(
            user_id=self.primary.user_id,
            check_key="purchase_price",
            fingerprint="abc123",
            action="keep_file",
            resolved_by="rep",
        )
        household_sync.write_through(
            self.primary.user_id,
            [household_sync.SIDECAR_TITLE_CHECK],
            "rep",
            "title_check",
        )
        copied = TitleCheckResolution.objects.get(user_id=self.spouse.user_id)
        self.assertEqual(
            (copied.check_key, copied.fingerprint), ("purchase_price", "abc123")
        )

    def test_outside_a_household_nothing_happens(self):
        loner = make_user("SOLO", "SMITH", phone_number="+19195550111")
        make_fin(loner)
        self.assertIsNone(household_sync.shared_snapshot(loner.user_id))
        self.assertEqual(
            household_sync.write_through(loner.user_id, ["address"], "rep", "x"), []
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class RepPathTests(TestCase):
    """The hooked views, end to end through the test client."""

    databases = ["default", "for_auth"]

    def setUp(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = get_user_model().objects.create_user(
            username="rep", password="pw12345!"
        )
        self.client.force_login(self.rep)
        device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        self.primary = make_user("JAMES")
        self.spouse = make_user("REBECCA", phone_number="+19195550199")
        make_fin(self.primary)
        make_fin(self.spouse)
        self.household = link(self.primary, self.spouse)

    def test_a_household_card_address_edit_saves_to_both(self):
        response = self.client.post(
            reverse(
                "household_member_details_save",
                args=[self.household.id, self.spouse.user_id],
            ),
            data=json.dumps({"user_details": {"address": "77 MAPLE AVE"}}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["success"], response.content)
        self.assertEqual(Users.objects.get(pk=self.primary.pk).address, "77 MAPLE AVE")
        self.assertTrue(
            ClientFieldEdit.objects.filter(
                user_id=self.primary.user_id,
                field_key="address",
                screen="household_sync",
            ).exists()
        )

    def test_the_client_page_base_rate_is_the_households(self):
        response = self.client.post(
            reverse("user_detail", args=[self.spouse.user_id]),
            {"base_rate_percentage": "6.125"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ClientBaseRateOverride.objects.get(user_id=self.primary.user_id).base_rate,
            Decimal("0.06125"),
        )

    def test_a_favorite_is_mirrored(self):
        response = self.client.post(
            reverse("toggle_favorite_client", args=[self.primary.user_id])
        )
        self.assertTrue(response.json()["is_favorited"])
        self.assertTrue(
            UserFavoriteClient.objects.filter(
                user=self.rep, client_id=self.spouse.user_id
            ).exists()
        )
        self.client.post(reverse("toggle_favorite_client", args=[self.primary.user_id]))
        self.assertFalse(
            UserFavoriteClient.objects.filter(
                user=self.rep, client_id=self.spouse.user_id
            ).exists()
        )

    def test_member_pages_say_they_belong_to_the_household(self):
        for name in ("user_detail", "soft_pull_view"):
            response = self.client.get(reverse(name, args=[self.spouse.user_id]))
            self.assertEqual(response.status_code, 200, name)
            self.assertContains(response, "data-household-banner")
            self.assertContains(response, "Johnson household")
            self.assertContains(response, f"/household/{self.household.id}/")

    def test_a_client_in_no_household_shows_no_line(self):
        loner = make_user("SOLO", "SMITH", phone_number="+19195550111")
        make_fin(loner)
        response = self.client.get(reverse("user_detail", args=[loner.user_id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-household-banner")

    def test_the_household_page_offers_the_client_actions(self):
        """Reconciled with main (2026-10-24): #591's action bar is the one set
        of household actions, run on the file the household figures are
        priced on (the Borrower's, once there is a profile); #549's own
        "Household actions" card is gone."""
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-household-actions")
        for name in (
            "user_edit",
            "generate_pdf_book",
            "generate_pdf",
            "generate_book_email",
        ):
            self.assertContains(response, reverse(name, args=[self.primary.user_id]))
        for member in (self.primary, self.spouse):
            self.assertContains(
                response, reverse("soft_pull_view", args=[member.user_id])
            )
        # The benefits panel shows the household profile's figures.
        self.assertContains(response, "the same ones both client pages")

    def test_unlink_stops_the_sync_and_deletes_the_profile(self):
        self.assertTrue(
            HouseholdProfile.objects.filter(household=self.household).exists()
        )
        response = self.client.post(
            reverse("household_unlink", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            HouseholdProfile.objects.filter(household=self.household).exists()
        )
        # Nothing is rolled back ...
        self.assertEqual(fs(self.spouse).home_market_value, Decimal("400000.00"))
        # ... and nothing syncs any more.
        self.client.post(
            reverse(
                "household_member_details_save",
                args=[self.household.id, self.spouse.user_id],
            ),
            data=json.dumps({"user_details": {"address": "1 ELSEWHERE"}}),
            content_type="application/json",
        )
        before = household_sync.shared_snapshot(self.spouse.user_id)
        self.assertIsNone(before)
        Users.objects.filter(pk=self.spouse.pk).update(address="1 ELSEWHERE")
        household_sync.write_through(self.spouse.user_id, ["address"], "rep", "x")
        self.assertEqual(
            Users.objects.get(pk=self.primary.pk).address, "14 COPPER LOOP"
        )


class ProfileNumberTests(TestCase):
    def setUp(self):
        self.primary = make_user("JAMES", fico=720)
        self.spouse = make_user("REBECCA", phone_number="+19195550199", fico=655)
        self.primary_fin = make_fin(self.primary)
        self.spouse_fin = make_fin(self.spouse)

    def profile(self):
        household = link(self.primary, self.spouse)
        return fields_of(household)

    def test_the_contract_keys_and_types(self):
        fields = self.profile()
        expected = (
            set(household_sync.PROFILE_FS_FIELDS)
            | CONTRACT_DEBT_KEYS
            | {"fico", "open_accounts_count"}
        )
        self.assertEqual(set(fields), expected)
        self.assertEqual(fields["home_market_value"], "400000.00")
        self.assertEqual(fields["mortgage_term_length"], 360)
        self.assertEqual(fields["level"], 1)
        self.assertNotIn("wife_husband_names", fields)
        self.assertNotIn("first_name", fields)

    def test_the_spouse_fills_the_borrowers_blank_in_the_profile_only(self):
        """Reconciled with main (2026-10-24): the profile still takes the
        spouse's figure where the Borrower's file is blank, as the seed used to
        put it there -- but neither file is written."""
        FinancialStatus.objects.filter(pk=self.primary_fin.pk).update(
            mortgage_overall_balance=None
        )
        FinancialStatus.objects.filter(pk=self.spouse_fin.pk).update(
            mortgage_overall_balance=Decimal("249000.00")
        )
        fields = self.profile()
        self.assertEqual(fields["mortgage_overall_balance"], "249000.00")
        self.assertEqual(fields["mortgage_monthly_payment"], "1800.00")
        self.assertIsNone(fs(self.primary).mortgage_overall_balance)

    def test_fico_is_the_lower_known_score(self):
        self.assertEqual(self.profile()["fico"], 655)

    def test_a_member_without_a_score_is_ignored(self):
        Users.objects.filter(pk=self.spouse.pk).update(fico=None)
        self.assertEqual(self.profile()["fico"], 720)

    def test_null_stays_null_never_zero(self):
        fields = self.profile()
        self.assertIsNone(fields["bankcard_balance"])
        self.assertIsNone(fields["resolving_debt"])

    def test_prescreen_only_aggregates_are_summed(self):
        FinancialStatus.objects.filter(pk=self.primary_fin.pk).update(
            resolving_debt=Decimal("5000.00"),
            all_balances=Decimal("255000.00"),
            monthly_payment=Decimal("1950.00"),
        )
        FinancialStatus.objects.filter(pk=self.spouse_fin.pk).update(
            resolving_debt=Decimal("2000.00"),
            all_balances=Decimal("252000.00"),
            monthly_payment=Decimal("1860.00"),
        )
        fields = self.profile()
        self.assertEqual(fields["resolving_debt"], "7000.00")
        # The spouse's totals carry the same mortgage; it counts once.
        self.assertEqual(fields["all_balances"], "257000.00")
        self.assertEqual(fields["monthly_payment"], "2010.00")

    def test_the_shared_mortgage_counts_once_and_a_joint_card_once(self):
        # Both reports carry the mortgage and one joint card (same lender,
        # same mask); each also holds a card of their own.
        entry(self.primary, self.primary_fin, "mortgage", "LOANCARE", 250000, 1800)
        entry(self.spouse, self.spouse_fin, "mortgage", "LOANCARE", 249000, 1800)
        entry(
            self.primary,
            self.primary_fin,
            "revolving",
            "CHASE",
            3000,
            90,
            account_mask="X1111",
        )
        entry(
            self.spouse,
            self.spouse_fin,
            "revolving",
            "CHASE",
            3000,
            90,
            account_mask="X1111",
        )
        entry(self.primary, self.primary_fin, "revolving", "AMEX", 1000, 35)
        entry(self.spouse, self.spouse_fin, "revolving", "DISCOVER", 500, 25)
        fields = self.profile()
        self.assertEqual(fields["resolving_debt"], "4500.00")
        self.assertEqual(fields["resolving_debt_monthly_payment"], "150.00")
        # Mortgage once (the household's synced figure) + the consumer debt.
        self.assertEqual(fields["all_balances"], "254500.00")
        self.assertEqual(fields["monthly_payment"], "1950.00")
        self.assertEqual(fields["mortgage_overall_balance"], "250000.00")
        # Four distinct accounts: the mortgage and the joint card once each,
        # plus each person's own card.
        self.assertEqual(fields["open_accounts_count"], 4)

    def test_recompute_follows_a_change(self):
        household = link(self.primary, self.spouse)
        FinancialStatus.objects.filter(pk=self.spouse_fin.pk).update(
            resolving_debt=Decimal("800.00")
        )
        household_sync.recompute_household_profile(household)
        self.assertEqual(fields_of(household)["resolving_debt"], "800.00")


def _own_financial_data(user_id):
    """get_user_financial_data with the household overlay switched off."""
    from sales_app.views import get_user_financial_data

    with patch.object(
        household_sync, "calculation_inputs", side_effect=lambda user, fs: (user, fs)
    ):
        return get_user_financial_data(user_id)


class PortalFigureTests(TestCase):
    def setUp(self):
        self.primary = make_user("JAMES", fico=720)
        self.spouse = make_user("REBECCA", phone_number="+19195550199", fico=655)
        self.primary_fin = make_fin(self.primary, resolving_debt=Decimal("5000.00"))
        self.spouse_fin = make_fin(self.spouse, resolving_debt=Decimal("2000.00"))

    def _loaded(self, user):
        return Users.objects.prefetch_related("financialstatus_set").get(pk=user.pk)

    def test_a_client_in_no_household_is_unchanged(self):
        from sales_app.completeness.selection import latest_financial_status
        from sales_app.views import get_user_financial_data

        user = self._loaded(self.primary)
        fin = latest_financial_status(user)
        calc_user, calc_fin = household_sync.calculation_inputs(user, fin)
        self.assertIs(calc_user, user)
        self.assertIs(calc_fin, fin)
        with_overlay = get_user_financial_data(self.primary.user_id)["calculated_data"]
        without = _own_financial_data(self.primary.user_id)["calculated_data"]
        self.assertEqual(
            json.dumps(with_overlay, sort_keys=True, default=str),
            json.dumps(without, sort_keys=True, default=str),
        )

    def test_a_household_without_a_profile_is_unchanged(self):
        from sales_app.views import get_user_financial_data

        link(self.primary, self.spouse, seed=False)
        self.assertIsNone(
            household_sync.effective_financial_values(self.primary.user_id)
        )
        with_overlay = get_user_financial_data(self.primary.user_id)["calculated_data"]
        without = _own_financial_data(self.primary.user_id)["calculated_data"]
        self.assertEqual(
            json.dumps(with_overlay, sort_keys=True, default=str),
            json.dumps(without, sort_keys=True, default=str),
        )

    def test_the_overlay_never_moves_a_position(self):
        from sales_app.completeness.selection import latest_financial_status
        from sales_app.views import _user_positional_data

        link(self.primary, self.spouse)
        user = self._loaded(self.spouse)
        fin = latest_financial_status(user)
        calc_user, calc_fin = household_sync.calculation_inputs(user, fin)
        self.assertIsNot(calc_fin, fin)
        self.assertEqual(list(calc_user.__dict__), list(user.__dict__))
        self.assertEqual(list(calc_fin.__dict__), list(fin.__dict__))
        self.assertEqual(
            len(_user_positional_data(calc_user)), len(_user_positional_data(user))
        )
        # The household's values are in the clone; the originals are untouched.
        self.assertEqual(calc_fin.resolving_debt, Decimal("7000.00"))
        self.assertEqual(calc_user.fico, 655)
        self.assertEqual(fin.resolving_debt, Decimal("2000.00"))
        self.assertEqual(user.fico, 655)
        self.assertEqual(
            Users.objects.get(pk=self.primary.pk).fico, 720, "nothing was saved"
        )

    def test_both_members_see_the_households_figures(self):
        from sales_app.views import get_user_financial_data

        link(self.primary, self.spouse)
        primary_view = get_user_financial_data(self.primary.user_id)
        spouse_view = get_user_financial_data(self.spouse.user_id)
        own = _own_financial_data(self.primary.user_id)
        key = "nonMortgageBalance"
        self.assertEqual(
            primary_view["calculated_data"]["calculatedData"][key],
            spouse_view["calculated_data"]["calculatedData"][key],
        )
        self.assertNotEqual(
            primary_view["calculated_data"]["calculatedData"][key],
            own["calculated_data"]["calculatedData"][key],
        )
        # The returned rows are the client's own, never the clone.
        self.assertEqual(
            primary_view["financial_status"].resolving_debt, Decimal("5000.00")
        )


class LinkHouseholdsCommandTests(TestCase):
    def make_pair(self, address="14 UNION ST", zip_code="92101"):
        john = make_user("JOHN", "SMITH", address=address, zip_code=zip_code)
        jane = make_user(
            "JANE",
            "SMITH",
            address=address,
            zip_code=zip_code,
            phone_number="+16195550199",
        )
        make_fin(
            john, wife_husband_names="JANE", home_market_value=Decimal("510000.00")
        )
        make_fin(
            jane, wife_husband_names="JOHN", home_market_value=Decimal("490000.00")
        )
        return john, jane

    def test_a_new_link_is_seeded_and_profiled(self):
        john, jane = self.make_pair()
        call_command("link_households", stdout=StringIO())
        member = HouseholdMember.objects.get(
            user_id=jane.user_id, unlinked_at__isnull=True
        )
        self.assertEqual(fs(jane).home_market_value, Decimal("510000.00"))
        self.assertEqual(fs(jane).wife_husband_names, "JOHN")
        self.assertTrue(
            HouseholdProfile.objects.filter(household_id=member.household_id).exists()
        )
        self.assertFalse(
            PreFiPrequalification.objects.filter(
                user_id__in=[john.user_id, jane.user_id]
            ).exists()
        )

    def test_a_rerun_changes_nothing(self):
        john, jane = self.make_pair()
        call_command("link_households", stdout=StringIO())
        households = Household.objects.count()
        edits = ClientFieldEdit.objects.count()
        out = StringIO()
        call_command("link_households", stdout=out)
        self.assertEqual(Household.objects.count(), households)
        self.assertEqual(ClientFieldEdit.objects.count(), edits)
        self.assertIn("0 households to link", out.getvalue())

    def test_sync_existing_seeds_old_households_once(self):
        # The loan program is this module's to seed; the house figures are
        # align_household_property's (reconciled with main, 2026-10-24).
        john, jane = self.make_pair()
        FinancialStatus.objects.filter(user=jane).update(level=3)
        household = link(john, jane, seed=False)

        dry = StringIO()
        call_command("link_households", "--sync-existing", "--dry-run", stdout=dry)
        self.assertIn("1 existing households to seed", dry.getvalue())
        self.assertEqual(fs(jane).level, 3)

        call_command("link_households", "--sync-existing", stdout=StringIO())
        self.assertEqual(fs(jane).level, 1)
        self.assertEqual(fs(jane).home_market_value, Decimal("490000.00"))
        self.assertTrue(HouseholdProfile.objects.filter(household=household).exists())

        edits = ClientFieldEdit.objects.count()
        again = StringIO()
        call_command("link_households", "--sync-existing", stdout=again)
        self.assertIn("0 existing households to seed", again.getvalue())
        self.assertEqual(ClientFieldEdit.objects.count(), edits)
