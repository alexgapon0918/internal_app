"""Persistence and display tests for Pre-Fi adverse credit.

All fixture text is SYNTHETIC. No value from a real consumer's credit report
may be added here.
"""

from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import InternalUser
from sales_app.models import (
    Household,
    PreFiPrequalification,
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


class TestPersistAdverse(TestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")

    def test_writes_items_and_summary(self):
        _persist_adverse(
            user_id=901, user_fin_id=11, prequalification_id=5, report_text=self.text,
            rows=[],
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="late_pay").count(), 6
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="collection").count(), 3
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="credit_factor").count(), 3
        )
        summary = SoftPullCreditSummary.objects.get(user_id=901, user_fin_id=11)
        self.assertEqual(summary.late_pay_2yr, 7)

    def test_a_repull_replaces_and_does_not_accumulate(self):
        """Re-pulls replace. No growing archive of a consumer's delinquency."""
        for _ in range(2):
            _persist_adverse(
                user_id=902, user_fin_id=12, prequalification_id=6,
                report_text=self.text, rows=[],
            )
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=902).count(), 12)
        self.assertEqual(SoftPullCreditSummary.objects.filter(user_id=902).count(), 1)

    def test_a_repull_does_not_touch_another_persons_items(self):
        _persist_adverse(user_id=903, user_fin_id=13, prequalification_id=7,
                         report_text=self.text, rows=[])
        _persist_adverse(user_id=904, user_fin_id=14, prequalification_id=8,
                         report_text=self.text, rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=903).count(), 12)

    def test_no_financial_status_writes_nothing_and_does_not_raise(self):
        _persist_adverse(user_id=905, user_fin_id=None, prequalification_id=9,
                         report_text=self.text, rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=905).count(), 0)

    def test_a_clean_report_writes_no_items_but_still_writes_a_summary_row(self):
        _persist_adverse(user_id=906, user_fin_id=15, prequalification_id=10,
                         report_text="REVOLVING ACCOUNTS (OPEN)", rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=906).count(), 0)
        self.assertTrue(SoftPullCreditSummary.objects.filter(user_id=906).exists())

    def test_a_failed_section_does_not_erase_what_was_already_stored(self):
        """THE ONE THAT MATTERS. A re-pull whose parser throws must not delete
        a consumer's previously-stored delinquency and leave a rep looking at
        a zero. Same failure class as the FinancialStatus wipe."""
        from unittest import mock

        _persist_adverse(user_id=907, user_fin_id=16, prequalification_id=11,
                         report_text=self.text, rows=[])
        before = SoftPullAdverseItem.objects.filter(user_id=907, kind="late_pay").count()
        self.assertEqual(before, 6)

        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("boom"),
        ):
            _persist_adverse(user_id=907, user_fin_id=16, prequalification_id=12,
                             report_text=self.text, rows=[])

        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=907, kind="late_pay").count(), 6
        )
        # The sections that DID parse still replaced cleanly.
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=907, kind="collection").count(), 3
        )

    def test_a_failed_summary_does_not_overwrite_a_stored_summary(self):
        from unittest import mock

        _persist_adverse(user_id=908, user_fin_id=17, prequalification_id=13,
                         report_text=self.text, rows=[])
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_alerts_summary",
            side_effect=ValueError("boom"),
        ):
            _persist_adverse(user_id=908, user_fin_id=17, prequalification_id=14,
                             report_text=self.text, rows=[])
        self.assertEqual(
            SoftPullCreditSummary.objects.get(user_id=908).late_pay_2yr, 7
        )

    def test_a_second_summary_row_for_one_person_is_rejected(self):
        """The design guarantees one summary per person per financial_status
        revision. With no DB constraint that rule lived only in ORM logic and
        update_or_create was not actually race-safe."""
        from django.db import IntegrityError

        SoftPullCreditSummary.objects.create(user_id=920, user_fin_id=30)
        with self.assertRaises(IntegrityError):
            SoftPullCreditSummary.objects.create(user_id=920, user_fin_id=30)


class _AdverseHouseholdSeed:
    """Builds a two-member household with adverse items on one side.

    Follows the seeding helper TestHouseholdView (test_household_linking.py)
    uses -- make_client() / _current_financial_status_id() / link_households
    -- rather than writing a second one. FinancialStatus.created_at is a
    DateField (make_client already handles that), purchase_price is non-zero
    there too (calculate_ltv divides by zero otherwise), and the SSL-redirect
    override matches TestHouseholdView's.

    SEEDING THE ATTACH LINK: does not round-trip through _persist_adverse to
    get matching tokens. _persist_adverse is used only to populate realistic
    SoftPullAdverseItem/SoftPullCreditSummary rows from the SYNTHETIC fixture
    (with rows=[], so nothing auto-attaches); the one item that must reach a
    row has its matched_client_token set directly, to equal a client_token
    seeded directly onto a SoftPullEntry row. The attach RULE itself
    (attach_late_pays) is covered by TestPersistAdverse and
    sales_app.tests.test_adverse_credit; what these tests check is that an
    ALREADY-ATTACHED item reaches its row in the household context.

    A plain mixin, not a TestCase: the rendering suites below need this exact
    fixture too, and a second copy of it is how two fixtures drift apart. Each
    concrete class re-declares `databases` and re-applies
    @override_settings(SECURE_SSL_REDIRECT=False), since a mixin that is not
    itself a TestCase cannot carry either.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        # Same auth/OTP boilerplate as TestHouseholdView in
        # test_household_linking.py -- SecurityMiddleware 301s an
        # unauthenticated/non-2FA request before the view ever runs.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.rep = InternalUser.objects.create_user(
            username="rep-adverse@example.com", password="test-pass-12345"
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

        make_client(95000, "John", "Smith", "700 Union St", "92101", "Jane")
        make_client(95001, "Jane", "Smith", "700 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.household = Household.objects.get()

        fin_id = _current_financial_status_id(95000)

        # One Pre-Fi-sourced row on the LOWER user_id (household.active_members
        # orders by user_id, so this is members[0]) carrying the client_token
        # the "Open" SAMPLE AGGREGATE CU late pay will be attached to below.
        self.row_token = "row-token-95000-aggregate-cu"
        SoftPullEntry.objects.create(
            user_id=95000, user_fin_id=fin_id,
            category="revolving", lender="SAMPLE AGGREGATE CU",
            balance_amount=Decimal("1000.00"), payment_amount=Decimal("25.00"),
            flag_for_including=True, client_token=self.row_token,
        )

        # A HAND-ENTERED row: no Pre-Fi pull produced it, so client_token is
        # never set -- exactly the shape of 100% of non-Pre-Fi production
        # rows. Used by the null-token regression test below.
        self.hand_entered_lender = "HAND ENTERED PERSONAL LOAN"
        SoftPullEntry.objects.create(
            user_id=95001, user_fin_id=_current_financial_status_id(95001),
            category="installment", lender=self.hand_entered_lender,
            balance_amount=Decimal("500.00"), payment_amount=Decimal("50.00"),
            flag_for_including=True,
        )

        # rows=[] on purpose: attach_late_pays cannot match anything against
        # an empty tradeline list, so every item lands with
        # matched_client_token=None exactly as _persist_adverse leaves it for
        # a closed account or an ambiguous match. That is also SoftPullAdverseItem's
        # documented default state, and it is the state the null-token
        # regression test below depends on.
        text = FIXTURE.read_text(encoding="utf-8")
        _persist_adverse(
            user_id=95000, user_fin_id=fin_id, prequalification_id=101,
            report_text=text, rows=[],
        )

        # Attach the one late pay whose account the fixture states is Open
        # ("Lates +2yr: 2/30, 1/60 SAMPLE AGGREGATE CU Open") to the row
        # seeded above. Every other late pay -- including the CLOSED one and
        # the two-candidate SAMPLE DUPE BANK pair -- keeps matched_client_token
        # =None, which is the normal, by-design state per the model's
        # help_text, not an error.
        SoftPullAdverseItem.objects.filter(
            user_id=95000, kind=SoftPullAdverseItem.Kind.LATE_PAY,
            lender="SAMPLE AGGREGATE CU",
        ).update(matched_client_token=self.row_token)

    def _render(self):
        return self.client.get(
            reverse("household_view", args=[self.household.id])
        )

    def _render_clean(self):
        """A SECOND household, soft-pull data on file, no adverse items.

        It has to be a second household: a clean member cannot be asserted
        against the page built by _render(), because that response also
        carries the member who has six late pays, so assertNotIn over its
        HTML could never pass however the template behaved.
        """
        make_client(95010, "Ann", "Jones", "701 Union St", "92101", "Bob")
        make_client(95011, "Bob", "Jones", "701 Union St", "92101", "Ann")
        call_command("link_households", stdout=StringIO())
        clean = Household.objects.exclude(id=self.household.id).get()
        # Soft-pull data but no adverse items -- "we pulled and found none" is
        # the case that must show neither line, not "we never pulled".
        for user_id, lender in (
            (95010, "SAMPLE CLEAN CU"), (95011, "SAMPLE CLEAN BANK"),
        ):
            SoftPullEntry.objects.create(
                user_id=user_id, user_fin_id=_current_financial_status_id(user_id),
                category="revolving", lender=lender,
                balance_amount=Decimal("100.00"), payment_amount=Decimal("10.00"),
                flag_for_including=True,
            )
        return self.client.get(reverse("household_view", args=[clean.id]))


@override_settings(SECURE_SSL_REDIRECT=False)
class TestHouseholdAdverseContext(_AdverseHouseholdSeed, TestCase):
    databases = ["default", "for_auth"]

    def test_member_card_counts_are_two_separate_figures(self):
        """A late payment on a live account and an account written off years
        ago are different facts. The Figma merged them into one number."""
        context = self._render().context["members"][0]
        self.assertEqual(context["late_pay_count"], 6)
        self.assertEqual(context["collection_count"], 3)
        self.assertNotIn("adverse_count", context)

    def test_repeated_lenders_within_a_kind_count_separately(self):
        """Three charge-offs at one lender are three accounts, not one."""
        context = self._render().context["members"][0]
        self.assertEqual(context["collection_count"], 3)

    def test_attached_items_reach_their_row(self):
        rows = self._render().context["profile"]["rows"]
        attached = [r for r in rows if r.get("adverse_late_pays")]
        self.assertTrue(attached)
        for row in attached:
            for item in row["adverse_late_pays"]:
                self.assertEqual(item.account_status, "Open")

    def test_unattached_items_appear_only_in_the_person_level_list(self):
        context = self._render().context["members"][0]
        lenders = [i.lender for i in context["unattached_late_pays"]]
        self.assertIn("SAMPLE CLOSED TRAP", lenders)
        self.assertIn("SAMPLE DUPE BANK", lenders)

    def test_collections_reach_the_member_context(self):
        context = self._render().context["members"][0]
        self.assertEqual(len(context["collections"]), 3)
        self.assertEqual(context["summary"].late_pay_2yr, 7)

    def test_credit_factors_do_not_reach_the_member_context(self):
        """No page reads them, so the view stops carrying them. The parser and
        _persist_adverse still produce and store the rows."""
        self.assertNotIn("credit_factors", self._render().context["members"][0])

    def test_unmatched_adverse_items_do_not_staple_onto_a_hand_entered_row(self):
        """THE TRAP. A row source's client_token is None for every
        hand-entered row, and matched_client_token is None BY DESIGN for a
        closed account or an ambiguous lender match (see the model's
        help_text) -- both sides of the join are legitimately null. A
        naive token-keyed join treats None == None as a match and staples
        every unattached adverse item (setUp leaves five: the closed
        account, both SAMPLE DUPE BANK candidates, etc.) onto every
        hand-entered row in the household, showing a rep someone else's
        charge-off against a debt the client typed in by hand.

        This is exactly what `if source.get("client_token")` in the row
        loop's row_tokens construction guards against. Confirmed this test
        fails without that guard: with the filter removed, row_tokens
        includes None (since the hand-entered row's only source has
        client_token=None) and every unmatched item -- also
        matched_client_token=None -- matches it, so this row's
        adverse_late_pays becomes non-empty.
        """
        rows = self._render().context["profile"]["rows"]
        hand_entered = [
            r for r in rows if r["lender"] == self.hand_entered_lender
        ]
        self.assertEqual(len(hand_entered), 1)
        self.assertEqual(hand_entered[0].get("adverse_late_pays"), [])

    def test_adverse_items_do_not_leak_across_financial_status_revisions(self):
        """SoftPullAdverseItem is scoped by user_id AND user_fin_id, same as
        soft_pull_entries (see _soft_pull_entries_for's docstring: 3,271
        production clients carry more than one financial_status row).
        Selecting on user_id alone would union every revision's adverse
        items into one inflated count, contradicting the entries and totals
        this same page shows for that revision.
        """
        from sales_app.models import FinancialStatus

        stale_fin = FinancialStatus.objects.create(
            user_id=95000, wife_husband_names="Jane", created_at="2020-01-01",
            new_term_with_goodloan=180, level=1,
        )
        _persist_adverse(
            user_id=95000, user_fin_id=stale_fin.financial_status_id,
            prequalification_id=102, report_text=FIXTURE.read_text(encoding="utf-8"),
            rows=[],
        )

        context = self._render().context["members"][0]
        # Still 6, not 12 -- the stale revision's items must not be counted.
        self.assertEqual(context["late_pay_count"], 6)
        self.assertEqual(context["collection_count"], 3)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestMemberCardRendering(_AdverseHouseholdSeed, TestCase):
    """What the member card actually puts in front of a rep."""

    databases = ["default", "for_auth"]

    def test_both_counts_render(self):
        html = self._render().content.decode()
        self.assertIn("6 Accounts With Adverse Payment History", html)
        self.assertIn("3 Collections / Charge-Offs", html)

    def test_a_clean_member_shows_neither_line(self):
        html = self._render_clean().content.decode()
        self.assertNotIn("Accounts With Adverse Payment History", html)
        self.assertNotIn("Collections / Charge-Offs", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render().content.decode())

    def test_an_unreported_count_does_not_render_as_a_confirmed_zero(self):
        """default_if_none, NOT default. `default:"0"` fires on None as well
        as 0, so a count the report never stated would print as a confirmed
        zero. None means "not reported"; 0 means "reported as none". Only one
        of those is ours to claim."""
        SoftPullCreditSummary.objects.filter(user_id=95000).update(
            late_pay_2yr=None, late_pay_2yr_plus=None,
            collections_open=None, collections_closed=None,
        )
        html = self._render().content.decode()
        self.assertIn("Late pays: &mdash; in last 2 years", html)
        self.assertNotIn("Late pays: 0 in last 2 years", html)

    def test_a_reported_zero_still_renders_as_zero(self):
        """The other half of the same rule: a count the report DID state as
        zero must not be suppressed into a dash."""
        SoftPullCreditSummary.objects.filter(user_id=95000).update(late_pay_2yr=0)
        self.assertIn("Late pays: 0 in last 2 years", self._render().content.decode())

    def test_a_failed_section_says_so_instead_of_reading_as_clean(self):
        """A section whose parser threw has NO trustworthy data. Rendering
        nothing there reads as "this person is clean" -- the same false claim
        as printing a zero."""
        SoftPullCreditSummary.objects.filter(user_id=95000).update(
            parse_failed_sections="late_pays"
        )
        html = self._render().content.decode()
        self.assertIn("Could not read part of this credit report", html)
        # Parenthesised, not bare: "late payments" on its own is already on
        # this page (a row panel prints "3 late payments"), so a bare
        # assertIn would pass however the warning rendered.
        self.assertIn("(late payments)", html)

    def test_the_warning_names_the_section_in_english_not_in_column_values(self):
        """`late_pays` is a database value. A rep reads this line mid-call."""
        SoftPullCreditSummary.objects.filter(user_id=95000).update(
            parse_failed_sections="late_pays"
        )
        html = self._render().content.decode()
        self.assertIn("late payments", html)
        self.assertNotIn("late_pays", html)

    def test_several_failed_sections_render_as_a_readable_list(self):
        SoftPullCreditSummary.objects.filter(user_id=95000).update(
            parse_failed_sections="late_pays,collections,summary"
        )
        html = self._render().content.decode()
        self.assertIn(
            "(late payments, collections and charge-offs, the report summary)",
            html,
        )

    def test_an_unrecognised_section_still_appears(self):
        """A section we cannot NAME is still one we could not READ. Dropping
        it restores the exact false-clean reading this warning exists to
        prevent."""
        SoftPullCreditSummary.objects.filter(user_id=95000).update(
            parse_failed_sections="late_pays,public_records"
        )
        html = self._render().content.decode()
        self.assertIn("(late payments, public_records)", html)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestRowPanelRendering(_AdverseHouseholdSeed, TestCase):
    """The per-account panel under a row.

    The mixin attaches only the undated aggregate item. This suite needs one
    of every SHAPE on a row, so it attaches the truncated item and a dated,
    untruncated one as well -- each selected by shape with .get(), so a
    fixture change fails loudly here rather than quietly making an assertion
    vacuous. Attachment itself is exercised by TestPersistAdverse and
    sales_app.tests.test_adverse_credit; what this suite renders is an
    already-attached item.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        super().setUp()
        late_pays = SoftPullAdverseItem.objects.filter(
            user_id=95000, kind=SoftPullAdverseItem.Kind.LATE_PAY
        )
        fin_id = _current_financial_status_id(95000)
        shapes = {
            # ",..." in the report: the count is a FLOOR, so it must render "N+".
            "truncated": late_pays.get(events_truncated=True),
            # A dated shape with exactly two events, so its rendered count is
            # "2 late payments" -- the same number the truncated one carries,
            # which is the point: "2 late payments" must not be satisfiable by
            # a substring of "2+ late payments".
            "dated": late_pays.get(
                events_truncated=False,
                latest_event_month__isnull=False,
                event_count=2,
            ),
        }
        for name, item in shapes.items():
            token = f"row-token-95000-{name}"
            SoftPullEntry.objects.create(
                user_id=95000, user_fin_id=fin_id, category="revolving",
                lender=item.lender, balance_amount=Decimal("2000.00"),
                payment_amount=Decimal("50.00"), flag_for_including=True,
                client_token=token,
            )
            late_pays.filter(pk=item.pk).update(matched_client_token=token)

    def test_a_truncated_count_renders_as_n_plus(self):
        """The report ended that list with a literal ',...'. Printing '2'
        would state a total the report never gave."""
        html = self._render().content.decode()
        self.assertIn("2+ late payments", html)

    def test_an_untruncated_count_renders_exactly(self):
        self.assertIn("2 late payments", self._render().content.decode())

    def test_the_undated_shape_shows_no_month_and_no_trajectory(self):
        """'Lates +2yr: 2/30, 1/60' carries no dates. Inventing an order is
        the month-grid error at lower resolution."""
        html = self._render().content.decode()
        self.assertIn("over 2 years ago", html)
        self.assertNotIn("Latest late: None", html)

    def test_no_month_grid_and_no_on_time_count_anywhere(self):
        """Both would be our inference presented as bureau-reported history."""
        html = self._render().content.decode()
        for forbidden in ("On-Time", "Months Reported", "History Start", "month-cell"):
            self.assertNotIn(forbidden, html)

    def test_the_report_s_own_left_column_is_shown_verbatim(self):
        """The audit trail behind every number on the line above it."""
        self.assertIn(
            "Lates +2yr: 2/30, 1/60", self._render().content.decode()
        )

    def test_a_row_with_no_adverse_items_renders_no_panel(self):
        """Three items are attached and the household holds more rows than
        that, so a panel per row -- or a panel carrying another row's items --
        shows up here as the wrong count."""
        html = self._render().content.decode()
        # Household is now rendered using the soft-pull div-based panel
        # component, so the expected wrapper is no longer the legacy <tr>.
        self.assertEqual(html.count('<div class="softpull-adverse-rowpanel">'), 3)

    def test_a_dated_row_with_no_readable_month_does_not_claim_two_years(self):
        """THE BUG A FINAL CROSS-CUTTING REVIEW FOUND. latest_event_month is
        None for two unrelated reasons: the aggregate shape (the report
        itself gives no dates -- "over 2 years ago" is then a fact the report
        stated) and a dated shape whose only month failed _safe_date (a
        pypdf-misread digit, which adverse.py's docstring calls routine, not
        exotic -- the event could be weeks old). Rendering both as "over 2
        years ago" states a false recency for a delinquency that may be
        current. history_shape is the only field that tells them apart, and
        the template must key off it, not off latest_event_month alone.
        """
        fin_id = _current_financial_status_id(95000)
        token = "row-token-95000-unreadable-date"
        SoftPullEntry.objects.create(
            user_id=95000, user_fin_id=fin_id, category="revolving",
            lender="SAMPLE UNREADABLE DATE", balance_amount=Decimal("2000.00"),
            payment_amount=Decimal("50.00"), flag_for_including=True,
            client_token=token,
        )
        SoftPullAdverseItem.objects.create(
            user_id=95000, user_fin_id=fin_id,
            kind=SoftPullAdverseItem.Kind.LATE_PAY,
            lender="SAMPLE UNREADABLE DATE", account_status="Open",
            detail="30 - 13/26", worst_severity_days=30,
            history_shape="dated", latest_event_month=None,
            event_count=1, events_truncated=False,
            matched_client_token=token,
        )
        html = self._render().content.decode()
        # NOT a blanket assertNotIn: this mixin's setUp also attaches the
        # genuinely-undated SAMPLE AGGREGATE CU item, whose row legitimately
        # renders "over 2 years ago" elsewhere on this same page -- a page
        # holds every row for both spouses at once. The count must stay at
        # that one legitimate occurrence; a second occurrence means THIS row
        # (dated shape, unreadable month) claimed the same fact wrongly.
        self.assertEqual(html.count("over 2 years ago"), 1)
        self.assertIn("date not readable", html)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestCollectionsBlockRendering(_AdverseHouseholdSeed, TestCase):
    """The person-level block for adverse items that attach to no open row.

    On the real FICO 500 specimen EVERY late-pay row sat on a CLOSED account,
    so nothing attached to any tradeline and a page that only decorated open
    rows showed a borrower with thousands in unpaid collections as clean.
    This block is the reason the feature works for the people it matters
    most for.
    """

    databases = ["default", "for_auth"]

    def test_collections_render_with_lender_remark_and_balance(self):
        html = self._render().content.decode()
        self.assertIn("Sample Collector One", html)
        self.assertIn("Collection account.", html)
        self.assertIn("1,234", html)

    def test_credit_factors_are_not_shown(self):
        """Removed from the page 2026-08-07 at Zaur's call -- the bureau's
        reason codes are not something a rep uses on a call. Still parsed and
        still written to soft_pull_adverse_items, so nothing is lost if they
        are wanted back; they simply have no reader."""
        html = self._render().content.decode()
        self.assertNotIn("Credit Factors", html)
        self.assertNotIn("3 Rev Lates in 12-24 mo", html)
        self.assertNotIn("$4321 Unpaid Collection(s)", html)

    def test_unattached_late_pays_render_here(self):
        html = self._render().content.decode()
        self.assertIn("SAMPLE CLOSED TRAP", html)

    def test_a_clean_member_renders_no_block(self):
        self.assertNotIn(
            "Collections &amp; Charge-Offs", self._render_clean().content.decode()
        )

    def test_a_truncated_unattached_count_renders_as_n_plus(self):
        """The report ended that list with a literal ',...', so the count is a
        FLOOR. This block must obey the same rule the row panel does."""
        SoftPullAdverseItem.objects.filter(
            user_id=95000, kind=SoftPullAdverseItem.Kind.LATE_PAY,
            events_truncated=True,
        ).update(matched_client_token=None)
        html = self._render().content.decode()
        self.assertIn("2+ late payments", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render().content.decode())


@override_settings(SECURE_SSL_REDIRECT=False)
class TestCollectionRowBadge(_AdverseHouseholdSeed, TestCase):
    """A charge-off the bureau still reports OPEN, shown ON its account row.

    Until this landed, _persist_adverse attached late pays to their row and
    left every collection unattached, so a charged-off account the report ALSO
    listed in an open accounts section showed a rep an ordinary-looking row
    with the charge-off buried in a block further down the page. The badge and
    the red lender name are what close that gap.

    Seeded the way the mixin seeds its late-pay attach -- a row with a token,
    and the item's matched_client_token set to equal it. The attach RULE is
    covered by TestAttachCollectionsRule in test_prefi_adverse.py; what this
    class checks is that an ALREADY-ATTACHED collection reaches its row, and
    that it then stops being printed twice.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        super().setUp()
        # "Sample Collector One Collection account. 2025 OPEN $1,234" is the
        # fixture's one OPEN collection. It carries no late pay, which is the
        # point: the row must go adverse on the charge-off alone.
        self.collection_token = "row-token-95000-collector-one"
        SoftPullEntry.objects.create(
            user_id=95000, user_fin_id=_current_financial_status_id(95000),
            category="revolving", lender="Sample Collector One",
            balance_amount=Decimal("1234.00"), payment_amount=Decimal("35.00"),
            flag_for_including=True, client_token=self.collection_token,
        )
        SoftPullAdverseItem.objects.filter(
            user_id=95000, kind=SoftPullAdverseItem.Kind.COLLECTION,
            lender="Sample Collector One",
        ).update(matched_client_token=self.collection_token)

    def test_the_row_carries_a_collection_badge(self):
        self.assertIn(
            "household-status--collection", self._render().content.decode()
        )
        self.assertIn("Collection Account", self._render().content.decode())

    def test_the_badge_count_matches_the_attached_collections(self):
        """One attached collection, one badge. A second occurrence would mean
        the badge is rendering per row rather than per attached item, which is
        how one account's charge-off ends up displayed against another."""
        html = self._render().content.decode()
        self.assertEqual(html.count("household-status--collection"), 1)

    def test_a_collection_alone_makes_the_row_adverse(self):
        """The red lender name must not depend on the row ALSO carrying late
        pays. Before this, household-row-adverse keyed off late pays only, so
        a charged-off account rendered in ordinary black."""
        rows = self._household_rows()
        collector = [r for r in rows if r["lender"] == "Sample Collector One"]
        self.assertEqual(len(collector), 1)
        self.assertEqual(collector[0]["adverse_late_pays"], [])
        self.assertEqual(len(collector[0]["adverse_collections"]), 1)

    def test_an_attached_collection_is_printed_exactly_once(self):
        """One account, one appearance. Printing it in the row panel AND in
        the person-level block reads as two charge-offs at one lender -- the
        same class of false claim as an invented count, and on a number a rep
        quotes out loud.

        Exactly once, not zero: the remark, balance and age move to the row
        panel rather than disappearing. Asserting zero here is how filtering
        the block turns an attached charge-off invisible.
        """
        html = self._render().content.decode()
        self.assertEqual(html.count("Collection account."), 1)

    def test_the_attached_collection_keeps_its_balance_and_age(self):
        """The badge says only WHICH account. The vendor-stated figures still
        have to reach the page, or attaching one costs the rep the facts."""
        html = self._render().content.decode()
        self.assertIn("Collection / charge-off", html)
        self.assertIn("opened 2025", html)
        self.assertIn("1,234", html)

    def test_an_unattached_collection_still_renders_in_the_block_below(self):
        """The regression that matters most here. Filtering the block to
        unattached items must not empty it -- for the FICO 500 borrower whose
        adverse accounts are ALL closed, this block is the only record they
        get, and every one of their collections is unattached by rule 1."""
        html = self._render().content.decode()
        self.assertIn("Sample Charge Off Co", html)
        self.assertIn("Charged off account.", html)

    def test_the_person_level_count_still_counts_every_collection(self):
        """The card's count is of the person's charge-offs, not of the ones
        the page managed to hang off a row. Attaching one must not lower it."""
        self.assertIn("3 Collections / Charge-Offs", self._render().content.decode())

    def _household_rows(self):
        response = self._render()
        return [
            row
            for group in response.context["category_groups"]
            for row in group["rows"]
        ]


@override_settings(SECURE_SSL_REDIRECT=False)
class TestEmptyStateCopy(_AdverseHouseholdSeed, TestCase):
    """A member with adverse items but NO saved SoftPullEntry rows.

    Persisting adverse items at PULL time creates a state the old copy
    misread. `has_data` means SAVED rows, and prefi_prequalify deliberately
    never writes tradelines -- so a person can carry a red late-payment count
    while has_data is False. The old copy called that "No soft-pull data",
    flatly contradicting the count sitting directly above it, and told the rep
    to "Run Pre-Fi", which buys a second credit inquiry and still saves
    nothing. Household 1 in production is exactly this shape: two Success
    pulls minutes apart, zero saved rows.

    Each helper builds its OWN household. Neither state can be asserted
    against the mixin's household, which has saved rows on both sides.
    """

    databases = ["default", "for_auth"]

    def _seed_pair(self, first_id, second_id, address):
        make_client(first_id, "Carl", "Reyes", address, "92101", "Dana")
        make_client(second_id, "Dana", "Reyes", address, "92101", "Carl")
        call_command("link_households", stdout=StringIO())
        # Selected by member, not by exclude(...).get(): more than one extra
        # household exists by the time a helper runs.
        return Household.objects.get(
            members__user_id=first_id, members__unlinked_at__isnull=True
        )

    def _seed_pull(self, user_id, prequalification_id, status="Success"):
        """A consent/pull record and nothing else -- no tradelines.

        This is what prefi_prequalify actually leaves behind: a
        PreFiPrequalification row (and adverse items), while
        soft_pull_entries stays empty until a rep clicks Save.

        `status` is a parameter because prefi_prequalify's _record() files a
        row for EVERY outcome, Failure and Unauthorized included.
        """
        PreFiPrequalification.objects.create(
            user_id=user_id, requested_by="rep-adverse@example.com",
            consent_ip="127.0.0.1", consent_date=timezone.now(),
            disclaimer_version="v3", prequalification_id=prequalification_id,
            status=status, fico_score=500 if status == "Success" else None,
        )

    def _render_pulled_not_saved(self):
        household = self._seed_pair(95020, 95021, "702 Union St")
        self._seed_pull(95020, 201)
        self._seed_pull(95021, 202)
        _persist_adverse(
            user_id=95020, user_fin_id=_current_financial_status_id(95020),
            prequalification_id=201,
            report_text=FIXTURE.read_text(encoding="utf-8"), rows=[],
        )
        return self.client.get(reverse("household_view", args=[household.id]))

    def _render_never_pulled(self):
        household = self._seed_pair(95030, 95031, "703 Union St")
        return self.client.get(reverse("household_view", args=[household.id]))

    def _render_pull_failed(self):
        household = self._seed_pair(95040, 95041, "704 Union St")
        for user_id in (95040, 95041):
            self._seed_pull(user_id, None, status="Failure")
        return self.client.get(reverse("household_view", args=[household.id]))

    def test_a_pulled_but_unsaved_member_is_not_called_no_data(self):
        html = self._render_pulled_not_saved().content.decode()
        self.assertNotIn("No soft-pull data", html)
        self.assertIn("Pulled, not saved", html)

    def test_that_member_still_shows_their_adverse_counts(self):
        """The red count and the empty state must not contradict each other."""
        html = self._render_pulled_not_saved().content.decode()
        self.assertIn("Accounts With Adverse Payment History", html)

    def test_the_copy_names_save_not_just_run_pre_fi(self):
        """Running Pre-Fi does not persist tradelines -- a rep must click Save.
        The old sentence sent reps back to re-pull, costing a second inquiry."""
        html = self._render_pulled_not_saved().content.decode()
        self.assertIn("Save", html)

    def test_a_never_pulled_member_still_says_no_soft_pull_data(self):
        html = self._render_never_pulled().content.decode()
        self.assertIn("No soft-pull data", html)

    def test_a_never_pulled_pair_is_told_linking_moves_no_data(self):
        """All 15,584 households were linked in bulk and most render this
        state. Correct behaviour that reads like a bug, so the page says so."""
        html = self._render_never_pulled().content.decode()
        self.assertIn("Linking a household moves no data", html)

    def test_a_failed_pull_is_not_described_as_pulled_not_saved(self):
        """prefi_prequalify's _record() files a consent row for EVERY vendor
        outcome, Failure and Unauthorized included -- that is the point of an
        audit record. So "a row exists" is not "we have this person's credit".

        Reading a failed pull as pulled-not-saved prints "re-running Pre-Fi
        costs another credit inquiry and is not needed" to a rep for whom
        re-running is the only thing that helps, and there is nothing to open
        and save.
        """
        html = self._render_pull_failed().content.decode()
        self.assertNotIn("Pulled, not saved", html)
        self.assertIn("No soft-pull data", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render_pulled_not_saved().content.decode())
