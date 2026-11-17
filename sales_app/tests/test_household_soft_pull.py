"""Tests for the one-click household soft pull.

These need a database (household_members, users), so they are TestCase rather
than SimpleTestCase. Run this module on its own -- the full sales_app suite
never finishes because test_database hangs.
"""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.forms import SoftPullEntryForm
from sales_app.models import (
    FinancialStatus,
    Household,
    HouseholdMember,
    PreFiPrequalification,
    SoftPullEntry,
    Users,
)
from sales_app.views import (
    PREFI_DISCLAIMER_VERSION_HOUSEHOLD,
    PartnerFinancialStatusMissing,
    _apply_soft_pull_row,
    _display_name,
    _household_autosave_allowed,
    _household_partner,
    _persist_partner_rows,
)


def make_user(user_id, first_name, last_name="Tester"):
    return Users.objects.create(
        user_id=user_id, first_name=first_name, last_name=last_name,
        address="14 COPPER LOOP", zip_code=27332,
    )


def make_fin(user_id, home_value=0):
    """A FinancialStatus row for one user.

    created_at, new_term_with_goodloan and level are NOT NULL with no DB
    default, so all three are set explicitly -- the same fixture shape
    test_household_linking.make_client uses. created_at is a DateField, so it
    takes a plain YYYY-MM-DD string; an ISO datetime raises ValidationError.

    home_value defaults to 0, which is fine for the helper-level tests that
    never render a page. Anything that GETs a view must pass a real one:
    get_user_financial_data() feeds purchase_price to calculate_ltv() as the
    divisor, so a zero there is a ZeroDivisionError 500 rather than a
    household assertion (same reason test_household_linking.make_client
    populates it).

    The post_save receiver that recomputes cached savings aborts the
    transaction on a bare test DB, so it is disconnected around the insert.
    """
    from django.db.models.signals import post_save
    from sales_app.signals import financial_status_refresh_cached_savings

    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        return FinancialStatus.objects.create(
            user_id=user_id, level=1, created_at="2026-08-04",
            new_term_with_goodloan=360, home_market_value=home_value,
            purchase_price=home_value,
        )
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )


def link(user_a, user_b):
    household = Household.objects.create()
    HouseholdMember.objects.create(
        household=household, user_id=user_a,
        role=HouseholdMember.Role.PRIMARY,
        link_source=HouseholdMember.LinkSource.AUTO,
    )
    HouseholdMember.objects.create(
        household=household, user_id=user_b,
        role=HouseholdMember.Role.SPOUSE,
        link_source=HouseholdMember.LinkSource.AUTO,
    )
    return household


class TestHouseholdPartner(TestCase):
    def test_partner_is_symmetric(self):
        # role is assigned by user_id order and means nothing financially, so
        # the answer must not depend on which spouse you ask from.
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        household = link(98866, 270845)

        hh_id, partner = _household_partner(98866)
        self.assertEqual(hh_id, household.id)
        self.assertEqual(partner.user_id, 270845)

        hh_id, partner = _household_partner(270845)
        self.assertEqual(hh_id, household.id)
        self.assertEqual(partner.user_id, 98866)

    def test_no_household_returns_none(self):
        make_user(500, "Alone")
        self.assertEqual(_household_partner(500), (None, None))

    def test_an_unlinked_member_has_no_partner(self):
        from django.utils import timezone
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        household = link(98866, 270845)
        HouseholdMember.objects.filter(
            household=household, user_id=270845
        ).update(unlinked_at=timezone.now())
        self.assertEqual(_household_partner(98866), (None, None))

    def test_a_missing_partner_user_row_returns_none(self):
        make_user(98866, "JAMES")
        link(98866, 999999)  # no Users row for 999999
        self.assertEqual(_household_partner(98866), (None, None))

    def test_a_household_with_more_than_two_active_members_returns_none(self):
        # HouseholdMember only has a unique constraint on active user_id, not
        # on household size -- a household of three isn't a pair, and every
        # downstream assumption in this helper needs a pair. Guards against
        # a later "simplify to partner_ids[0]" regression.
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_user(300111, "Extra")
        household = Household.objects.create()
        for user_id, role in (
            (98866, HouseholdMember.Role.PRIMARY),
            (270845, HouseholdMember.Role.SPOUSE),
            (300111, HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=household, user_id=user_id, role=role,
                link_source=HouseholdMember.LinkSource.MANUAL,
            )
        self.assertEqual(_household_partner(98866), (None, None))


class TestAutosaveAuthorisation(TestCase):
    """Without this check, autosave against an arbitrary user_id is a way to
    write soft-pull rows into any client's file."""

    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_user(500, "Stranger")
        self.household = link(98866, 270845)

    def test_the_real_pair_is_allowed(self):
        self.assertTrue(
            _household_autosave_allowed(self.household.id, 98866, 270845)
        )
        self.assertTrue(
            _household_autosave_allowed(self.household.id, 270845, 98866)
        )

    def test_an_unrelated_target_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 500)
        )

    def test_the_same_user_twice_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 98866)
        )

    def test_a_missing_household_id_is_refused(self):
        self.assertFalse(_household_autosave_allowed(None, 98866, 270845))

    def test_an_unknown_household_is_refused(self):
        self.assertFalse(_household_autosave_allowed(999999, 98866, 270845))

    def test_an_unlinked_member_is_refused(self):
        from django.utils import timezone
        HouseholdMember.objects.filter(
            household=self.household, user_id=270845
        ).update(unlinked_at=timezone.now())
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 270845)
        )

    def test_a_non_numeric_on_behalf_of_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, "not-a-number", 270845)
        )

    def test_a_none_on_behalf_of_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, None, 270845)
        )

    def test_a_non_numeric_household_id_is_refused_without_a_db_error(self):
        # Coerced up front rather than left to blow up inside filter(), where
        # the broad except would log "household_members unavailable" -- a
        # missing-table story for what is only a malformed request body.
        for bad in ("not-a-number", [1], {}):
            with self.subTest(household_id=bad):
                self.assertFalse(
                    _household_autosave_allowed(bad, 98866, 270845)
                )

    def test_a_non_scalar_on_behalf_of_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, [98866], 270845)
        )

    def test_a_solo_household_cannot_authorise_itself(self):
        # After the partner is unlinked, exactly one active member (98866)
        # remains. Set equality alone (members == {on_behalf_of,
        # target_user_id}) would be satisfied by on_behalf_of ==
        # target_user_id == 98866, since {98866, 98866} == {98866}. The
        # on_behalf_of == target_user_id guard is what stops a solo household
        # from "authorising" a request against itself.
        from django.utils import timezone
        HouseholdMember.objects.filter(
            household=self.household, user_id=270845
        ).update(unlinked_at=timezone.now())
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 98866)
        )

    def test_three_active_members_is_refused(self):
        # Set equality against exactly two ids is the crux of this function:
        # a household of three active members must never satisfy it, even
        # when both requested ids are genuinely among the three.
        make_user(300111, "Extra")
        HouseholdMember.objects.create(
            household=self.household, user_id=300111,
            role=HouseholdMember.Role.SPOUSE,
            link_source=HouseholdMember.LinkSource.MANUAL,
        )
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 270845)
        )


class TestApplySoftPullRow(TestCase):
    """Newness is derived from entry.pk, so a row with no pk is NEW here."""

    def test_a_new_row_defaults_to_included(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 100, "payment_amount": 25},
            user_id=98866, user_fin_id=1,
        )
        self.assertTrue(entry.flag_for_including)
        self.assertEqual(entry.lender, "AMEX")

    def test_a_new_student_loan_defaults_to_excluded(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "student_loan", "account_name": "NELNET",
             "balance_amount": 100, "payment_amount": 25},
            user_id=98866, user_fin_id=1,
        )
        self.assertFalse(entry.flag_for_including)

    def test_an_explicit_flag_on_a_new_row_beats_the_default(self):
        # new + flag present: the rep can include a student loan up front.
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "student_loan", "account_name": "NELNET",
             "balance_amount": 100, "payment_amount": 25,
             "flag_for_including": True},
            user_id=98866, user_fin_id=1,
        )
        self.assertTrue(entry.flag_for_including)

    def test_an_existing_excluded_row_stays_excluded_on_refresh(self):
        # The bug this fixes: a rep excluded this debt, then a re-pull whose
        # payload omits the flag silently switched it back on.
        existing = SoftPullEntry(id=4171, flag_for_including=False)
        entry = _apply_soft_pull_row(
            existing,
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 200, "payment_amount": 30},
            user_id=98866, user_fin_id=1,
        )
        self.assertFalse(entry.flag_for_including)
        self.assertEqual(entry.balance_amount, 200)

    def test_an_explicit_flag_in_the_payload_still_wins(self):
        existing = SoftPullEntry(id=4171, flag_for_including=False)
        entry = _apply_soft_pull_row(
            existing,
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 200, "payment_amount": 30,
             "flag_for_including": True},
            user_id=98866, user_fin_id=1,
        )
        self.assertTrue(entry.flag_for_including)

    def test_an_existing_student_loan_the_rep_included_survives_a_refresh(self):
        # Mirror of the same bug: the old unconditional default flipped an
        # included student loan back to excluded on every re-pull.
        existing = SoftPullEntry(id=4172, flag_for_including=True)
        entry = _apply_soft_pull_row(
            existing,
            {"category": "student_loan", "account_name": "NELNET",
             "balance_amount": 200, "payment_amount": 30},
            user_id=98866, user_fin_id=1,
        )
        self.assertTrue(entry.flag_for_including)

    def test_a_truthy_string_is_coerced_to_a_real_boolean(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(id=4173, flag_for_including=True),
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 200, "payment_amount": 30,
             "flag_for_including": ""},
            user_id=98866, user_fin_id=1,
        )
        self.assertIs(entry.flag_for_including, False)


class TestApplySoftPullRowNewnessDerivation(TestCase):
    """Pins the entry.pk derivation itself.

    These are the tests that stop someone reverting to an is_new parameter:
    they assert the helper reads newness off the instance, and that the way
    both views build that instance really does leave pk unset.
    """

    def test_a_form_built_like_the_call_sites_yields_an_unsaved_row(self):
        # Both views do `existing or form.save(commit=False)`. If that ever
        # returned a row with a pk, the helper would treat every new row as
        # existing and stop applying the student-loan default.
        form = SoftPullEntryForm({
            "category": "student_loan",
            "balance_amount": 100,
            "payment_amount": 25,
            "lender": "NELNET",
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save(commit=False).pk)

    def test_a_row_with_no_pk_is_treated_as_new(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "student_loan", "account_name": "NELNET",
             "balance_amount": 100, "payment_amount": 25},
            user_id=98866, user_fin_id=1,
        )
        self.assertFalse(entry.flag_for_including)

    def test_a_row_with_a_pk_keeps_its_flag_untouched(self):
        for saved_flag in (True, False):
            with self.subTest(saved_flag=saved_flag):
                entry = _apply_soft_pull_row(
                    SoftPullEntry(id=99, flag_for_including=saved_flag),
                    {"category": "student_loan", "account_name": "NELNET",
                     "balance_amount": 100, "payment_amount": 25},
                    user_id=98866, user_fin_id=1,
                )
                self.assertIs(entry.flag_for_including, saved_flag)


ROW = {
    "category": "revolving", "account_name": "AMEX",
    "balance_amount": 100, "payment_amount": 25,
    "client_token": "tok-1", "source": "prefi",
}

# What to_soft_pull_rows actually emits. It sets flag_for_including on EVERY
# row, on both the tradeline and the property path, so any test about what a
# re-pull does to the rep's decision has to use this shape -- ROW omits the key
# and therefore exercises a payload production never sends.
MAPPED_ROW = dict(ROW, flag_for_including=True)


class TestPersistPartnerRows(TestCase):
    def setUp(self):
        make_user(270845, "Rebecca")
        self.fin = make_fin(270845)

    def test_rows_are_written_under_the_partners_own_ids(self):
        _persist_partner_rows(270845, [ROW])
        entry = SoftPullEntry.objects.get(user_id=270845)
        self.assertEqual(entry.lender, "AMEX")
        self.assertEqual(entry.user_fin_id, self.fin.financial_status_id)

    def test_a_second_pull_refreshes_rather_than_duplicates(self):
        _persist_partner_rows(270845, [ROW])
        _persist_partner_rows(270845, [dict(ROW, balance_amount=175)])
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 1)
        self.assertEqual(
            SoftPullEntry.objects.get(user_id=270845).balance_amount, 175
        )

    def test_a_refresh_keeps_an_exclusion_the_rep_made(self):
        # MAPPED_ROW, not ROW: the vendor mapping puts flag_for_including on
        # every row, so a re-pull always arrives carrying "include this".
        # _apply_soft_pull_row only preserves the stored decision when the key
        # is ABSENT, so on this -- the real -- shape the autosave has to strip
        # the flag itself. With ROW the test passed against a payload
        # production never produces.
        _persist_partner_rows(270845, [MAPPED_ROW])
        SoftPullEntry.objects.filter(user_id=270845).update(
            flag_for_including=False
        )
        _persist_partner_rows(270845, [dict(MAPPED_ROW, balance_amount=175)])
        entry = SoftPullEntry.objects.get(user_id=270845)
        self.assertFalse(entry.flag_for_including)
        # The rest of the row still refreshes -- only the flag is protected.
        self.assertEqual(entry.balance_amount, 175)

    def test_a_refresh_keeps_an_inclusion_the_rep_made(self):
        # The mirror case, and the one that a "just force it off" fix would
        # break: a rep who ticked a student loan on must keep it ticked when
        # the vendor's next report says exclude.
        student = dict(
            MAPPED_ROW, category="student_loan", account_name="NELNET",
            flag_for_including=False,
        )
        _persist_partner_rows(270845, [student])
        SoftPullEntry.objects.filter(user_id=270845).update(
            flag_for_including=True
        )
        _persist_partner_rows(270845, [dict(student, balance_amount=175)])
        self.assertTrue(
            SoftPullEntry.objects.get(user_id=270845).flag_for_including
        )

    def test_a_new_row_still_takes_the_vendors_flag(self):
        # The other half of the rule. Stripping the flag unconditionally would
        # break this: mapping.py sets flag_for_including = balance > 0, so a
        # paid-off account arrives already excluded and must land that way --
        # the default for a new non-student row is True.
        _persist_partner_rows(270845, [
            dict(MAPPED_ROW, client_token="tok-open", account_name="AMEX"),
            dict(MAPPED_ROW, client_token="tok-paid", account_name="CLOSED",
                 balance_amount=0, flag_for_including=False),
        ])
        flags = dict(
            SoftPullEntry.objects.filter(user_id=270845).values_list(
                "lender", "flag_for_including"
            )
        )
        self.assertEqual(flags, {"AMEX": True, "CLOSED": False})

    def test_a_manual_row_is_never_deleted(self):
        SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.fin.financial_status_id,
            category="revolving", lender="HAND ENTERED",
            balance_amount=50, payment_amount=5, source="manual",
        )
        _persist_partner_rows(270845, [ROW])
        self.assertTrue(
            SoftPullEntry.objects.filter(
                user_id=270845, lender="HAND ENTERED"
            ).exists()
        )

    def test_financial_status_changes_only_where_the_report_spoke(self):
        """Only the categories the report carried may move.

        ⚠️ REPLACES test_financial_status_is_never_written (EXSTNGIMPL-330),
        which asserted this path touches FinancialStatus at ALL. That was a
        deliberate decision and it is being reversed on purpose: not writing
        left the partner's stored balance frozen at its bulk-import figure
        while the on-screen spouse's moved to today, which is the two-spouse
        mortgage mismatch this ticket is about.

        The concern behind the old test -- keep the autosave away from the
        table where Save once zeroed a real mortgage -- is preserved, by
        touched_categories rather than by abstinence. So this still snapshots
        the WHOLE row (FinancialStatus has no updated_at) and demands that no
        field HOLDING A REAL VALUE changes unless the report spoke to its
        category.

        Fields that were NULL are allowed to come back as 0. That is not new
        and not this change: _preserve_absent restores an untouched category
        with _num(v) = v or 0, and the rep's own Save path calls the identical
        function with the identical arguments. Asserting NULL here would be
        asserting that the partner path behaves DIFFERENTLY from the self path,
        which is the divergence this ticket is closing.
        """
        FinancialStatus.objects.filter(pk=self.fin.pk).update(
            mortgage_monthly_payment=1234,
            mortgage_overall_balance=300000,
            student_loan_balance=44000,
            auto_loan_total_balance=9000,
        )
        before = dict(FinancialStatus.objects.get(pk=self.fin.pk).__dict__)
        before.pop("_state", None)

        _persist_partner_rows(270845, [ROW])  # one revolving row: 100 / 25

        after = dict(FinancialStatus.objects.get(pk=self.fin.pk).__dict__)
        after.pop("_state", None)

        may_move = {
            "resolving_debt", "resolving_debt_monthly_payment",
            "current_balances", "non_mortgage_heloc_balances",
            "all_balances", "monthly_payment", "data_as_of",
            # Recomputed by the post_save receiver, not by this path.
            "cached_monthly_savings",
        }
        lost = {
            key for key in before
            if before[key] is not None
            and before[key] != after[key]
            and key not in may_move
        }
        self.assertEqual(
            lost, set(),
            msg=f"the partner pull overwrote real values it never spoke to: {lost}",
        )
        # The debts the report said nothing about are still there, to the cent.
        self.assertEqual(after["mortgage_monthly_payment"], 1234)
        self.assertEqual(after["mortgage_overall_balance"], 300000)
        self.assertEqual(after["student_loan_balance"], 44000)
        self.assertEqual(after["auto_loan_total_balance"], 9000)

    def test_every_row_in_a_multi_row_pull_is_written(self):
        # Production never sends a one-row report; this is the only shape that
        # exercises the loop, and the only place the return value is checked
        # against a non-zero count.
        rows = [
            dict(ROW, client_token="tok-1", account_name="AMEX"),
            dict(ROW, client_token="tok-2", account_name="CHASE",
                 category="auto_loan"),
            dict(ROW, client_token="tok-3", account_name="NELNET",
                 category="student_loan"),
        ]
        self.assertEqual(_persist_partner_rows(270845, rows), 3)
        self.assertEqual(
            sorted(
                SoftPullEntry.objects.filter(user_id=270845).values_list(
                    "lender", flat=True
                )
            ),
            ["AMEX", "CHASE", "NELNET"],
        )

    def test_a_tokenless_row_inserts_every_time(self):
        # Pins the known limitation rather than the desired behaviour: the
        # upsert keys off client_token, so a row without one cannot be matched
        # and always inserts. Latent because mapping.py tokens every row it
        # emits -- if that ever stops being true, this test is the tripwire.
        tokenless = dict(ROW)
        tokenless.pop("client_token")
        _persist_partner_rows(270845, [tokenless])
        _persist_partner_rows(270845, [tokenless])
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 2)

    def test_a_partner_with_no_financial_status_raises(self):
        # Deliberately NOT a 0 return. "No financial_status" and "the report
        # had no accounts" are different outcomes -- one needs a rep told about
        # it, the other is normal -- and a shared return value of 0 left the
        # caller unable to tell them apart.
        make_user(700, "NoFin")
        with self.assertRaises(PartnerFinancialStatusMissing):
            _persist_partner_rows(700, [ROW])
        self.assertFalse(SoftPullEntry.objects.filter(user_id=700).exists())

    def test_an_empty_report_writes_nothing_and_does_not_raise(self):
        # The other side of that distinction: zero rows is a perfectly ordinary
        # result and must stay a quiet 0.
        self.assertEqual(_persist_partner_rows(270845, []), 0)
        self.assertFalse(SoftPullEntry.objects.filter(user_id=270845).exists())

    def test_rows_land_on_the_row_the_household_view_actually_reads(self):
        # 3,271 production clients have more than one financial_status row.
        # Writing against any but the LOWEST id saves the rows successfully and
        # still leaves the household view showing nothing, so this asserts
        # through _soft_pull_entries_for rather than on user_fin_id alone.
        from sales_app.views import _soft_pull_entries_for

        later = make_fin(270845)
        self.assertGreater(
            later.financial_status_id, self.fin.financial_status_id
        )
        _persist_partner_rows(270845, [ROW])
        visible = _soft_pull_entries_for(270845)
        self.assertEqual([e.lender for e in visible], ["AMEX"])

    def test_a_failure_partway_through_writes_no_rows_at_all(self):
        # Without the atomic block each save is its own autocommit, so the two
        # rows before the bad one commit and the rest are lost. The partner
        # then holds a partial debt list that the household view renders as
        # complete -- an understated balance on a record no rep reviews.
        # balance_amount=-1 violates the softpull_nonnegative_amounts check
        # constraint, standing in for the real-world versions: a lender name
        # over the 100-char column, a decimal overflow, a dropped connection.
        rows = [
            dict(ROW, client_token="tok-1", account_name="FIRST"),
            dict(ROW, client_token="tok-2", account_name="SECOND"),
            dict(ROW, client_token="tok-bad", account_name="BAD",
                 balance_amount=-1),
            dict(ROW, client_token="tok-4", account_name="FOURTH"),
        ]
        with self.assertRaises(IntegrityError):
            _persist_partner_rows(270845, rows)
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 0)

    def test_a_non_database_failure_partway_through_writes_nothing(self):
        # The companion to the check-constraint test, and the one that shows
        # the partial write directly. A DB error poisons the surrounding test
        # transaction, so the rows-already-committed state is unobservable
        # there; a plain Python failure leaves the connection healthy, so the
        # count below really does read what survived. Without the atomic block
        # this returns 2 -- two debts on the partner's file, presented as the
        # whole list.
        from unittest.mock import patch

        real_apply = _apply_soft_pull_row
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 3:
                raise ValueError("pull interrupted")
            return real_apply(*args, **kwargs)

        rows = [
            dict(ROW, client_token=f"tok-{i}", account_name=f"BANK{i}")
            for i in range(4)
        ]
        with patch("sales_app.views._apply_soft_pull_row", side_effect=flaky):
            with self.assertRaises(ValueError):
                _persist_partner_rows(270845, rows)
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 0)

    def test_a_failure_partway_through_rolls_back_updates_too(self):
        # The upsert half of the same guarantee: a refresh that dies midway
        # must not leave some rows on the new pull's figures and some on the
        # old, which would be a silently inconsistent file rather than an
        # obviously failed one.
        _persist_partner_rows(270845, [ROW])
        with self.assertRaises(IntegrityError):
            _persist_partner_rows(270845, [
                dict(ROW, balance_amount=175),
                dict(ROW, client_token="tok-bad", account_name="BAD",
                     balance_amount=-1),
            ])
        entry = SoftPullEntry.objects.get(user_id=270845)
        self.assertEqual(entry.balance_amount, 100)
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 1)

    def test_another_users_row_with_the_same_token_is_never_touched(self):
        # The upsert looks up by client_token. Tokens are only unique within a
        # report, so the user_id half of that filter is the only thing stopping
        # one client's pull from overwriting another client's debt row.
        make_user(98866, "JAMES")
        other_fin = make_fin(98866)
        other = SoftPullEntry.objects.create(
            user_id=98866, user_fin_id=other_fin.financial_status_id,
            category="revolving", lender="THEIR CARD",
            balance_amount=900, payment_amount=90,
            source="prefi", client_token="tok-1",
        )
        _persist_partner_rows(270845, [ROW])
        other.refresh_from_db()
        self.assertEqual(other.lender, "THEIR CARD")
        self.assertEqual(other.balance_amount, 900)
        self.assertEqual(other.user_id, 98866)
        self.assertEqual(
            SoftPullEntry.objects.filter(user_id=270845).count(), 1
        )

    def test_the_partners_financial_status_is_recomputed(self):
        """A partner pull moves the partner's stored totals, not just their rows.

        EXSTNGIMPL-330. Until 2026-09-10 this path deliberately never touched
        FinancialStatus, while the rep's own Save path did. So a one-click
        household pull refreshed the on-screen spouse's balance and left the
        partner's at its bulk-import figure -- widening the very gap between two
        spouses' mortgage balances that this ticket is about.
        """
        _persist_partner_rows(270845, [ROW])
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.resolving_debt, 100)
        self.assertEqual(self.fin.resolving_debt_monthly_payment, 25)

    def test_a_category_absent_from_the_report_is_not_zeroed(self):
        """The 2026-07-24 mortgage-wipe safeguard survives the recompute.

        This is why the recompute passes touched_categories and never None:
        None triggers the legacy full recompute, which zeroes every category
        with no soft-pull rows. There is no rep reviewing a partner pull, so a
        mortgage that lives on FinancialStatus but is absent from the Pre-Fi
        report has to keep its value -- otherwise the one-click pull silently
        deletes the partner's largest debt.
        """
        FinancialStatus.objects.filter(pk=self.fin.pk).update(
            mortgage_overall_balance=300000,
            mortgage_highest_balance=300000,
            mortgage_monthly_payment=1500,
        )
        _persist_partner_rows(270845, [ROW])  # revolving only, no mortgage row
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.mortgage_overall_balance, 300000)
        self.assertEqual(self.fin.mortgage_monthly_payment, 1500)

    def test_the_recompute_rolls_back_with_the_rows(self):
        """Rows and totals move together or not at all.

        The recompute joins the existing all-or-nothing block rather than
        running after it: a partner left holding new rows under old totals is
        an inconsistent file that renders as complete, which is exactly the
        failure the atomic block already exists to prevent.
        """
        FinancialStatus.objects.filter(pk=self.fin.pk).update(resolving_debt=7)
        with self.assertRaises(IntegrityError):
            _persist_partner_rows(270845, [
                dict(ROW, balance_amount=175),
                dict(ROW, client_token="tok-bad", account_name="BAD",
                     balance_amount=-1),
            ])
        self.fin.refresh_from_db()
        self.assertEqual(self.fin.resolving_debt, 7)


# What the mocked vendor call returns. Deliberately minimal: every other key
# the view reads (Offers, Errors, CreditFreeze, PreQualificationURL,
# ViabilityReportPDF) is optional, so this doubles as a "sparse response does
# not crash the endpoint" fixture.
PREFI_RESPONSE = {"PreQualificationID": "1"}


# See TestHouseholdView in test_household_linking.py: SECURE_SSL_REDIRECT is
# True for production, so SecurityMiddleware 301s the test client before the
# view ever runs and every assertion here fails about a redirect instead.
@override_settings(SECURE_SSL_REDIRECT=False)
class TestPrefiAutosave(TestCase):
    """The HTTP path: this is where the household autosave becomes reachable.

    Both vendor-facing collaborators are mocked, so nothing here can reach
    Pre-Fi. prefi_client is imported at views module level, so it is patched
    at sales_app.views.prefi_client.prequalify; to_soft_pull_rows is imported
    INSIDE prefi_prequalify, so views has no attribute to patch and the target
    is its defining module, sales_app.utils.prefi.mapping.
    """

    # for_auth holds the rep account. In tests both aliases point at the same
    # database with no router, but TestCase still refuses queries against an
    # alias it was not told to wrap.
    databases = ["default", "for_auth"]

    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_user(500, "Stranger")
        make_fin(270845)
        # The endpoint 400s on a lead missing any of first/last name, email or
        # phone -- which would mask both a missing 403 and a missing autosave.
        Users.objects.filter(user_id__in=[270845, 500]).update(
            email="partner@example.com", phone_number="1234567890"
        )
        self.household = link(98866, 270845)

        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on every
        # user_logged_in, and force_login builds a request with no REMOTE_ADDR.
        # The signal binds DEBUG at import, so the constant is patched instead
        # of the setting. Same workaround as PrefiEndpointBase.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="rep", password="pw12345!"
        )
        self.client.force_login(rep)

        # Enforce2FAMiddleware redirects an authenticated user with no
        # confirmed OTP device to the 2FA setup page, which would turn every
        # assertion below into a 302.
        device = TOTPDevice.objects.create(
            user=rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def _post(self, target, body):
        return self.client.post(
            f"/user/{target}/soft_pull/prefi/",
            data=json.dumps(body), content_type="application/json",
        )

    def _household(self, members, **extra):
        """The household button on 98866's page, pulling `members`."""
        return self._post_household(98866, {
            "consent": True, "household_id": self.household.id,
            "members": members, **extra,
        })

    def _post_household(self, page_user, body):
        return self.client.post(
            f"/user/{page_user}/soft_pull/prefi/household/",
            data=json.dumps(body), content_type="application/json",
        )

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_autosave_writes_the_partners_rows(self, mock_pull, mock_rows):
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([270845], disclaimer_version="v3")
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()["members"]["270845"]
        self.assertEqual(payload["autosaved"], 1)
        # A success carries no error key at all, so the browser can branch on
        # presence alone rather than on a count comparison.
        self.assertNotIn("autosave_error", payload)
        self.assertTrue(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_autosave_for_an_unrelated_user_is_refused_before_any_pull(
        self, mock_pull, mock_rows
    ):
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([500])
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(SoftPullEntry.objects.filter(user_id=500).exists())
        # The gate has to sit in front of the vendor call, not just in front of
        # the write. A refusal that still pulls costs a real credit inquiry on
        # someone who was never authorised, and files an FCRA consent record
        # saying we had permission.
        mock_pull.assert_not_called()
        self.assertFalse(
            PreFiPrequalification.objects.filter(user_id=500).exists()
        )

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_autosave_for_a_multi_row_client_is_refused_before_any_pull(
        self, mock_pull, mock_rows
    ):
        """EXSTNGIMPL-330 item 3: never buy an inquiry we cannot persist.

        Soft pull writes to the LOWEST financial_status_id while the portal
        renders the NEWEST. For the 3,271 clients where those differ, an
        autosave would write fresh bureau data to a row nobody displays -- a
        silent no-op costing a real credit inquiry, with no rep watching to
        notice. The check sits in front of the vendor call for the same reason
        _household_autosave_allowed does.
        """
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        make_fin(270845)  # a second row; ties break to the higher id

        resp = self._household([270845])

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"], "multiple_financial_status")
        mock_pull.assert_not_called()
        self.assertFalse(
            PreFiPrequalification.objects.filter(user_id=270845).exists()
        )
        self.assertFalse(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_single_row_client_autosaves_normally(self, mock_pull, mock_rows):
        """The guard must not cost the 98.5% their one-click pull."""
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([270845])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["members"]["270845"]["autosaved"], 1)

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_multi_row_client_can_still_be_pulled_without_autosave(
        self, mock_pull, mock_rows
    ):
        """Only the silent write is blocked, not the pull itself.

        A rep on the client's own page reviews the result before saving, so
        they can see the banner and act. Blocking here would take a working
        feature away from 3,271 clients to prevent a problem that only bites
        when nobody is looking.
        """
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        make_fin(270845)

        resp = self._post(270845, {"consent": True})

        self.assertEqual(resp.status_code, 200)
        mock_pull.assert_called_once()

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_without_autosave_nothing_is_written(self, mock_pull, mock_rows):
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._post(270845, {"consent": True})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("autosaved", resp.json())
        self.assertFalse(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_an_autosave_ignores_a_disclaimer_version_from_the_caller(
        self, mock_pull, mock_rows
    ):
        # The consent row exists to record what the borrower was actually
        # shown. An autosave only ever comes from the household modal, so a
        # body claiming v2 is either stale or forged -- either way the server
        # knows better and must not write the caller's answer down.
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([270845], disclaimer_version="v2")
        self.assertEqual(resp.status_code, 200)
        record = PreFiPrequalification.objects.get(user_id=270845)
        # The constant, not a literal: the household copy has been revised once
        # (v3 -> v4) and will be again. What this pins is that the autosave path
        # files the HOUSEHOLD version; the literal is pinned once, in
        # test_the_two_borrower_disclosure_version_was_bumped.
        self.assertEqual(
            record.disclaimer_version, PREFI_DISCLAIMER_VERSION_HOUSEHOLD
        )

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_an_autosave_with_no_disclaimer_version_still_records_the_household_one(
        self, mock_pull, mock_rows
    ):
        # The `or PREFI_DISCLAIMER_VERSION` fallback would quietly file the
        # single-borrower version here, which is the same wrong answer as the
        # forged case but with nobody to blame for it.
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([270845])
        self.assertEqual(resp.status_code, 200)
        record = PreFiPrequalification.objects.get(user_id=270845)
        # The constant, not a literal: the household copy has been revised once
        # (v3 -> v4) and will be again. What this pins is that the autosave path
        # files the HOUSEHOLD version; the literal is pinned once, in
        # test_the_two_borrower_disclosure_version_was_bumped.
        self.assertEqual(
            record.disclaimer_version, PREFI_DISCLAIMER_VERSION_HOUSEHOLD
        )

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_partner_with_no_financial_status_is_reported_not_hidden(
        self, mock_pull, mock_rows
    ):
        # The silent-failure case. The pull succeeded and cost an inquiry, but
        # nothing could be saved. Returning a bare "autosaved": 0 here would
        # read to the rep as "saved successfully, nothing to save".
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        FinancialStatus.objects.filter(user_id=270845).delete()

        resp = self._household([270845])
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()["members"]["270845"]
        self.assertEqual(payload["autosaved"], 0)
        self.assertEqual(payload["autosave_error"], "no_financial_status")
        # The rows are the paid-for part of the response and must survive, so
        # the rep can still save them by hand.
        self.assertEqual(len(payload["rows"]), 1)
        self.assertFalse(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.views._persist_partner_rows")
    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_failed_write_does_not_throw_away_the_paid_for_pull(
        self, mock_pull, mock_rows, mock_persist
    ):
        # Before this, an IntegrityError from the write escaped as an unhandled
        # 500 with no JSON body -- AFTER the inquiry was billed and the FCRA
        # consent row written. The rep saw a generic error page, the report was
        # gone, and retrying cost a second inquiry.
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        mock_persist.side_effect = IntegrityError("constraint blew up")

        resp = self._household([270845])
        self.assertEqual(resp.status_code, 200)
        # fails loudly if the body is an HTML 500 page
        payload = resp.json()["members"]["270845"]
        self.assertEqual(payload["autosaved"], 0)
        self.assertEqual(payload["autosave_error"], "write_failed")
        self.assertEqual(len(payload["rows"]), 1)

    @patch("sales_app.views._persist_partner_rows")
    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_failed_write_still_keeps_the_consent_record(
        self, mock_pull, mock_rows, mock_persist
    ):
        # The inquiry genuinely happened, so the FCRA audit row stands whether
        # or not our own write worked. Guards against someone "cleaning up"
        # after a failed autosave by deleting it.
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        mock_persist.side_effect = IntegrityError("constraint blew up")

        self._household([270845])
        record = PreFiPrequalification.objects.get(user_id=270845)
        self.assertEqual(record.status, "Success")
        self.assertEqual(
            record.disclaimer_version, PREFI_DISCLAIMER_VERSION_HOUSEHOLD
        )

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_single_borrower_pull_still_records_the_version_it_sent(
        self, mock_pull, mock_rows
    ):
        # The other half of the rule. The single-borrower modal picks its own
        # copy client-side and the server cannot know which it rendered, so
        # that path must keep taking the caller's word. This is the test that
        # fails if someone "tidies up" by forcing the version unconditionally.
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._post(270845, {"consent": True, "disclaimer_version": "v1"})
        self.assertEqual(resp.status_code, 200)
        record = PreFiPrequalification.objects.get(user_id=270845)
        self.assertEqual(record.disclaimer_version, "v1")


    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_one_request_pulls_both_spouses_each_under_their_own_name(
        self, mock_pull, mock_rows
    ):
        Users.objects.filter(user_id=98866).update(
            email="self@example.com", phone_number="1234567890"
        )
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([98866, 270845])

        self.assertEqual(resp.status_code, 200)
        members = resp.json()["members"]
        # One billable request per member, self first.
        self.assertEqual(
            [c.kwargs["email"] for c in mock_pull.call_args_list],
            ["self@example.com", "partner@example.com"],
        )
        self.assertEqual(
            sorted(PreFiPrequalification.objects.values_list("user_id", flat=True)),
            [98866, 270845],
        )
        # Self: rows for the rep to review, nothing written. Partner: written
        # to the partner's own file.
        self.assertNotIn("autosaved", members["98866"])
        self.assertEqual(len(members["98866"]["rows"]), 1)
        self.assertEqual(members["270845"]["autosaved"], 1)
        self.assertFalse(SoftPullEntry.objects.filter(user_id=98866).exists())
        self.assertTrue(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_household_pull_starts_the_cooldown_for_both_spouses(
        self, mock_pull, mock_rows
    ):
        mock_pull.return_value = PREFI_RESPONSE
        mock_rows.return_value = [MAPPED_ROW]
        self.assertEqual(self._household([270845]).status_code, 200)

        # The other spouse, through the same button: refused before billing.
        Users.objects.filter(user_id=98866).update(
            email="self@example.com", phone_number="1234567890"
        )
        again = self._household([98866])
        self.assertEqual(again.status_code, 429)
        self.assertGreater(again.json()["cooldownSecondsRemaining"], 0)
        self.assertEqual(mock_pull.call_count, 1)

        # And from the partner's own page, with the roles swapped.
        swapped = self._post_household(270845, {
            "consent": True, "household_id": self.household.id,
            "members": [270845, 98866],
        })
        self.assertEqual(swapped.status_code, 429)
        self.assertEqual(mock_pull.call_count, 1)

    @patch("sales_app.utils.prefi.mapping.to_soft_pull_rows")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_failed_self_pull_stops_before_the_partner_is_billed(
        self, mock_pull, mock_rows
    ):
        from sales_app.utils.prefi.errors import PreFiError

        Users.objects.filter(user_id=98866).update(
            email="self@example.com", phone_number="1234567890"
        )
        mock_pull.side_effect = PreFiError("no file")
        mock_rows.return_value = [MAPPED_ROW]

        resp = self._household([98866, 270845])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(resp.json()["members"]), ["98866"])
        self.assertIn("error", resp.json()["members"]["98866"])
        mock_pull.assert_called_once()
        # A failure does not start the cooldown, so the rep can retry.
        mock_pull.side_effect = None
        mock_pull.return_value = PREFI_RESPONSE
        self.assertEqual(self._household([98866, 270845]).status_code, 200)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_household_pull_needs_consent(self, mock_pull):
        resp = self._post_household(98866, {
            "household_id": self.household.id, "members": [270845],
        })
        self.assertEqual(resp.status_code, 400)
        mock_pull.assert_not_called()


class TestDisplayName(TestCase):
    """The consent modal labels a checkbox with each borrower's name.

    Production Users rows are frequently blank in both name fields, and
    "{{ first }} {{ last }}" with both blank renders as " ", which is truthy --
    so a template |default filter can never catch it. The label would read
    " agreed to the disclaimer": a consent control with no subject, under copy
    telling the rep to check it only if that person consented.
    """

    def test_a_normal_user_gets_their_real_name(self):
        self.assertEqual(
            _display_name(Users(user_id=98866, first_name="JAMES",
                                last_name="JOHNSON")),
            "JAMES JOHNSON",
        )

    def test_blank_names_fall_back_to_an_identifying_label(self):
        for first, last in (("", ""), ("   ", "\t"), (None, None)):
            with self.subTest(first=first, last=last):
                self.assertEqual(
                    _display_name(
                        Users(user_id=270845, first_name=first, last_name=last)
                    ),
                    "Co-borrower #270845",
                )

    def test_one_blank_half_does_not_leave_a_stray_space(self):
        self.assertEqual(
            _display_name(Users(user_id=98866, first_name="JAMES",
                                last_name="  ")),
            "JAMES",
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class TestSoftPullContext(TestCase):
    """The page itself: this is what switches the household consent modal on.

    Reuses TestPrefiAutosave's login scaffolding -- without the DEBUG patch,
    the confirmed TOTP device and the devices_for_user patch, every GET below
    is a 302 rather than a 200.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_fin(98866, home_value=300000)
        make_fin(270845, home_value=300000)
        self.household = link(98866, 270845)

        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="rep2", password="pw12345!"
        )
        self.client.force_login(rep)

        device = TOTPDevice.objects.create(
            user=rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

    def test_the_page_knows_the_partner_from_either_side(self):
        for me, them in ((98866, 270845), (270845, 98866)):
            with self.subTest(me=me):
                resp = self.client.get(f"/user/{me}/soft_pull/")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(
                    resp.context["household_id"], self.household.id
                )
                self.assertEqual(
                    resp.context["household_partner"].user_id, them
                )

    def test_a_client_with_no_household_still_renders(self):
        make_user(500, "Alone")
        make_fin(500, home_value=300000)
        resp = self.client.get("/user/500/soft_pull/")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["household_id"])
        self.assertIsNone(resp.context["household_partner"])

    def test_both_display_names_reach_the_context(self):
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertEqual(resp.context["client_display_name"], "JAMES Tester")
        self.assertEqual(
            resp.context["household_partner_name"], "Rebecca Tester"
        )

    def test_the_rendered_modal_names_both_borrowers(self):
        # Asserting on the bytes, not the context: the labels are the point,
        # and a context key nothing interpolates would be a silent no-op.
        resp = self.client.get("/user/98866/soft_pull/")
        body = resp.content.decode()
        self.assertIn("Rebecca Tester agreed to the disclaimer", body)
        self.assertIn("JAMES Tester agreed to the disclaimer", body)

    def test_both_borrowers_can_be_confirmed_in_one_tick(self):
        """EXSTNGIMPL-330, jane's scenario 1: rep on the phone, both say yes.

        The common case is both borrowers on the call, and making the rep tick
        two boxes for it is friction with no consent value -- they are affirming
        one fact, that both people are present and agreed. So there is a single
        control that says exactly that, naming both people.
        """
        resp = self.client.get("/user/98866/soft_pull/")
        body = resp.content.decode()
        # The ELEMENT, not the bare id -- the id also appears in the script that
        # wires it, which is rendered on every soft-pull page.
        self.assertIn('id="prefiConsentCheckBoth"', body)
        self.assertIn(
            "JAMES Tester and Rebecca Tester are both on the call", body
        )

    def test_the_per_person_boxes_survive_the_combined_one(self):
        """Partner-only and self-only must stay reachable.

        The existing flow deliberately allows either alone -- the client was
        pulled this morning and the spouse never has been, or only the borrower
        is on the phone. A combined tick is a shortcut for the common case, not
        a replacement that forces an inquiry on someone who is not there.
        """
        resp = self.client.get("/user/98866/soft_pull/")
        body = resp.content.decode()
        self.assertIn('id="prefiConsentCheck"', body)
        self.assertIn('id="prefiConsentCheckPartner"', body)

    def test_a_single_borrower_page_has_no_combined_tick(self):
        """Nobody to combine with. The v2 copy must stay untouched."""
        make_user(700, "Solo")
        make_fin(700, home_value=300000)
        resp = self.client.get("/user/700/soft_pull/")
        body = resp.content.decode()
        # Again the ELEMENT: the wiring script references the id on every page,
        # so a bare substring check would fail here for the wrong reason.
        self.assertNotIn('id="prefiConsentCheckBoth"', body)
        self.assertNotIn("are both on the call", body)

    def test_the_two_borrower_disclosure_version_was_bumped(self):
        """The FCRA record has to name the copy the rep was actually shown.

        The disclosure gained a sentence covering the combined tick, so a
        consent filed under v3 and one filed under v4 were given against
        different wording and must be distinguishable in the audit trail.
        """
        from sales_app.views import PREFI_DISCLAIMER_VERSION_HOUSEHOLD

        self.assertEqual(PREFI_DISCLAIMER_VERSION_HOUSEHOLD, "v4")

    def test_the_page_sends_the_bumped_version(self):
        """The constant and the template must not drift apart.

        The server files whatever the page sends as the FCRA record on the
        non-autosave path, so a template still saying v3 would file the wrong
        disclosure against a real inquiry.
        """
        resp = self.client.get("/user/98866/soft_pull/")
        body = resp.content.decode()
        self.assertIn("partnerBox ? 'v4' : 'v2'", body)

    def test_a_nameless_partner_is_still_identified_in_the_modal(self):
        # The compliance case: with both name fields blank the label used to
        # render as " agreed to the disclaimer".
        Users.objects.filter(user_id=270845).update(first_name="", last_name="")
        resp = self.client.get("/user/98866/soft_pull/")
        body = resp.content.decode()
        self.assertIn("Co-borrower #270845 agreed to the disclaimer", body)
        self.assertNotIn("> agreed to the disclaimer", body)

    def test_the_page_dates_the_figures(self):
        """EXSTNGIMPL-330: a rep quoting a balance can see how old it is.

        34,931 clients are quoted from data over a year old. The page said
        nothing about that.
        """
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertIn("data_as_of", resp.context)
        self.assertIsNone(resp.context["data_as_of"])
        self.assertIsNotNone(resp.context["fs_created_at"])

    def test_a_refreshed_client_reports_the_refresh_date(self):
        import datetime

        FinancialStatus.objects.filter(user_id=98866).update(
            data_as_of=datetime.date(2026, 9, 9)
        )
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertEqual(resp.context["data_as_of"], datetime.date(2026, 9, 9))

    def test_a_single_row_client_is_not_flagged_ambiguous(self):
        """98.5% of clients have exactly one row; they must see no warning."""
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertFalse(resp.context["fs_row_ambiguous"])

    def test_a_multi_row_client_is_flagged_for_the_rep(self):
        """EXSTNGIMPL-330 item 3: the write target is not the display row.

        Soft pull scopes to the LOWEST financial_status_id; the profile renders
        the NEWEST by created_at. They differ for all 3,271 multi-row clients
        (622 household members). A rep is present here and can act on a
        warning, so the self path warns rather than blocks.
        """
        # Same created_at as the first row, so latest_financial_status falls to
        # its highest-id tiebreak and picks this one -- while soft pull still
        # writes to the lowest. That is the split, reproduced.
        make_fin(98866, home_value=300000)
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertTrue(resp.context["fs_row_ambiguous"])

    def test_the_ambiguity_warning_actually_renders(self):
        # Asserting on the bytes, not just the flag: a context key nothing
        # interpolates is a silent no-op, and this one is the whole mitigation
        # for the self path.
        make_fin(98866, home_value=300000)
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertContains(resp, "more than one financial record")

    def test_a_single_row_client_sees_no_warning(self):
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertNotContains(resp, "more than one financial record")

    def test_the_page_renders_the_import_wording_when_never_refreshed(self):
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertContains(resp, "From import")

    def test_the_page_renders_the_refresh_wording(self):
        import datetime

        FinancialStatus.objects.filter(user_id=98866).update(
            data_as_of=datetime.date(2026, 9, 9)
        )
        resp = self.client.get("/user/98866/soft_pull/")
        self.assertContains(resp, "Refreshed")
        self.assertNotContains(resp, "never refreshed since")
