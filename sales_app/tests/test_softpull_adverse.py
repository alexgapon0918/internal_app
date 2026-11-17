"""Adverse credit on the SOFT-PULL page (the single-user view).

Adverse credit shipped 2026-08-07 rendering on household.html only, which is
~31k of 225k users. The parse and the writes were already per-person; only the
display was household-shaped. These tests cover the same facts as
test_household_adverse.py for a user who is in NO household.

All fixture text is SYNTHETIC. No value from a real consumer's credit report
may be added here.
"""

from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import InternalUser
from sales_app.models import (
    SoftPullAdverseItem,
    SoftPullCreditSummary,
    SoftPullEntry,
)
from sales_app.tests.test_household_linking import (
    _current_financial_status_id,
    make_client,
)
from sales_app.views import _persist_adverse

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_adverse_sample.txt"


class _SoloAdverseSeed:
    """One client, NO household, adverse items on file.

    Deliberately never calls link_households: the whole point is the 86% of
    the book that household.html can never show. Auth/OTP boilerplate matches
    _AdverseHouseholdSeed in test_household_adverse.py.

    Seeds the attach link the same way that file documents -- _persist_adverse
    with rows=[] so every item lands with matched_client_token=None (the
    by-design state for a closed or ambiguous account), then sets the one
    Open item's token directly to equal a SoftPullEntry's client_token.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.rep = InternalUser.objects.create_user(
            username="rep-solo-adverse@example.com", password="test-pass-12345"
        )
        self.client.force_login(self.rep)
        self.otp_device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        self.user_id = 96000
        make_client(self.user_id, "Solo", "Client", "800 Union St", "92101", "")
        fin_id = _current_financial_status_id(self.user_id)

        self.row_token = "row-token-96000-aggregate-cu"
        SoftPullEntry.objects.create(
            user_id=self.user_id,
            user_fin_id=fin_id,
            category="revolving",
            lender="SAMPLE AGGREGATE CU",
            balance_amount=Decimal("1000.00"),
            payment_amount=Decimal("25.00"),
            flag_for_including=True,
            client_token=self.row_token,
        )

        # A hand-entered row: no Pre-Fi pull produced it, so client_token is
        # never set. Both sides of the token join are legitimately null, which
        # is what the stapling regression below depends on.
        self.hand_entered_lender = "HAND ENTERED PERSONAL LOAN"
        SoftPullEntry.objects.create(
            user_id=self.user_id,
            user_fin_id=fin_id,
            category="installment",
            lender=self.hand_entered_lender,
            balance_amount=Decimal("500.00"),
            payment_amount=Decimal("50.00"),
            flag_for_including=True,
        )

        _persist_adverse(
            user_id=self.user_id,
            user_fin_id=fin_id,
            prequalification_id=201,
            report_text=FIXTURE.read_text(encoding="utf-8"),
            rows=[],
        )
        SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            kind=SoftPullAdverseItem.Kind.LATE_PAY,
            lender="SAMPLE AGGREGATE CU",
        ).update(matched_client_token=self.row_token)

    def _render(self):
        return self.client.get(reverse("soft_pull_view", args=[self.user_id]))

    def _render_clean(self):
        """A SECOND client: soft-pull data on file, no adverse items.

        It has to be a second client for the same reason the household suite
        needs a second household -- assertNotIn over a page that also carries
        six late pays could never pass however the template behaved.
        "We pulled and found none" is the case that must show nothing, which
        is a different state from "we never pulled".
        """
        make_client(96010, "Clean", "Client", "801 Union St", "92101", "")
        SoftPullEntry.objects.create(
            user_id=96010,
            user_fin_id=_current_financial_status_id(96010),
            category="revolving",
            lender="SAMPLE CLEAN CU",
            balance_amount=Decimal("100.00"),
            payment_amount=Decimal("10.00"),
            flag_for_including=True,
        )
        return self.client.get(reverse("soft_pull_view", args=[96010]))

    def _render_pulled_not_saved(self):
        """A THIRD client: adverse items on file and NO saved rows at all.

        This is the borrower the person-level block exists for, and the
        production shape of it -- a pull persists adverse items but never
        writes tradelines, so a rep who pulled and did not Save has a page
        with an empty account table and real delinquency behind it. Robert
        158880 (FICO 500, $6,921 in unpaid collections, every adverse account
        CLOSED) is that borrower.
        """
        make_client(96020, "Unsaved", "Client", "802 Union St", "92101", "")
        _persist_adverse(
            user_id=96020,
            user_fin_id=_current_financial_status_id(96020),
            prequalification_id=202,
            report_text=FIXTURE.read_text(encoding="utf-8"),
            rows=[],
        )
        return self.client.get(reverse("soft_pull_view", args=[96020]))


@override_settings(SECURE_SSL_REDIRECT=False)
class TestSoftPullAdverseContext(_SoloAdverseSeed, TestCase):
    databases = ["default", "for_auth"]

    def test_the_page_carries_the_counts_for_a_user_in_no_household(self):
        """The gap this whole change exists to close: the pull parses and the
        rows are written, and until now no page read them back."""
        adverse = self._render().context["adverse"]
        self.assertEqual(adverse["late_pay_count"], 6)
        self.assertEqual(adverse["collection_count"], 3)

    def test_the_counts_are_two_separate_figures(self):
        """A late payment on a live account and an account written off years
        ago are different facts. They are never summed into one number."""
        adverse = self._render().context["adverse"]
        self.assertNotIn("adverse_count", adverse)

    def test_the_person_level_lists_reach_the_page(self):
        adverse = self._render().context["adverse"]
        self.assertEqual(len(adverse["collections"]), 3)
        self.assertEqual(adverse["summary"].late_pay_2yr, 7)

    def test_credit_factors_do_not_reach_the_page(self):
        """Removed 2026-08-07: no page reads them, so the view stops carrying
        them. Still parsed and still stored -- see _persist_adverse."""
        self.assertNotIn("credit_factors", self._render().context["adverse"])

    def test_items_do_not_leak_across_financial_status_revisions(self):
        """3,271 production clients carry more than one financial_status
        revision. The page shows the current revision's entries and totals, so
        a stale revision's items must not be unioned into these counts."""
        stale_fin_id = _current_financial_status_id(self.user_id) + 9999
        SoftPullAdverseItem.objects.create(
            user_id=self.user_id,
            user_fin_id=stale_fin_id,
            kind=SoftPullAdverseItem.Kind.COLLECTION,
            lender="SAMPLE STALE REVISION",
        )
        self.assertEqual(self._render().context["adverse"]["collection_count"], 3)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestSoftPullPersonLevelRendering(_SoloAdverseSeed, TestCase):
    """What the soft-pull page actually puts in front of a rep.

    Mirrors TestMemberCardRendering / TestCollectionsBlockRendering in
    test_household_adverse.py. The honesty rules are the feature, so they are
    asserted here again rather than assumed to travel with the markup.
    """

    databases = ["default", "for_auth"]

    def test_both_counts_render(self):
        html = self._render().content.decode()
        self.assertIn("6 Accounts With Adverse Payment History", html)
        self.assertIn("3 Collections / Charge-Offs", html)

    def test_a_clean_client_shows_neither_line(self):
        html = self._render_clean().content.decode()
        self.assertNotIn("Accounts With Adverse Payment History", html)
        self.assertNotIn("Collections / Charge-Offs", html)

    def test_an_unreported_count_does_not_render_as_a_confirmed_zero(self):
        """default_if_none, NOT default. `default:"0"` fires on None as well
        as 0, so a count the report never stated would print as a confirmed
        zero. None means "not reported"; 0 means "reported as none"."""
        SoftPullCreditSummary.objects.filter(user_id=self.user_id).update(
            late_pay_2yr=None,
            late_pay_2yr_plus=None,
            collections_open=None,
            collections_closed=None,
        )
        html = self._render().content.decode()
        self.assertIn("Late pays: &mdash; in last 2 years", html)
        self.assertNotIn("Late pays: 0 in last 2 years", html)

    def test_a_reported_zero_still_renders_as_zero(self):
        SoftPullCreditSummary.objects.filter(user_id=self.user_id).update(
            late_pay_2yr=0
        )
        self.assertIn("Late pays: 0 in last 2 years", self._render().content.decode())

    def test_a_failed_section_says_so_instead_of_reading_as_clean(self):
        """A section whose parser threw has NO trustworthy data. Rendering
        nothing there reads as "this client is clean" -- the same false claim
        as printing a zero."""
        SoftPullCreditSummary.objects.filter(user_id=self.user_id).update(
            parse_failed_sections="late_pays"
        )
        html = self._render().content.decode()
        self.assertIn("Could not read part of this credit report", html)
        self.assertIn("(late payments)", html)

    def test_the_warning_names_the_section_in_english_not_in_column_values(self):
        SoftPullCreditSummary.objects.filter(user_id=self.user_id).update(
            parse_failed_sections="late_pays"
        )
        html = self._render().content.decode()
        self.assertIn("late payments", html)
        self.assertNotIn("late_pays", html)

    def test_collections_render_with_lender_remark_and_balance(self):
        html = self._render().content.decode()
        self.assertIn("Sample Collector One", html)
        self.assertIn("Collection account.", html)
        self.assertIn("1,234", html)

    def test_credit_factors_are_not_shown(self):
        """Removed from the page 2026-08-07 at Zaur's call, for households and
        individual clients alike. The rows are still parsed and still written
        to soft_pull_adverse_items -- they simply have no reader now.

        Asserted against the stored rows rather than a hard-coded string, so
        this keeps holding if the fixture's factors change.
        """
        html = self._render().content.decode()
        self.assertNotIn("Credit Factors", html)
        stored = SoftPullAdverseItem.objects.filter(
            user_id=self.user_id, kind=SoftPullAdverseItem.Kind.CREDIT_FACTOR
        )
        self.assertTrue(stored.exists(), "fixture should still store factors")
        for item in stored:
            self.assertNotIn(escape(item.detail), html)

    def test_unattached_late_pays_render_in_the_person_level_list(self):
        """A closed account and an ambiguous lender match both legitimately
        carry matched_client_token=None. They have no row to sit on, so this
        block is the only place they can appear -- and Robert 158880, FICO
        500 with $6,921 in unpaid collections, is the production case whose
        adverse accounts are ALL closed."""
        html = self._render().content.decode()
        self.assertIn("SAMPLE CLOSED TRAP", html)

    def test_a_truncated_unattached_count_renders_as_n_plus(self):
        """`N+` when the report was truncated. Printing a bare N states a
        total the report never gave."""
        item = SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            kind=SoftPullAdverseItem.Kind.LATE_PAY,
            matched_client_token__isnull=True,
        ).first()
        SoftPullAdverseItem.objects.filter(pk=item.pk).update(
            event_count=3, events_truncated=True
        )
        self.assertIn("3+ late payment", self._render().content.decode())

    def test_a_clean_client_renders_no_person_level_block(self):
        html = self._render_clean().content.decode()
        self.assertNotIn("Collections &amp; Charge-Offs", html)
        self.assertNotIn("Credit Factors", html)

    def test_a_client_with_only_credit_factors_renders_no_empty_box(self):
        """The block's condition used to include credit_factors. Now that they
        do not render, a client whose ONLY adverse rows are factors would open
        a tinted, bordered section with a heading and nothing inside it."""
        SoftPullAdverseItem.objects.filter(user_id=self.user_id).exclude(
            kind=SoftPullAdverseItem.Kind.CREDIT_FACTOR
        ).delete()
        html = self._render().content.decode()
        self.assertNotIn("Adverse Credit", html)
        # The ELEMENT, not the bare class name -- the class appears in the
        # shared stylesheet on every render, so a bare assertNotIn can never
        # pass however the template behaves.
        self.assertNotIn('<section class="household-adverse-section">', html)

    def test_no_month_grid_and_no_on_time_count_anywhere(self):
        """The Figma had both. Neither is in the report text, so both would
        be invented figures."""
        html = self._render().content.decode()
        self.assertNotIn("on time", html.lower())
        self.assertNotIn("months reported", html.lower())

    def test_a_client_with_no_saved_rows_still_shows_their_adverse_credit(self):
        """THE ONE THAT MATTERS for the 834 people measured on 2026-08-07 who
        have adverse data and nothing saved. A pull writes adverse items but
        no tradelines, so this page has an empty account table -- and a page
        that renders adverse credit only alongside saved rows shows a FICO
        500 borrower with $6,921 in unpaid collections as having nothing."""
        html = self._render_pulled_not_saved().content.decode()
        self.assertIn("Accounts With Adverse Payment History", html)
        self.assertIn("Collections &amp; Charge-Offs", html)
        self.assertIn("Sample Collector One", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render().content.decode())


@override_settings(SECURE_SSL_REDIRECT=False)
class TestSoftPullRowPanel(_SoloAdverseSeed, TestCase):
    """The late-pay panel that hangs off an individual account row.

    Mirrors TestRowPanelRendering in test_household_adverse.py. The soft-pull
    page renders each account as a <div class="entry-row">, not a table row,
    so the wrapper differs from the household page's <tr> -- the content, and
    every honesty rule in it, is the same partial.
    """

    databases = ["default", "for_auth"]

    def _revolving_rows(self):
        return self._render().context["revolving_entries_included"]

    def _installment_rows(self):
        return self._render().context["installment_entries_included"]

    def test_attached_items_reach_their_row(self):
        rows = [
            r for r in self._revolving_rows() if getattr(r, "adverse_late_pays", None)
        ]
        self.assertTrue(rows)
        for row in rows:
            for item in row.adverse_late_pays:
                self.assertEqual(item.account_status, "Open")

    def test_collections_are_annotated_separately_from_late_pays(self):
        """The single-user page must annotate both kinds, not just late pays.
        Kept as separate attributes because the two are different facts for a
        rep -- a late payment on a live account is not a charge-off -- and
        merging them would only force a template to sort them out by kind.
        """
        for row in self._revolving_rows():
            self.assertEqual(list(getattr(row, "adverse_collections", [])), [])

    def test_an_attached_collection_renders_in_its_row_panel(self):
        """THE GAP THIS PAGE WOULD HAVE FALLEN INTO. Filtering the
        person-level block to unattached items removes an attached charge-off
        from the only block this page had -- and unlike the household page,
        there is no badge column here to put it in. Without the collection
        line in the shared row panel, the charge-off renders NOWHERE: the page
        shows an ordinary account and the count on the card above it no longer
        has anything to point at.
        """
        token = "row-token-96000-collector-one"
        SoftPullEntry.objects.create(
            user_id=self.user_id,
            user_fin_id=_current_financial_status_id(self.user_id),
            category="revolving",
            lender="Sample Collector One",
            balance_amount=Decimal("1234.00"),
            payment_amount=Decimal("35.00"),
            flag_for_including=True,
            client_token=token,
        )
        SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            kind=SoftPullAdverseItem.Kind.COLLECTION,
            lender="Sample Collector One",
        ).update(matched_client_token=token)

        html = self._render().content.decode()
        self.assertIn("Collection / charge-off", html)
        # Once, not twice -- the row panel now, the person-level block no
        # longer. Two occurrences reads as two charge-offs at one lender.
        self.assertEqual(html.count("Collection account."), 1)

    def test_a_hand_entered_row_gets_no_collection_either(self):
        """The null-token trap applies to collections identically: a
        hand-entered row's client_token is None and an unattached
        collection's matched_client_token is None, so a naive join staples
        someone's charge-off onto a debt the client typed in by hand."""
        hand = [
            r for r in self._installment_rows() if r.lender == self.hand_entered_lender
        ]
        self.assertEqual(len(hand), 1)
        self.assertEqual(list(getattr(hand[0], "adverse_collections", [])), [])

    def test_unmatched_items_do_not_staple_onto_a_hand_entered_row(self):
        """THE TRAP, in its single-user form. A saved row's client_token is
        None for every hand-entered (non-Pre-Fi) row, and matched_client_token
        is None BY DESIGN for a closed account or an ambiguous lender match --
        both sides of the join are legitimately null. A naive token join
        treats None == None as a match and staples the closed account, both
        SAMPLE DUPE BANK candidates and the rest onto a debt the client typed
        in by hand, showing a rep a delinquency on an account that has none.
        """
        hand = [
            r for r in self._installment_rows() if r.lender == self.hand_entered_lender
        ]
        self.assertEqual(len(hand), 1)
        self.assertEqual(list(getattr(hand[0], "adverse_late_pays", [])), [])

    def test_the_panel_renders_under_its_row(self):
        # Asserted on the panel ELEMENT, for two reasons. The words "late
        # payment" appear in the page's JavaScript ("Calculate payment
        # amount"), and the bare class name appears in the shared stylesheet
        # on every render -- so either would match whether the panel rendered
        # or not.
        html = self._render().content.decode()
        self.assertIn('<div class="softpull-adverse-rowpanel">', html)
        self.assertIn("SAMPLE AGGREGATE CU", html)

    def test_a_truncated_count_renders_as_n_plus(self):
        """`N+` when the report truncated the list. A bare N states a total
        the report never gave."""
        SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            matched_client_token=self.row_token,
        ).update(event_count=3, events_truncated=True)
        self.assertIn("3+ late payment", self._render().content.decode())

    def test_an_untruncated_count_renders_exactly(self):
        SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            matched_client_token=self.row_token,
        ).update(event_count=3, events_truncated=False)
        html = self._render().content.decode()
        self.assertIn("3 late payments", html)
        self.assertNotIn("3+ late payment", html)

    def test_a_dated_row_with_no_readable_month_does_not_claim_two_years(self):
        """Three states, not two. latest_event_month is None for BOTH an
        aggregate row (the report gave no dates) and a dated row whose months
        failed to parse (the report gave a date we could not read).
        Collapsing them states a false recency for a delinquency that may be
        weeks old."""
        SoftPullAdverseItem.objects.filter(
            user_id=self.user_id,
            matched_client_token=self.row_token,
        ).update(history_shape="dated", latest_event_month=None)
        html = self._render().content.decode()
        self.assertIn("date not readable", html)

    def test_a_row_with_no_adverse_items_renders_no_panel(self):
        html = self._render_clean().content.decode()
        self.assertNotIn('<div class="softpull-adverse-rowpanel">', html)
