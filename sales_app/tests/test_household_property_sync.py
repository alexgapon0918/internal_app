"""The house two linked co-borrowers share, kept the same on both files.

Salvador, 2026-10-20: "if I change the interest rate from 7.25 to 7.5, I
shouldn't have to change it both places." A change to a house figure on one
member's file -- from the Edit page, the soft pull page or the household
view -- lands on the other member's file too.

Salvador, 2026-10-22: "if I link James Smith to Jane Smith then if I change
the home value for James it should change it for Jane too." Linking is enough;
the address fields are not consulted. And linking fills each file's blank house
figures from the other's.

Balances and payments stay per file: each comes from that person's own credit
report (EXSTNGIMPL-330).
"""

from datetime import date
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import household_property
from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    Household,
    HouseholdMember,
    Users,
)
from sales_app.services import MANUAL_SOURCE


class BlanksToFill(SimpleTestCase):
    def test_only_blanks_are_filled_and_disagreements_left_alone(self):
        target = SimpleNamespace(
            home_market_value=None,
            home_market_value_source=None,
            mortgage_current_rate=Decimal("7.25"),
            lender="  ",
        )
        source = SimpleNamespace(
            home_market_value=Decimal("400000"),
            home_market_value_source="manual",
            mortgage_current_rate=Decimal("7.50"),
            lender="LOANCARE",
        )
        fills = household_property.blanks_to_fill(target, source)
        self.assertEqual(fills["home_market_value"], Decimal("400000"))
        # Travels with the value, or a typed figure would lose to the AVM.
        self.assertEqual(fills["home_market_value_source"], "manual")
        self.assertEqual(fills["lender"], "LOANCARE")
        self.assertNotIn("mortgage_current_rate", fills)
        self.assertEqual(
            household_property.disagreements(target, source), ["mortgage_current_rate"]
        )

    def test_a_credit_file_count_of_second_liens_is_not_shared(self):
        # Copied without the balance it hid the other file's second mortgage.
        target = SimpleNamespace(mortgage_secondary_number=None)
        source = SimpleNamespace(mortgage_secondary_number=1)
        self.assertNotIn(
            "mortgage_secondary_number",
            household_property.blanks_to_fill(target, source),
        )
        self.assertNotIn("mortgage_secondary_number", household_property.SHARED_FIELDS)

    def test_a_typed_home_value_wins_then_the_newer_file_then_the_primary(self):
        winner = household_property._winner
        typed = SimpleNamespace(home_market_value_source="manual", data_as_of=None)
        avm = SimpleNamespace(
            home_market_value_source=None, data_as_of=date(2026, 10, 1)
        )
        self.assertEqual(winner(avm, typed, "home_market_value"), ("second", "typed"))
        self.assertEqual(winner(typed, avm, "home_market_value"), ("first", "typed"))
        # Not the home value: the typed marker does not apply, the newer file wins.
        self.assertEqual(
            winner(typed, avm, "mortgage_current_rate"), ("second", "newer")
        )
        older = SimpleNamespace(data_as_of=date(2026, 1, 1))
        newer = SimpleNamespace(data_as_of=date(2026, 9, 1))
        self.assertEqual(winner(newer, older, "lender"), ("first", "newer"))
        self.assertEqual(winner(older, newer, "lender"), ("second", "newer"))
        undated = SimpleNamespace(data_as_of=None)
        self.assertEqual(winner(undated, undated, "lender"), ("first", "primary"))

    def test_a_date_stored_as_a_decimal_is_the_same_date(self):
        # "20200910.0" is how some prod rows hold 2020-09-10; the app cannot
        # parse it. It must never count as a disagreement, and never be copied.
        readable = SimpleNamespace(original_loan_date="20200910", va_loan_date=None)
        decimal = SimpleNamespace(original_loan_date="20200910.0", va_loan_date=None)
        self.assertEqual(household_property.disagreements(readable, decimal), [])
        blank = SimpleNamespace(
            original_loan_date=None, original_loan_date_imputed=None
        )
        source = SimpleNamespace(
            original_loan_date="20200910.0", original_loan_date_imputed=False
        )
        self.assertEqual(
            household_property.blanks_to_fill(blank, source)["original_loan_date"],
            "20200910",
        )
        self.assertEqual(
            household_property.unreadable_dates(decimal),
            {"original_loan_date": "20200910"},
        )
        self.assertEqual(household_property.unreadable_dates(readable), {})

    def test_a_manufactured_rate_stays_marked_manufactured(self):
        target = SimpleNamespace(
            mortgage_current_rate=None, mortgage_current_rate_imputed=None
        )
        source = SimpleNamespace(
            mortgage_current_rate=Decimal("6.80"), mortgage_current_rate_imputed=True
        )
        fills = household_property.blanks_to_fill(target, source)
        self.assertIs(fills["mortgage_current_rate_imputed"], True)


class CleanEdits(SimpleTestCase):
    def test_values_are_cleaned(self):
        self.assertEqual(
            household_property.clean_edits(
                {
                    "home_market_value": "$450,000",
                    "mortgage_current_rate": "7.5%",
                    "mortgage_term_length": "360",
                    "second_mortgage_current_rate": "",
                }
            ),
            {
                "home_market_value": Decimal("450000.00"),
                "mortgage_current_rate": Decimal("7.50"),
                "mortgage_term_length": 360,
                "second_mortgage_current_rate": None,
            },
        )

    def test_a_rate_out_of_range_names_its_field(self):
        with self.assertRaises(household_property.PropertyEditError) as caught:
            household_property.clean_edits({"mortgage_current_rate": "725"})
        self.assertEqual(caught.exception.field, "mortgage_current_rate")

    def test_a_column_the_card_does_not_edit_is_refused(self):
        # A balance is per file; naming it must not be a way to write it.
        with self.assertRaises(household_property.PropertyEditError) as caught:
            household_property.clean_edits({"mortgage_overall_balance": "1"})
        self.assertEqual(caught.exception.field, "mortgage_overall_balance")

    def test_home_value_cannot_be_blanked_here(self):
        with self.assertRaises(household_property.PropertyEditError):
            household_property.clean_edits({"home_market_value": ""})


class GapBuckets(SimpleTestCase):
    def test_home_value_gaps_are_bucketed_against_the_larger_value(self):
        from sales_app.management.commands.align_household_property import (
            _gap_bucket,
        )

        self.assertEqual(_gap_bucket(Decimal("400000"), Decimal("410000")), "under 5%")
        self.assertEqual(_gap_bucket(Decimal("400000"), Decimal("450000")), "5-15%")
        self.assertEqual(
            _gap_bucket(Decimal("200000"), Decimal("500000")), "60% or more"
        )


class CardValues(SimpleTestCase):
    def test_a_disagreement_names_whose_figure_is_whose(self):
        rows = [
            SimpleNamespace(mortgage_current_rate=Decimal("7.25")),
            SimpleNamespace(mortgage_current_rate=Decimal("7.50")),
        ]
        values = household_property.card_values(rows, ["Pat", "Rebecca"])
        self.assertIn("mortgage_current_rate", values["differs"])
        self.assertEqual(
            values["displays"]["mortgage_current_rate"], "7.25% (Pat) / 7.50% (Rebecca)"
        )
        self.assertEqual(values["inputs"]["mortgage_current_rate"], "7.25")


@override_settings(SECURE_SSL_REDIRECT=False)
class HouseholdBase(TestCase):
    databases = ["default", "for_auth"]
    UID = 947101
    PARTNER_UID = 947102
    REP = "rep_hhsync"

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID,
            first_name="Pat",
            last_name="House",
            email="pat.hhsync@example.com",
            fico=700,
            birth_date="196804",
            address="1 Shared St",
            zip_code="27601",
            city="Raleigh",
            state="NC",
        )
        self.partner = Users.objects.create(
            user_id=self.PARTNER_UID,
            first_name="Rebecca",
            last_name="House",
            email="rebecca.hhsync@example.com",
            fico=690,
            birth_date="197002",
            address="1 Shared St",
            zip_code="27601",
            city="Raleigh",
            state="NC",
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            home_market_value=Decimal("400000"),
            mortgage_current_rate=Decimal("7.25"),
            mortgage_overall_balance=Decimal("250000"),
            property_taxes=Decimal("4000"),
        )
        self.partner_fs = FinancialStatus.objects.create(
            user=self.partner,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            home_market_value=Decimal("400000"),
            mortgage_current_rate=Decimal("7.25"),
            mortgage_overall_balance=Decimal("248000"),
            property_taxes=Decimal("4000"),
        )
        self.household = Household.objects.create()
        for user_id, role in (
            (self.UID, HouseholdMember.Role.PRIMARY),
            (self.PARTNER_UID, HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=self.household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.MANUAL,
            )

        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        # No test here may reach the paid title vendor.
        vendor = patch("sales_app.completeness.store.fetch_and_store")
        vendor.start()
        self.addCleanup(vendor.stop)
        rep = get_user_model().objects.create_user(
            username=self.REP, password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def move_partner(self):
        Users.objects.filter(pk=self.PARTNER_UID).update(address="88 Other Ave")

    def edit_page_save(self, **fields):
        data = {
            "first_name": "Pat",
            "last_name": "House",
            "type": "Conventional",
            "address": "1 Shared St",
            "city": "Raleigh",
            "state": "NC",
            "zip": "27601",
        }
        data.update(fields)
        return self.client.post(f"/user/{self.UID}/edit/save/", data).json()

    def soft_pull_save(self, **body):
        return self.client.post(
            f"/user/{self.UID}/soft_pull/save/", body, content_type="application/json"
        ).json()

    def household_save(self, **edits):
        return self.client.post(
            reverse("household_property_save", args=[self.household.pk]),
            {"property": edits},
            content_type="application/json",
        ).json()


class EditPageCopiesHouseFigures(HouseholdBase):
    def test_a_rate_change_lands_on_both_files(self):
        body = self.edit_page_save(mortgage_current_rate="7.5")
        self.assertTrue(body["success"], body)
        self.assertIn("Also updated Rebecca's file", body["message"])
        self.assertIn("mortgage rate", body["message"])
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.mortgage_current_rate, Decimal("7.50"))

    def test_the_copy_is_logged_on_the_partners_file(self):
        self.edit_page_save(mortgage_current_rate="7.5")
        edit = ClientFieldEdit.objects.get(
            user_id=self.PARTNER_UID, field_key="mortgage_current_rate"
        )
        self.assertEqual(Decimal(edit.old_value), Decimal("7.25"))
        self.assertEqual(Decimal(edit.new_value), Decimal("7.5"))
        self.assertEqual(edit.edited_by, self.REP)
        self.assertEqual(edit.financial_status_id, self.partner_fs.pk)
        self.assertIn(str(self.UID), edit.note)

    def test_a_balance_is_never_copied(self):
        self.edit_page_save(
            mortgage_total_balance="260000", mortgage_current_rate="7.5"
        )
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.mortgage_overall_balance, Decimal("248000"))

    def test_a_typed_home_value_is_marked_typed_on_both_files(self):
        self.edit_page_save(home_market_value="455000")
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("455000"))
        self.assertEqual(self.partner_fs.home_market_value_source, MANUAL_SOURCE)

    def test_a_save_that_changes_no_house_figure_leaves_the_partner_alone(self):
        # The file's own program (level 1), so the save changes no shared
        # field at all: the loan program is the household's and would sync
        # (household_sync, reconciled with main 2026-10-24).
        body = self.edit_page_save(mortgage_current_rate="7.25", type="VA-CASH-OUT")
        self.assertNotIn("Also updated", body["message"])
        self.assertFalse(
            ClientFieldEdit.objects.filter(user_id=self.PARTNER_UID).exists()
        )

    def test_addresses_written_differently_still_sync(self):
        # Linked is enough: "1 Shared Street" and "1 Shared St" are one house.
        Users.objects.filter(pk=self.PARTNER_UID).update(address="1 Shared Street")
        body = self.edit_page_save(mortgage_current_rate="7.5")
        self.assertTrue(body["success"], body)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.mortgage_current_rate, Decimal("7.50"))

    def test_a_partner_with_two_records_gets_it_on_both(self):
        # Pages show the newest record; the soft pull page writes the oldest.
        newer = FinancialStatus.objects.create(
            user=self.partner,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=360,
            mortgage_current_rate=Decimal("7.25"),
        )
        self.edit_page_save(mortgage_current_rate="7.5")
        for row in (self.partner_fs, newer):
            row.refresh_from_db()
            self.assertEqual(row.mortgage_current_rate, Decimal("7.50"))

    def test_an_unlinked_pair_keeps_their_own_figures(self):
        HouseholdMember.objects.update(unlinked_at=date.today())
        self.edit_page_save(mortgage_current_rate="7.5")
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.mortgage_current_rate, Decimal("7.25"))

    def test_the_edit_page_says_the_figures_are_shared(self):
        html = self.client.get(f"/user/{self.UID}/edit/").content.decode()
        self.assertIn("Linked to Rebecca House in a household", html)
        HouseholdMember.objects.update(unlinked_at=date.today())
        html = self.client.get(f"/user/{self.UID}/edit/").content.decode()
        self.assertNotIn("Linked to Rebecca House", html)


class SoftPullCopiesHouseFigures(HouseholdBase):
    def test_a_home_value_change_lands_on_both_files(self):
        body = self.soft_pull_save(home_market_value="455000")
        self.assertTrue(body["success"], body)
        self.assertIn("Also updated Rebecca's file", body["copied_to_partner"])
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("455000"))
        self.assertEqual(self.partner_fs.home_market_value_source, MANUAL_SOURCE)

    def test_taxes_and_insurance_land_on_both_files(self):
        self.soft_pull_save(
            affordability={
                "property_taxes": "5100",
                "homeowners_insurance_annual": "1800",
            }
        )
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.property_taxes, Decimal("5100"))
        self.assertEqual(self.partner_fs.homeowners_insurance_annual, Decimal("1800"))

    def test_resent_unchanged_figures_copy_nothing(self):
        # The page sends every affordability field on every Save, touched or not.
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            property_taxes=Decimal("3900")
        )
        body = self.soft_pull_save(affordability={"property_taxes": "4000"})
        self.assertEqual(body["copied_to_partner"], "")
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.property_taxes, Decimal("3900"))

    def test_person_fields_are_still_not_copied(self):
        self.soft_pull_save(
            affordability={"disability_verified": "yes", "property_taxes": "5100"}
        )
        self.partner_fs.refresh_from_db()
        self.assertIsNone(self.partner_fs.disability_verified)


class HouseholdViewEditsBothFiles(HouseholdBase):
    def test_one_save_writes_both_files_and_logs_both(self):
        body = self.household_save(
            mortgage_current_rate="7.5", home_market_value="460000"
        )
        self.assertTrue(body["success"], body)
        for row in (self.fs, self.partner_fs):
            row.refresh_from_db()
            self.assertEqual(row.mortgage_current_rate, Decimal("7.50"))
            self.assertEqual(row.home_market_value, Decimal("460000"))
            self.assertEqual(row.home_market_value_source, MANUAL_SOURCE)
        logged = set(
            ClientFieldEdit.objects.filter(
                field_key="mortgage_current_rate"
            ).values_list("user_id", "screen")
        )
        self.assertEqual(
            logged, {(self.UID, "household"), (self.PARTNER_UID, "household")}
        )
        self.assertEqual(body["property"]["inputs"]["mortgage_current_rate"], "7.50")

    def test_a_bad_value_names_its_field_and_writes_nothing(self):
        body = self.household_save(
            mortgage_current_rate="725", home_market_value="460000"
        )
        self.assertFalse(body["success"])
        self.assertEqual(body["field"], "mortgage_current_rate")
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.home_market_value, Decimal("400000"))

    def test_different_addresses_still_save_to_both(self):
        self.move_partner()
        body = self.household_save(mortgage_current_rate="7.5")
        self.assertTrue(body["success"], body)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.mortgage_current_rate, Decimal("7.50"))

    def test_the_page_offers_the_card_for_any_linked_pair(self):
        self.move_partner()
        response = self.client.get(reverse("household_view", args=[self.household.pk]))
        self.assertTrue(response.context["property_card"]["editable"])
        self.assertContains(response, "Save to both files")


class LinkingFillsBlanks(HouseholdBase):
    """Before linking filled blanks, a new co-borrower's file had no home value,
    rate or taxes until someone edited the other file."""

    def setUp(self):
        super().setUp()
        # Start unlinked, with Rebecca's house figures blank.
        HouseholdMember.objects.all().delete()
        Household.objects.all().delete()
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            home_market_value=None,
            mortgage_current_rate=None,
            property_taxes=Decimal("4100"),
        )

    def test_linking_fills_blanks_and_settles_disagreements(self):
        from sales_app.views import _link_household

        _link_household(self.UID, self.PARTNER_UID, self.REP)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("400000"))
        self.assertEqual(self.partner_fs.mortgage_current_rate, Decimal("7.25"))
        # Both files held taxes and they differ. Neither file is dated, so the
        # primary's figure (Pat, the lower user_id) is the household's.
        self.assertEqual(self.partner_fs.property_taxes, Decimal("4000"))
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.property_taxes, Decimal("4000"))
        settled = ClientFieldEdit.objects.get(
            user_id=self.PARTNER_UID, field_key="property_taxes"
        )
        self.assertEqual(Decimal(settled.old_value), Decimal("4100"))
        # Balances are never filled.
        self.assertEqual(self.partner_fs.mortgage_overall_balance, Decimal("248000"))
        logged = ClientFieldEdit.objects.get(
            user_id=self.PARTNER_UID, field_key="home_market_value"
        )
        self.assertEqual(
            (logged.screen, logged.edited_by), ("household_link", self.REP)
        )

    def test_home_values_far_apart_are_left_for_a_rep(self):
        from sales_app.views import _link_household

        # 400,000 against 500,000 is 20% apart: past the 15% limit.
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            home_market_value=Decimal("500000")
        )
        _link_household(self.UID, self.PARTNER_UID, self.REP)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("500000"))
        # Everything else still settles.
        self.assertEqual(self.partner_fs.property_taxes, Decimal("4000"))

    def test_home_values_close_together_are_settled(self):
        from sales_app.views import _link_household

        # 400,000 against 420,000 is under 5% apart.
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            home_market_value=Decimal("420000")
        )
        _link_household(self.UID, self.PARTNER_UID, self.REP)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("400000"))

    def test_a_decimal_date_is_never_copied_and_is_repaired(self):
        # The first prod --apply batch copied "20200910.0" over "20200910".
        # Re-running on such a household must put both files back on the form
        # the app reads.
        from sales_app.views import _link_household

        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            original_loan_date="20200910.0"
        )
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            original_loan_date="20200910.0"
        )
        _link_household(self.UID, self.PARTNER_UID, self.REP)
        for row in (self.fs, self.partner_fs):
            row.refresh_from_db()
            self.assertEqual(row.original_loan_date, "20200910")
        note = ClientFieldEdit.objects.filter(
            user_id=self.PARTNER_UID, field_key="original_loan_date"
        ).get()
        self.assertEqual(note.old_value, "20200910.0")

    def test_the_backfill_recalculates_savings_once_per_changed_record(self):
        # Every save used to recalculate cached savings, and a household could
        # take six saves: ~12s a household, ~52h for all of prod.
        from django.db.models.signals import post_save

        from sales_app.management.commands import align_household_property as cmd
        from sales_app.signals import financial_status_refresh_cached_savings
        from sales_app.views import _link_household

        with patch("sales_app.views.household_property.align_household"):
            _link_household(self.UID, self.PARTNER_UID, self.REP)
        # Give Rebecca a decimal date too, so her row has a tidy, a fill and a
        # settle -- three kinds of change, one save, one recalculation.
        FinancialStatus.objects.filter(pk=self.partner_fs.pk).update(
            original_loan_date="20200910.0"
        )
        # Pat already holds every figure, the date readably, so only
        # Rebecca's row changes.
        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            original_loan_date="20200910"
        )

        with patch.object(
            cmd, "_refresh_cached_savings", wraps=cmd._refresh_cached_savings
        ) as refresh, patch.object(
            FinancialStatus, "save", autospec=True, side_effect=FinancialStatus.save
        ) as save:
            call_command("align_household_property", "--apply", stdout=StringIO())
        self.assertEqual(save.call_count, 1)
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(refresh.call_args.args[0].pk, self.partner_fs.pk)
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.original_loan_date, "20200910")
        self.assertEqual(self.partner_fs.home_market_value, Decimal("400000"))
        # And the per-save recalculation is back on afterwards: disconnect()
        # reports whether it was connected.
        self.assertTrue(
            post_save.disconnect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        )
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )

    def test_the_backfill_is_a_dry_run_unless_told_to_apply(self):
        from sales_app.views import _link_household

        # Link without the fill, to stand for a household linked before it.
        with patch("sales_app.views.household_property.align_household"):
            _link_household(self.UID, self.PARTNER_UID, self.REP)

        out = StringIO()
        call_command("align_household_property", stdout=out)
        self.assertIn("DRY RUN -- nothing written", out.getvalue())
        self.assertIn("Blanks to be filled: 1 client files", out.getvalue())
        self.assertIn("Disagreements to be settled: 1 households", out.getvalue())
        self.assertIn("property_taxes: 1", out.getvalue())
        # Neither file is dated, so the primary's taxes are kept -- and the
        # report says that is why.
        self.assertIn(
            "Other figures kept because:\n  neither is newer, so the primary's: 1",
            out.getvalue(),
        )
        self.partner_fs.refresh_from_db()
        self.assertIsNone(self.partner_fs.home_market_value)
        self.assertFalse(ClientFieldEdit.objects.exists())

        call_command("align_household_property", "--apply", stdout=StringIO())
        self.partner_fs.refresh_from_db()
        self.assertEqual(self.partner_fs.home_market_value, Decimal("400000"))
        self.assertEqual(self.partner_fs.property_taxes, Decimal("4000"))
        self.assertTrue(
            ClientFieldEdit.objects.filter(
                user_id=self.PARTNER_UID, screen="household_backfill"
            ).exists()
        )
