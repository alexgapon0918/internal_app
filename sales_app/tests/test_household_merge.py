"""Tests for merging two spouses' soft-pull entries into one household view.

SimpleTestCase: the household merge module is pure dict-in/dict-out with no
ORM imports, so these run without a database. That matters here -- the full
suite cannot complete (test_database hangs), so new tests must not depend on
database-backed paths.
"""

from datetime import datetime
from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.utils.household import (
    build_profile,
    can_match,
    entry_as_dict,
    household_totals,
    lenders_match,
    masks_conflict,
    merge_entries,
    norm_lender,
    norm_mask,
    responsibility_flags,
)


def entry(**kw):
    """A soft-pull entry dict with sensible defaults, for terse tests."""
    base = {
        "entry_id": 1,
        "user_id": 100,
        "category": "revolving",
        "lender": "Bank of America",
        "balance_amount": Decimal("1464.00"),
        "payment_amount": Decimal("54.00"),
        "credit_limit": Decimal("12000.00"),
        "account_mask": None,
        "account_responsibility": None,
        "flag_for_including": True,
        "client_token": None,
    }
    base.update(kw)
    return base


class TestNormalisation(SimpleTestCase):
    def test_lender_is_case_and_whitespace_insensitive(self):
        self.assertEqual(norm_lender("  Bank of AMERICA "), "bank of america")

    def test_lender_collapses_whitespace_but_keeps_every_other_character(self):
        # Only layout is normalised. "/" is part of the written name now, so
        # the co-brand survives into the comparison.
        self.assertEqual(norm_lender("SYNCB/JC   PENNEYS"), "syncb/jc penneys")

    def test_lender_keeps_punctuation_and_annotations(self):
        # Nothing is stripped: two differently written names are two names.
        self.assertEqual(norm_lender("BANK OF AMERICA, N.A."), "bank of america, n.a.")
        self.assertEqual(norm_lender("VIRGINIA FCU (LP)"), "virginia fcu (lp)")

    def test_lender_handles_none(self):
        self.assertEqual(norm_lender(None), "")

    def test_mask_is_uppercased_and_stripped(self):
        self.assertEqual(norm_mask(" x9968 "), "X9968")

    def test_mask_returns_none_when_absent(self):
        self.assertIsNone(norm_mask(None))
        self.assertIsNone(norm_mask("   "))


class TestMaskGuard(SimpleTestCase):
    def test_different_masks_conflict(self):
        self.assertTrue(masks_conflict("X9968", "X6854"))

    def test_same_mask_does_not_conflict(self):
        self.assertFalse(masks_conflict("X9968", "x9968"))

    def test_missing_mask_never_conflicts(self):
        # None means unknown, not different. 11,506 of 11,646 production rows
        # have no mask, so treating unknown as a conflict would disable the
        # fallback rule entirely.
        self.assertFalse(masks_conflict(None, "X9968"))
        self.assertFalse(masks_conflict("X9968", None))
        self.assertFalse(masks_conflict(None, None))


class TestMatchRules(SimpleTestCase):
    def test_different_categories_never_match(self):
        a = entry(category="revolving")
        b = entry(category="auto_loan")
        self.assertFalse(can_match(a, b))

    # Rule 1: strong tradeline match.
    def test_same_lender_and_mask_match(self):
        a = entry(account_mask="X9968")
        b = entry(account_mask="x9968", balance_amount=Decimal("1500.00"),
                  payment_amount=Decimal("60.00"))
        self.assertTrue(can_match(a, b))

    def test_same_mask_different_lender_does_not_match(self):
        a = entry(lender="Bank of America", account_mask="X9968")
        b = entry(lender="Capital One", account_mask="X9968")
        self.assertFalse(can_match(a, b))

    def test_same_lender_different_masks_stay_separate(self):
        # A known-different mask is positive proof of two accounts and must
        # veto a match even when every other field agrees.
        a = entry(lender="Bank of America", account_mask="X9968")
        b = entry(lender="Bank of America", account_mask="X6854")
        self.assertFalse(can_match(a, b))

    # Rule 2: household mortgage, single instance.
    def test_mortgage_matches_when_both_figures_agree(self):
        # A mortgage balance moves once a month, so two pulls inside one
        # statement cycle report it identically -- which is the shared-mortgage
        # case the household view exists to collapse.
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        self.assertTrue(can_match(a, b))

    def test_mortgage_matches_when_the_balance_drifted_but_the_payment_held(self):
        # The 11,013-couple case: both files record the same mortgage payment
        # but the balances drifted between two pulls a median 118 days apart.
        # A fixed-rate payment does not move, so an exact $2,019.00 on both
        # sides identifies the loan; the balance is expected to disagree.
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("401050.00"), payment_amount=Decimal("2019.00"))
        self.assertTrue(can_match(a, b))

    def test_mortgage_does_not_match_when_the_balances_are_far_apart(self):
        # The payment agreeing is not a licence to merge anything. Two loans
        # $200k apart are two loans however their payments landed.
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("202199.00"), payment_amount=Decimal("2019.00"))
        self.assertFalse(can_match(a, b))

    def test_mortgage_does_not_match_on_the_balance_alone(self):
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("1980.00"))
        self.assertFalse(can_match(a, b))

    def test_genuinely_different_mortgages_do_not_match(self):
        # Same lender (so the lender check alone can't explain a False), but
        # neither the balance nor the payment agrees.
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("10000.00"), payment_amount=Decimal("145.00"))
        self.assertFalse(can_match(a, b))

    def test_mortgage_rule_still_respects_the_mask_guard(self):
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  payment_amount=Decimal("2019.00"), account_mask="X1122")
        b = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  payment_amount=Decimal("2019.00"), account_mask="X9999")
        self.assertFalse(can_match(a, b))

    def test_mortgage_with_matching_mask_merges_even_when_both_figures_drift(self):
        # Rule 1 applies to every category. Two pulls days apart can drift on
        # both balance and payment; a matching mask still identifies one loan.
        a = entry(category="mortgage", lender="ACME MTG", account_mask="X1234",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="ACME MTG", account_mask="x1234",
                  balance_amount=Decimal("401050.00"), payment_amount=Decimal("2011.00"))
        self.assertTrue(can_match(a, b))

    # Rule 3: fallback when a mask is missing.
    def test_fallback_matches_on_lender_balance_and_payment(self):
        a = entry(lender="NAVY FEDERAL CREDIT", balance_amount=Decimal("1722.00"),
                  payment_amount=Decimal("20.00"), account_mask=None)
        b = entry(lender="Navy Federal Credit", balance_amount=Decimal("1722.00"),
                  payment_amount=Decimal("20.00"), account_mask=None)
        self.assertTrue(can_match(a, b))

    def test_one_agreeing_amount_is_not_enough_to_match(self):
        # Balance agrees, payment does not -> two accounts. One field alone is
        # too weak: card minimums cluster on round values and a shared balance
        # can be coincidence. Both must agree.
        a = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        b = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("35.00"))
        self.assertFalse(can_match(a, b))

    def test_the_other_lone_agreeing_amount_is_not_enough_either(self):
        a = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        b = entry(balance_amount=Decimal("2500.00"), payment_amount=Decimal("20.00"))
        self.assertFalse(can_match(a, b))

    def test_both_amounts_agreeing_matches(self):
        a = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        b = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        self.assertTrue(can_match(a, b))

    def test_two_zero_rows_do_not_match_on_their_zeros(self):
        # A zero is the absence of a figure, not evidence of one account. Two
        # paid-off store cards at one issuer would otherwise merge on 0 == 0.
        a = entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        b = entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        self.assertFalse(can_match(a, b))

    def test_a_zero_pair_alongside_a_real_agreeing_amount_still_matches(self):
        # Balance is genuinely 0 on both reports but the payment agrees and is
        # real, so there is still evidence of one account.
        a = entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("35.00"))
        b = entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("35.00"))
        self.assertTrue(can_match(a, b))

    def test_a_shared_mask_still_merges_two_zero_rows(self):
        # Rule 1 is proof of identity and does not depend on the amounts.
        a = entry(account_mask="X9968", balance_amount=Decimal("0.00"),
                  payment_amount=Decimal("0.00"))
        b = entry(account_mask="X9968", balance_amount=Decimal("0.00"),
                  payment_amount=Decimal("0.00"))
        self.assertTrue(can_match(a, b))

    def test_same_lender_with_neither_amount_agreeing_does_not_match(self):
        a = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        b = entry(balance_amount=Decimal("2500.00"), payment_amount=Decimal("35.00"))
        self.assertFalse(can_match(a, b))

    def test_124986_three_bank_of_america_cards_stay_separate(self):
        # Real production data: three genuine cards, one issuer, all different.
        # Same lender alone must never merge, across spouses or within a file.
        card_a = entry(lender="Bank of America", balance_amount=Decimal("1464.00"),
                       payment_amount=Decimal("54.00"))
        card_b = entry(lender="Bank of America", balance_amount=Decimal("3749.00"),
                       payment_amount=Decimal("122.00"))
        card_c = entry(lender="Bank of America", balance_amount=Decimal("8659.00"),
                       payment_amount=Decimal("280.00"))
        self.assertFalse(can_match(card_a, card_b))
        self.assertFalse(can_match(card_b, card_c))
        self.assertFalse(can_match(card_a, card_c))

    def test_joint_responsibility_is_not_required_for_a_match(self):
        # Only 18 'J' rows exist in all of production, so no rule may depend
        # on the flag being present. Balance and payment differ so only the
        # mask rule -- not the amount fallback -- can produce this match.
        a = entry(account_mask="X9968", account_responsibility=None,
                  balance_amount=Decimal("1464.00"), payment_amount=Decimal("54.00"))
        b = entry(account_mask="x9968", account_responsibility="J",
                  balance_amount=Decimal("1500.00"), payment_amount=Decimal("60.00"))
        self.assertTrue(can_match(a, b))


class TestMergeEntries(SimpleTestCase):
    def test_unmatched_entries_pass_through_as_single_source_rows(self):
        left = [entry(entry_id=1, user_id=100, lender="Bank of America")]
        right = [entry(entry_id=2, user_id=200, lender="Capital One")]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(r["sources"]) == 1 for r in rows))
        self.assertTrue(all(r["is_joint"] is False for r in rows))

    def test_a_matching_pair_becomes_one_joint_row(self):
        # Balance and payment differ so only the mask rule can produce this
        # match; the amount-fallback rule would not agree on its own.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968",
                      balance_amount=Decimal("1464.00"), payment_amount=Decimal("54.00"))]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968",
                       balance_amount=Decimal("1500.00"), payment_amount=Decimal("60.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])
        self.assertEqual(
            [s["user_id"] for s in rows[0]["sources"]], [100, 200]
        )
        self.assertEqual([s["entry_id"] for s in rows[0]["sources"]], [1, 2])

    def test_the_shared_mortgage_is_counted_once(self):
        # Both files report the same balance and the same payment. A mortgage
        # balance moves once a month, so two pulls in one statement cycle agree
        # exactly -- which is what the household case looks like in practice.
        left = [entry(entry_id=1, user_id=100, category="mortgage",
                      lender="EXAMPLE MORTGAGE LLC",
                      balance_amount=Decimal("402199.00"),
                      payment_amount=Decimal("2019.00"))]
        right = [entry(entry_id=2, user_id=200, category="mortgage",
                       lender="EXAMPLE MORTGAGE LLC",
                       balance_amount=Decimal("402199.00"),
                       payment_amount=Decimal("2019.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])

    def test_each_entry_is_matched_at_most_once(self):
        # Two identical rows on the right must not both bind to one left row.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968")]
        right = [
            entry(entry_id=2, user_id=200, account_mask="X9968"),
            entry(entry_id=3, user_id=200, account_mask="X9968"),
        ]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        joint = [r for r in rows if r["is_joint"]]
        self.assertEqual(len(joint), 1)

    def test_same_file_duplicates_are_never_merged_with_each_other(self):
        # Both rows belong to user 100. merge_entries only pairs ACROSS files.
        left = [
            entry(entry_id=1, user_id=100, lender="NAVY FEDERAL CREDIT"),
            entry(entry_id=2, user_id=100, lender="NAVY FEDERAL CREDIT"),
        ]
        rows = merge_entries(left, [])
        self.assertEqual(len(rows), 2)

    def test_one_empty_side_returns_the_other_side_intact(self):
        left = [entry(entry_id=1, user_id=100), entry(entry_id=2, user_id=100,
                                                      lender="Capital One")]
        rows = merge_entries(left, [])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["is_joint"] is False for r in rows))

    def test_both_sides_empty_returns_empty(self):
        self.assertEqual(merge_entries([], []), [])

    def test_joint_row_keeps_the_larger_balance(self):
        # Two pulls days apart disagree; show the more conservative figure.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968",
                      balance_amount=Decimal("1464.00"))]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968",
                       balance_amount=Decimal("1500.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(rows[0]["balance_amount"], Decimal("1500.00"))

    def test_a_joint_row_takes_the_larger_credit_limit(self):
        left = [entry(entry_id=1, user_id=100, account_mask="X9968",
                      credit_limit=Decimal("12000.00"))]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968",
                       credit_limit=Decimal("16000.00"))]
        self.assertEqual(merge_entries(left, right)[0]["credit_limit"],
                         Decimal("16000.00"))

    def test_a_joint_row_is_included_when_either_spouse_included_it(self):
        # Real money: if one spouse excluded a shared debt and the other kept
        # it, the household still owes it, so the total must include it.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968",
                      flag_for_including=False)]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968",
                       flag_for_including=True)]
        self.assertTrue(merge_entries(left, right)[0]["flag_for_including"])

    def test_pairing_does_not_depend_on_input_order(self):
        # A shared mask must win over a coincidental amount tie regardless of
        # which entry the caller happens to list first.
        weak = entry(entry_id=1, user_id=100, account_mask=None,
                     balance_amount=Decimal("1000.00"), payment_amount=Decimal("50.00"))
        strong = entry(entry_id=2, user_id=100, account_mask="X1111",
                       balance_amount=Decimal("999.00"), payment_amount=Decimal("50.00"))
        target = entry(entry_id=3, user_id=200, account_mask="X1111",
                       balance_amount=Decimal("1000.00"), payment_amount=Decimal("50.00"))

        forward = household_totals(merge_entries([weak, strong], [target]))
        reversed_ = household_totals(merge_entries([strong, weak], [target]))
        self.assertEqual(forward["balance"], reversed_["balance"])

    def test_a_shared_mask_beats_a_coincidental_amount_match(self):
        weak = entry(entry_id=1, user_id=100, account_mask=None,
                     balance_amount=Decimal("1000.00"), payment_amount=Decimal("50.00"))
        strong = entry(entry_id=2, user_id=100, account_mask="X1111",
                       balance_amount=Decimal("999.00"), payment_amount=Decimal("50.00"))
        target = entry(entry_id=3, user_id=200, account_mask="X1111",
                       balance_amount=Decimal("1000.00"), payment_amount=Decimal("50.00"))
        rows = merge_entries([weak, strong], [target])
        joint = [r for r in rows if r["is_joint"]]
        self.assertEqual(len(joint), 1)
        self.assertEqual({s["entry_id"] for s in joint[0]["sources"]}, {2, 3})


def _row(category="revolving", balance=None, payment=None, included=True,
         joint=False, omitted=False):
    return {
        "category": category,
        "lender": "Test Lender",
        "balance_amount": balance,
        "payment_amount": payment,
        "credit_limit": None,
        "account_mask": None,
        "account_responsibility": None,
        "flag_for_including": included,
        "omitted": omitted,
        "is_joint": joint,
        "sources": [{"user_id": 100, "entry_id": 1}],
    }


class TestTotals(SimpleTestCase):
    def test_totals_count_left_over_rows_but_not_omitted_ones(self):
        # 2026-10-21: unticked = left over, in the DTI, still today's debt.
        # 2026-10-22: omitted rows count nowhere.
        rows = [
            _row(balance=Decimal("100.00"), payment=Decimal("10.00"), included=True),
            _row(balance=Decimal("500.00"), payment=Decimal("50.00"), included=False),
            _row(balance=Decimal("7000.00"), payment=Decimal("70.00"),
                 included=False, omitted=True),
        ]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("600.00"))
        self.assertEqual(totals["payment"], Decimal("60.00"))

    def test_a_joint_row_is_counted_once_not_twice(self):
        rows = [_row(balance=Decimal("402199.00"), payment=Decimal("2019.00"),
                     included=True, joint=True)]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("402199.00"))

    def test_totals_are_broken_out_by_category(self):
        rows = [
            _row(category="mortgage", balance=Decimal("400000.00"),
                 payment=Decimal("2000.00"), included=True),
            _row(category="revolving", balance=Decimal("1000.00"),
                 payment=Decimal("40.00"), included=True),
        ]
        totals = household_totals(rows)
        self.assertEqual(totals["by_category"]["mortgage"]["balance"],
                         Decimal("400000.00"))
        self.assertEqual(totals["by_category"]["revolving"]["payment"],
                         Decimal("40.00"))

    def test_empty_rows_give_zero_not_none(self):
        totals = household_totals([])
        self.assertEqual(totals["balance"], Decimal("0"))
        self.assertEqual(totals["payment"], Decimal("0"))
        self.assertEqual(totals["by_category"], {})

    def test_missing_amounts_are_treated_as_zero(self):
        rows = [_row(balance=None, payment=None, included=True)]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("0"))


class TestBuildProfile(SimpleTestCase):
    def test_profile_groups_rows_by_category_and_counts_joints(self):
        left = [entry(entry_id=1, user_id=100, account_mask="X9968")]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968")]
        profile = build_profile(left, right)
        self.assertEqual(profile["joint_count"], 1)
        self.assertIn("revolving", profile["rows_by_category"])
        self.assertEqual(len(profile["rows_by_category"]["revolving"]), 1)

    def test_profile_reports_which_sides_have_data(self):
        # Near-launch state: 1 of 15,584 linkable households has data on both
        # sides (2026-08-04), so a half-empty household is the primary visual.
        profile = build_profile([entry(entry_id=1, user_id=100)], [])
        self.assertTrue(profile["left_has_data"])
        self.assertFalse(profile["right_has_data"])

    def test_profile_on_two_empty_sides_is_safe(self):
        profile = build_profile([], [])
        self.assertEqual(profile["joint_count"], 0)
        self.assertEqual(profile["rows_by_category"], {})
        self.assertEqual(profile["totals"]["balance"], Decimal("0"))
        self.assertFalse(profile["left_has_data"])
        self.assertFalse(profile["right_has_data"])

    def test_one_empty_side_gives_totals_equal_to_the_populated_side(self):
        left = [
            entry(entry_id=1, user_id=100, balance_amount=Decimal("1464.00"),
                  payment_amount=Decimal("54.00")),
            entry(entry_id=2, user_id=100, lender="Capital One",
                  balance_amount=Decimal("500.00"), payment_amount=Decimal("25.00")),
        ]
        profile = build_profile(left, [])
        self.assertEqual(profile["totals"]["balance"], Decimal("1964.00"))
        self.assertEqual(profile["totals"]["payment"], Decimal("79.00"))
        self.assertEqual(profile["joint_count"], 0)

    def test_categories_are_ordered_mortgage_first(self):
        # Mortgage-first is the page's primary visual; nothing pinned it.
        profile = build_profile(
            [entry(entry_id=1, user_id=100, category="revolving"),
             entry(entry_id=2, user_id=100, category="mortgage", lender="ACME MTG")],
            [],
        )
        self.assertEqual(list(profile["rows_by_category"]), ["mortgage", "revolving"])

    def test_a_category_outside_the_known_order_still_appears(self):
        profile = build_profile(
            [entry(entry_id=1, user_id=100, category="collections")], [])
        self.assertIn("collections", profile["rows_by_category"])


class TestUnifiedMatchRule(SimpleTestCase):
    """One rule for every category: the same lender name, the same balance AND
    the same payment. Same lender alone is never enough, and one lone agreeing
    figure is not enough either."""

    def test_same_issuer_with_neither_amount_agreeing_stays_separate(self):
        # The real Hayward case: Samuel holds two American Express cards and
        # Cindy one, all three with different balances and payments. Two people
        # can each hold their own card at one issuer, so merging would delete
        # real debt.
        left = [
            entry(entry_id=1, user_id=81214, lender="AMERICAN EXPRESS",
                  balance_amount=Decimal("20318.00"), payment_amount=Decimal("703.00")),
            entry(entry_id=2, user_id=81214, lender="AMERICAN EXPRESS",
                  balance_amount=Decimal("4611.00"), payment_amount=Decimal("161.00")),
        ]
        right = [
            entry(entry_id=3, user_id=225165, lender="AMERICAN EXPRESS",
                  balance_amount=Decimal("7376.00"), payment_amount=Decimal("267.00")),
        ]
        profile = build_profile(left, right)
        self.assertEqual(profile["joint_count"], 0)
        self.assertEqual(len(profile["rows"]), 3)
        self.assertEqual(profile["totals"]["balance"], Decimal("32305.00"))

    def test_revolving_with_only_the_balance_agreeing_stays_separate(self):
        left = [entry(entry_id=1, user_id=100, lender="AMERICAN EXPRESS",
                      balance_amount=Decimal("7376.00"), payment_amount=Decimal("267.00"))]
        right = [entry(entry_id=2, user_id=200, lender="AMERICAN EXPRESS",
                       balance_amount=Decimal("7376.00"), payment_amount=Decimal("190.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(r["is_joint"] for r in rows))

    def test_revolving_with_only_the_payment_agreeing_stays_separate(self):
        # Card minimums cluster on round values, so a shared $200 across two
        # files is weak evidence. Two people can each hold their own card at
        # one issuer; merging them would delete real debt.
        left = [entry(entry_id=1, user_id=100, lender="DISCOVER CARD",
                      balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"))]
        right = [entry(entry_id=2, user_id=200, lender="DISCOVER CARD",
                       balance_amount=Decimal("9455.00"), payment_amount=Decimal("200.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(r["is_joint"] for r in rows))

    def test_revolving_merges_when_both_amounts_agree(self):
        left = [entry(entry_id=1, user_id=100, lender="DISCOVER CARD",
                      balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"))]
        right = [entry(entry_id=2, user_id=200, lender="DISCOVER CARD",
                       balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])
        self.assertEqual(rows[0]["balance_amount"], Decimal("9981.00"))

    def test_a_merged_row_keeps_both_original_amounts_visible(self):
        # Only a shared mask can merge rows whose figures disagree, so that is
        # the case where the two sources differ and both must stay auditable.
        left = [entry(entry_id=1, user_id=100, lender="DISCOVER CARD",
                      account_mask="X2621",
                      balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"))]
        right = [entry(entry_id=2, user_id=200, lender="DISCOVER CARD",
                       account_mask="X2621",
                       balance_amount=Decimal("9455.00"), payment_amount=Decimal("185.00"))]
        row = merge_entries(left, right)[0]
        self.assertTrue(row["is_joint"])
        self.assertEqual(
            [s["balance_amount"] for s in row["sources"]],
            [Decimal("9981.00"), Decimal("9455.00")],
        )
        # The higher of each wins; overstating is the safe direction.
        self.assertEqual(row["balance_amount"], Decimal("9981.00"))
        self.assertEqual(row["payment_amount"], Decimal("200.00"))

    def test_a_mortgage_merges_when_only_the_balance_drifted(self):
        # The real Hayward mortgage, as the two files actually recorded it:
        # one steady $2,310 payment against $306,947 and $302,302. That $4,645
        # is four months of principal, not a second lien, and merging it is the
        # whole point -- left unmerged the household carries the house twice.
        left = [entry(entry_id=1, user_id=100, category="mortgage",
                      lender="LOANCARE SERVICING C",
                      balance_amount=Decimal("306947.00"),
                      payment_amount=Decimal("2310.00"))]
        right = [entry(entry_id=2, user_id=200, category="mortgage",
                       lender="LOANCARE SERVICING C",
                       balance_amount=Decimal("302302.00"),
                       payment_amount=Decimal("2310.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])

    def test_the_hayward_mortgage_still_merges(self):
        left = [entry(entry_id=1, user_id=81214, category="mortgage",
                      lender="LOANCARE SERVICING C",
                      balance_amount=Decimal("302302.00"),
                      payment_amount=Decimal("2310.00"))]
        right = [entry(entry_id=2, user_id=225165, category="mortgage",
                       lender="LOANCARE SERVICING C",
                       balance_amount=Decimal("302302.00"),
                       payment_amount=Decimal("2310.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])

    def test_different_masks_still_veto_agreeing_amounts(self):
        left = [entry(entry_id=1, user_id=100, lender="AMERICAN EXPRESS",
                      account_mask="X9968", balance_amount=Decimal("7376.00"))]
        right = [entry(entry_id=2, user_id=200, lender="AMERICAN EXPRESS",
                       account_mask="X6854", balance_amount=Decimal("7376.00"))]
        self.assertEqual(len(merge_entries(left, right)), 2)

    def test_two_cards_at_one_issuer_on_the_same_file_never_merge(self):
        # 124986 holds three real Bank of America cards. Protection is
        # structural: merge_entries only compares ACROSS the two files.
        left = [
            entry(entry_id=1, user_id=100, lender="BANK OF AMERICA",
                  balance_amount=Decimal("1464.00"), payment_amount=Decimal("54.00")),
            entry(entry_id=2, user_id=100, lender="BANK OF AMERICA",
                  balance_amount=Decimal("1464.00"), payment_amount=Decimal("54.00")),
        ]
        rows = merge_entries(left, [])
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(r["is_joint"] for r in rows))


class TestLenderExactMatch(SimpleTestCase):
    """A lender matches only its own exact name.

    Two names that differ by so much as one character are two issuers and
    therefore two accounts. The only thing normalised away is layout -- case
    and surrounding/repeated whitespace -- because "AMEX" and "amex  " are one
    written name, not two.

    Every pair below is a real string pair observed in production. The cost of
    this rule is accepted deliberately: a genuinely shared account written two
    ways is counted twice, and the page gives no sign of it. That is preferred
    over ever collapsing two real cards into one.
    """

    def test_a_name_matches_itself(self):
        self.assertTrue(lenders_match("AMEX", "AMEX"))
        self.assertTrue(lenders_match("AMERICAN EXPRESS", "AMERICAN EXPRESS"))
        self.assertTrue(lenders_match("CITIBANK NA", "CITIBANK NA"))
        self.assertTrue(lenders_match("SYNCB/AMAZON", "SYNCB/AMAZON"))

    def test_only_case_and_whitespace_are_normalised(self):
        self.assertTrue(lenders_match("  Bank of AMERICA ", "BANK OF AMERICA"))
        self.assertTrue(lenders_match("AMEX", "amex"))
        self.assertTrue(lenders_match("SYNCB/JC   PENNEYS", "SYNCB/JC PENNEYS"))

    def test_an_abbreviation_is_a_different_account(self):
        # The headline case: one spouse's report says AMEX, the other says
        # AMERICAN EXPRESS. Two names, so two cards.
        self.assertFalse(lenders_match("AMEX", "AMERICAN EXPRESS"))
        self.assertFalse(lenders_match("AMERICAN EXPRESS", "amex"))
        self.assertFalse(lenders_match("CITI", "CITIBANK"))
        self.assertFalse(lenders_match("CITI", "CITIBANK NA"))

    def test_a_trailing_corporate_suffix_is_a_different_account(self):
        self.assertFalse(lenders_match("CITIBANK", "CITIBANK NA"))
        self.assertFalse(lenders_match("CAPITAL ONE", "CAPITAL ONE BANK USA"))
        self.assertFalse(lenders_match("JPMCB CARD", "JPMCB CARD SERVICES"))
        self.assertFalse(lenders_match("SYNCB/AMAZON", "SYNCB/AMAZON PLCC"))
        self.assertFalse(lenders_match("PROSPER MARKETPLACE", "PROSPER MARKETPLACE IN"))
        self.assertFalse(lenders_match("DISCOVER", "DISCOVER BANK"))
        self.assertFalse(lenders_match("AVANT", "AVANT INC"))

    def test_a_truncated_name_is_a_different_account(self):
        self.assertFalse(
            lenders_match("LOS ANGELES POLICE F", "LOS ANGELES POLICE FCU")
        )

    def test_an_abbreviated_middle_word_is_a_different_account(self):
        self.assertFalse(
            lenders_match("NAVY FEDERAL CR UNION", "NAVY FEDERAL CREDIT UNION")
        )

    def test_punctuation_is_part_of_the_name(self):
        self.assertFalse(lenders_match("BANK OF AMERICA", "BANK OF AMERICA, N.A."))
        self.assertFalse(lenders_match("ALLY FINANCIAL", "ALLY FINANCIAL INC"))

    def test_a_rep_annotation_is_part_of_the_name(self):
        # "(GM)" and "(JS)" are initials a rep typed to tell two cards apart --
        # exactly the distinction this rule must not erase.
        self.assertFalse(
            lenders_match("WELLS FARGO CARD SER (GM)", "WELLS FARGO CARD SER (JS)")
        )
        self.assertFalse(lenders_match("Virginia FCU", "VIRGINIA FCU (LP)"))
        self.assertFalse(
            lenders_match("WESTGATE RESORTS LTD", "WESTGATE RESORTS LTD (HELOC)")
        )

    def test_genuinely_different_issuers_do_not_match(self):
        self.assertFalse(lenders_match("BANK OF AMERICA", "CAPITAL ONE"))
        self.assertFalse(lenders_match("DISCOVER CARD", "AMERICAN EXPRESS"))
        self.assertFalse(lenders_match("BANK OF AMERICA", "BANK OF THE WEST"))
        self.assertFalse(lenders_match("SYNCB/LOWES", "SYNCB/JC PENNEYS"))
        self.assertFalse(lenders_match("CITI", "CITIZENS BANK"))
        self.assertFalse(lenders_match("APPLE FCU", "apple"))

    def test_a_missing_lender_never_matches(self):
        self.assertFalse(lenders_match(None, "AMERICAN EXPRESS"))
        self.assertFalse(lenders_match("", "AMERICAN EXPRESS"))
        self.assertFalse(lenders_match(None, None))
        # Two blanks are not a name, so they are not a match either.
        self.assertFalse(lenders_match("", ""))
        self.assertFalse(lenders_match("   ", "   "))

    def test_a_one_letter_lender_does_not_match_everything(self):
        self.assertFalse(lenders_match("C", "CITIBANK"))
        self.assertFalse(lenders_match("A", "AMERICAN EXPRESS"))

    def test_a_different_product_line_at_one_bank_does_not_match(self):
        self.assertFalse(lenders_match("WELLS FARGO", "WELLS FARGO AUTO CRE"))
        self.assertFalse(lenders_match("WFBNA", "WFBNA HL"))
        self.assertFalse(lenders_match("WFBNA", "WFBNA CARD"))
        self.assertFalse(lenders_match("WFBNA", "WFBNA AUTO"))
        self.assertFalse(lenders_match("WFBNA", "WFBNA HOME LENDING"))

    def test_a_co_brand_after_a_slash_is_a_different_account(self):
        self.assertFalse(lenders_match("CAP1", "CAP1/KOHLS"))
        self.assertFalse(lenders_match("CAP1", "CAP1/WMT"))
        self.assertFalse(lenders_match("CAP1/KOHLS", "CAP1/WMT"))
        self.assertFalse(lenders_match("CBNA", "CBNA/MEIJER MASTERCA"))
        self.assertFalse(lenders_match("CBNA/MEIJER MASTERCA", "CBNA/WAYFAIR MASTERC"))
        self.assertFalse(lenders_match("CITI", "CITI-SHELL"))


class TestExactMatchFeedsTheMergeRule(SimpleTestCase):
    """The exact-name rule as the household page sees it."""

    def test_amex_against_american_express_stays_two_rows(self):
        # Same payment on both files, which used to merge them. The names
        # differ, so they are now two cards and the household owes both.
        left = [entry(entry_id=1, user_id=100, lender="AMERICAN EXPRESS",
                      balance_amount=Decimal("31291.00"),
                      payment_amount=Decimal("944.00"))]
        right = [entry(entry_id=2, user_id=200, lender="AMEX",
                       balance_amount=Decimal("30877.00"),
                       payment_amount=Decimal("944.00"))]
        profile = build_profile(left, right)
        self.assertEqual(profile["joint_count"], 0)
        self.assertEqual(len(profile["rows"]), 2)
        self.assertEqual(profile["totals"]["balance"], Decimal("62168.00"))

    def test_amex_against_amex_merges_when_both_amounts_agree(self):
        left = [entry(entry_id=1, user_id=100, lender="AMEX",
                      balance_amount=Decimal("31291.00"),
                      payment_amount=Decimal("944.00"))]
        right = [entry(entry_id=2, user_id=200, lender="amex",
                       balance_amount=Decimal("31291.00"),
                       payment_amount=Decimal("944.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])
        self.assertEqual(rows[0]["balance_amount"], Decimal("31291.00"))

    def test_amex_against_amex_with_a_drifted_balance_stays_separate(self):
        left = [entry(entry_id=1, user_id=100, lender="AMEX",
                      balance_amount=Decimal("31291.00"),
                      payment_amount=Decimal("944.00"))]
        right = [entry(entry_id=2, user_id=200, lender="amex",
                       balance_amount=Decimal("30877.00"),
                       payment_amount=Decimal("944.00"))]
        self.assertEqual(len(merge_entries(left, right)), 2)

    def test_american_express_against_american_express_merges(self):
        left = [entry(entry_id=1, user_id=100, lender="AMERICAN EXPRESS",
                      balance_amount=Decimal("7376.00"),
                      payment_amount=Decimal("267.00"))]
        right = [entry(entry_id=2, user_id=200, lender="AMERICAN EXPRESS",
                       balance_amount=Decimal("7376.00"),
                       payment_amount=Decimal("267.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])

    def test_an_exact_name_still_needs_agreeing_amounts(self):
        # The name rule got stricter; it did not become sufficient on its own.
        a = entry(lender="AMEX", balance_amount=Decimal("1000.00"),
                  payment_amount=Decimal("25.00"))
        b = entry(lender="AMEX", balance_amount=Decimal("4000.00"),
                  payment_amount=Decimal("95.00"))
        self.assertFalse(can_match(a, b))

    def test_an_exact_name_still_respects_the_mask_guard(self):
        left = [entry(entry_id=1, user_id=100, lender="AMEX",
                      account_mask="X9968", balance_amount=Decimal("500.00"))]
        right = [entry(entry_id=2, user_id=200, lender="AMEX",
                       account_mask="X6854", balance_amount=Decimal("500.00"))]
        self.assertEqual(len(merge_entries(left, right)), 2)


def ecoa_row(**kw):
    """A household row, reduced to the two keys responsibility_flags reads."""
    base = {"account_responsibility": None, "is_joint": False}
    base.update(kw)
    return base


class TestResponsibilityFlags(SimpleTestCase):
    """The ECOA code earns a chip only when it says something the owner chip
    does not. 98.6% of production rows carry no code at all."""

    def test_no_code_earns_no_chip(self):
        self.assertEqual(responsibility_flags(ecoa_row()), [])

    def test_individual_earns_no_chip(self):
        # The owner chip already says whose it is; 136 rows reading
        # INDIVIDUAL would be noise.
        self.assertEqual(responsibility_flags(ecoa_row(account_responsibility="I")), [])

    def test_authorized_user_is_flagged(self):
        # The one code with underwriting consequence: Fannie permits
        # excluding an authorised-user account from the borrower entirely.
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="A")), ["AUTH USER"]
        )

    def test_co_signer_is_flagged(self):
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="C")), ["CO-SIGNER"]
        )

    def test_bureau_joint_on_a_single_report_row_is_flagged_as_such(self):
        # Evidence vs assertion: the merge did NOT see this on both reports,
        # so it must not read as plain JOINT.
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="J", is_joint=False)),
            ["JOINT PER BUREAU"],
        )

    def test_bureau_joint_adds_nothing_to_an_already_merged_row(self):
        # The owner chip already says JOINT; two joint chips is noise.
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="J", is_joint=True)), []
        )

    def test_an_unrecognised_code_earns_no_chip(self):
        # Better to say nothing than to invent a label for a code we have
        # not confirmed against a source report.
        self.assertEqual(responsibility_flags(ecoa_row(account_responsibility="Z")), [])

    def test_an_authorized_user_chip_is_suppressed_on_a_merged_row(self):
        # Both reports carry the account, so the household owes it in full --
        # the Fannie exclusion applies to an account held outside the
        # household, which a merged row by definition is not.
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="A", is_joint=True)), []
        )

    def test_a_co_signer_chip_is_suppressed_on_a_merged_row(self):
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="C", is_joint=True)), []
        )

    def test_an_empty_code_earns_no_chip(self):
        self.assertEqual(responsibility_flags(ecoa_row(account_responsibility="")), [])

    def test_a_lowercase_code_is_normalised(self):
        self.assertEqual(
            responsibility_flags(ecoa_row(account_responsibility="a")), ["AUTH USER"]
        )


class _FakeEntry:
    """The duck-typed stand-in entry_as_dict is written against.

    entry_as_dict takes an object, not a model, precisely so these tests never
    need the ORM. Attributes are set from kwargs so a test can leave one off
    entirely and prove the getattr default.
    """

    def __init__(self, **kw):
        defaults = {
            "id": 1,
            "user_id": 100,
            "category": "revolving",
            "lender": "Bank of America",
            "balance_amount": Decimal("1464.00"),
            "payment_amount": Decimal("54.00"),
            "credit_limit": Decimal("12000.00"),
            "account_mask": None,
            "account_responsibility": None,
            "flag_for_including": True,
        }
        defaults.update(kw)
        for name, value in defaults.items():
            setattr(self, name, value)


class TestSourcesCarryClientToken(SimpleTestCase):
    """Adverse items attach by client_token, and a joint row has two entries
    with two different tokens -- so the token lives on the source, not the row.
    """

    def test_entry_as_dict_carries_the_token(self):
        adapted = entry_as_dict(_FakeEntry(client_token="tok-a"))
        self.assertEqual(adapted["client_token"], "tok-a")

    def test_entry_as_dict_defaults_a_missing_token_to_none(self):
        # getattr with a default, not attribute access: the adapter is
        # duck-typed on purpose and must not require the attribute to exist.
        adapted = entry_as_dict(_FakeEntry())
        self.assertIsNone(adapted["client_token"])

    def test_a_single_row_source_carries_its_token(self):
        rows = merge_entries([entry(user_id=1, client_token="tok-a")], [])
        self.assertEqual(rows[0]["sources"][0]["client_token"], "tok-a")

    def test_a_joint_row_keeps_both_tokens_in_source_order(self):
        # Each spouse's credit report is a separate document, so the SAME
        # account carries a DIFFERENT token on each side. Putting one token on
        # the row would silently drop the other spouse's adverse items.
        left = entry(entry_id=1, user_id=1, account_mask="X1",
                     client_token="tok-a")
        right = entry(entry_id=2, user_id=2, account_mask="X1",
                      client_token="tok-b")
        rows = merge_entries([left], [right])
        self.assertTrue(rows[0]["is_joint"])
        self.assertEqual(
            [s["client_token"] for s in rows[0]["sources"]], ["tok-a", "tok-b"]
        )
        # Source order is left-then-right, the same order the user_ids prove.
        self.assertEqual([s["user_id"] for s in rows[0]["sources"]], [1, 2])

    def test_the_token_is_not_promoted_onto_the_row(self):
        # A joint row has two tokens, so a single row-level one could only ever
        # be half the truth. Nothing may start reading row["client_token"].
        rows = merge_entries([entry(client_token="tok-a")], [])
        self.assertNotIn("client_token", rows[0])

    def test_a_missing_token_survives_as_none(self):
        # client_token is nullable and only the vendor pull sets it, so every
        # hand-entered row carries None. That must project, not raise -- such a
        # row simply has no adverse items to match.
        rows = merge_entries([entry()], [])
        self.assertIsNone(rows[0]["sources"][0]["client_token"])


class TestInstalmentBalanceDrift(SimpleTestCase):
    """A shared instalment loan whose balance moved between the two pulls.

    The two spouses' credit files sit a median of 118 days apart, so a shared
    mortgage is reported at two different balances and rule 2's exact-balance
    test calls it two loans. The household then shows the same lien twice.
    """

    def test_household_7715_shared_mortgage_merges_despite_the_drift(self):
        # Real figures. One loan, originated 2014-09-08 for $315,550, reported
        # at $269,587 on one file and $265,004 on the other -- $4,583 apart
        # after 118 days at $927/mo of principal. Identical payment, because a
        # fixed-rate payment does not move while the balance does.
        a = entry(category="mortgage", lender="LOANDEPOT.COM",
                  balance_amount=Decimal("269587.00"),
                  payment_amount=Decimal("2091.47"))
        b = entry(category="mortgage", lender="LoanDepot.com",
                  balance_amount=Decimal("265004.00"),
                  payment_amount=Decimal("2091.47"))
        self.assertTrue(can_match(a, b))

    def test_the_allowance_covers_every_instalment_category(self):
        for category in ("mortgage", "second_mortgage", "auto_loan",
                         "installment", "student_loan"):
            with self.subTest(category=category):
                a = entry(category=category, lender="ONE LENDER",
                          balance_amount=Decimal("20000.00"),
                          payment_amount=Decimal("412.63"))
                b = entry(category=category, lender="ONE LENDER",
                          balance_amount=Decimal("19700.00"),
                          payment_amount=Decimal("412.63"))
                self.assertTrue(can_match(a, b))

    # --- the protections that must survive the change --------------------

    def test_revolving_still_needs_an_exact_balance(self):
        # The reason rule 2 was tightened in the first place: card minimums
        # cluster on round values, so two spouses each holding their own card
        # at one issuer both show $25. A revolving payment is a percentage of
        # the balance, so it is not independent evidence of one account.
        a = entry(category="revolving", lender="CAPITAL ONE",
                  balance_amount=Decimal("1200.00"), payment_amount=Decimal("25.00"))
        b = entry(category="revolving", lender="CAPITAL ONE",
                  balance_amount=Decimal("1150.00"), payment_amount=Decimal("25.00"))
        self.assertFalse(can_match(a, b))

    def test_heloc_still_needs_an_exact_balance(self):
        # A HELOC is a revolving line: the payment tracks the balance, so it
        # carries no more identity than the balance does.
        a = entry(category="heloc", lender="TRUIST BANK",
                  balance_amount=Decimal("48000.00"), payment_amount=Decimal("310.00"))
        b = entry(category="heloc", lender="TRUIST BANK",
                  balance_amount=Decimal("47600.00"), payment_amount=Decimal("310.00"))
        self.assertFalse(can_match(a, b))

    def test_a_balance_beyond_the_allowance_stays_two_loans(self):
        # 2% of $402,199 is $8,043. A $12,199 gap is more than drift.
        a = entry(category="mortgage", lender="ONE LENDER",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="ONE LENDER",
                  balance_amount=Decimal("390000.00"), payment_amount=Decimal("2019.00"))
        self.assertFalse(can_match(a, b))

    def test_small_balances_get_the_floor_not_the_percentage(self):
        # 2% of $900 is $18, which would hold a small loan to near-equality.
        # The $250 floor is what makes the rule usable down there.
        near = entry(category="installment", lender="ONE LENDER",
                     balance_amount=Decimal("900.00"), payment_amount=Decimal("75.00"))
        drifted = entry(category="installment", lender="ONE LENDER",
                        balance_amount=Decimal("700.00"), payment_amount=Decimal("75.00"))
        far = entry(category="installment", lender="ONE LENDER",
                    balance_amount=Decimal("600.00"), payment_amount=Decimal("75.00"))
        self.assertTrue(can_match(near, drifted))
        self.assertFalse(can_match(near, far))

    def test_two_paid_off_loans_do_not_merge_on_their_zero_payments(self):
        # A zero payment is the absence of a figure, not a fingerprint.
        a = entry(category="auto_loan", lender="ONE LENDER",
                  balance_amount=Decimal("4000.00"), payment_amount=Decimal("0.00"))
        b = entry(category="auto_loan", lender="ONE LENDER",
                  balance_amount=Decimal("3900.00"), payment_amount=Decimal("0.00"))
        self.assertFalse(can_match(a, b))

    def test_a_missing_balance_never_drifts_into_a_match(self):
        a = entry(category="mortgage", lender="ONE LENDER",
                  balance_amount=None, payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="ONE LENDER",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        self.assertFalse(can_match(a, b))

    def test_the_mask_guard_still_vetoes_a_drifted_match(self):
        a = entry(category="mortgage", lender="ONE LENDER", account_mask="X1122",
                  balance_amount=Decimal("269587.00"), payment_amount=Decimal("2091.47"))
        b = entry(category="mortgage", lender="ONE LENDER", account_mask="X9999",
                  balance_amount=Decimal("265004.00"), payment_amount=Decimal("2091.47"))
        self.assertFalse(can_match(a, b))

    def test_a_different_lender_still_vetoes_a_drifted_match(self):
        a = entry(category="mortgage", lender="LOANDEPOT.COM",
                  balance_amount=Decimal("269587.00"), payment_amount=Decimal("2091.47"))
        b = entry(category="mortgage", lender="ROCKET MORTGAGE",
                  balance_amount=Decimal("265004.00"), payment_amount=Decimal("2091.47"))
        self.assertFalse(can_match(a, b))

    def test_the_shared_lien_is_counted_once_in_the_household_total(self):
        # The point of the whole change, measured where a rep would see it.
        left = [entry(entry_id=1, user_id=100, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("269587.00"),
                      payment_amount=Decimal("2091.47"))]
        right = [entry(entry_id=2, user_id=200, category="mortgage",
                       lender="LOANDEPOT.COM",
                       balance_amount=Decimal("265004.00"),
                       payment_amount=Decimal("2091.47"))]
        totals = household_totals(merge_entries(left, right))
        self.assertEqual(totals["balance"], Decimal("269587.00"))


class TestJointRowPrefersTheNewerFigure(SimpleTestCase):
    """Which of the two disagreeing figures the merged row should show.

    _joint_row took the larger, on a docstring that assumed "the pulls happen
    days apart". They are a median of 118 days apart, and an amortising
    balance only falls, so the larger figure is reliably the staler one.
    """

    def test_the_joint_row_takes_the_newer_balance_not_the_larger(self):
        older = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("269587.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2025, 10, 6))
        newer = entry(entry_id=2, user_id=200, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("265004.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2026, 2, 1))
        rows = merge_entries([older], [newer])
        self.assertEqual(rows[0]["balance_amount"], Decimal("265004.00"))

    def test_the_newer_side_wins_whichever_list_it_arrived_in(self):
        # The fresher file is not reliably the left one.
        newer = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("265004.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2026, 2, 1))
        older = entry(entry_id=2, user_id=200, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("269587.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2025, 10, 6))
        rows = merge_entries([newer], [older])
        self.assertEqual(rows[0]["balance_amount"], Decimal("265004.00"))

    def test_the_newer_side_wins_even_when_the_balance_went_up(self):
        # Not "the smaller" -- the newer. A redraw or a missed payment can
        # raise a balance, and the current figure is still the current one.
        older = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="ONE LENDER", account_mask="X1234",
                      balance_amount=Decimal("100000.00"),
                      payment_amount=Decimal("900.00"),
                      created_at=datetime(2025, 10, 6))
        newer = entry(entry_id=2, user_id=200, category="mortgage",
                      lender="ONE LENDER", account_mask="X1234",
                      balance_amount=Decimal("101500.00"),
                      payment_amount=Decimal("950.00"),
                      created_at=datetime(2026, 2, 1))
        rows = merge_entries([older], [newer])
        self.assertEqual(rows[0]["balance_amount"], Decimal("101500.00"))
        self.assertEqual(rows[0]["payment_amount"], Decimal("950.00"))

    def test_without_dates_it_still_takes_the_larger(self):
        # Hand-entered rows and any dict built before created_at existed carry
        # no date. Overstating stays the fallback, as it was.
        a = entry(entry_id=1, user_id=100, category="mortgage",
                  lender="ONE LENDER", account_mask="X1234",
                  balance_amount=Decimal("269587.00"),
                  payment_amount=Decimal("2091.47"))
        b = entry(entry_id=2, user_id=200, category="mortgage",
                  lender="ONE LENDER", account_mask="X1234",
                  balance_amount=Decimal("265004.00"),
                  payment_amount=Decimal("2000.00"))
        rows = merge_entries([a], [b])
        self.assertEqual(rows[0]["balance_amount"], Decimal("269587.00"))
        self.assertEqual(rows[0]["payment_amount"], Decimal("2091.47"))

    def test_one_missing_date_falls_back_to_the_larger(self):
        # Half a comparison is not a comparison.
        dated = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="ONE LENDER", account_mask="X1234",
                      balance_amount=Decimal("265004.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2026, 2, 1))
        undated = entry(entry_id=2, user_id=200, category="mortgage",
                        lender="ONE LENDER", account_mask="X1234",
                        balance_amount=Decimal("269587.00"),
                        payment_amount=Decimal("2091.47"))
        rows = merge_entries([dated], [undated])
        self.assertEqual(rows[0]["balance_amount"], Decimal("269587.00"))

    def test_equal_dates_fall_back_to_the_larger(self):
        same = datetime(2026, 2, 1)
        a = entry(entry_id=1, user_id=100, category="mortgage",
                  lender="ONE LENDER", account_mask="X1234",
                  balance_amount=Decimal("265004.00"),
                  payment_amount=Decimal("2091.47"), created_at=same)
        b = entry(entry_id=2, user_id=200, category="mortgage",
                  lender="ONE LENDER", account_mask="X1234",
                  balance_amount=Decimal("269587.00"),
                  payment_amount=Decimal("2091.47"), created_at=same)
        rows = merge_entries([a], [b])
        self.assertEqual(rows[0]["balance_amount"], Decimal("269587.00"))

    def test_a_missing_amount_on_the_newer_side_uses_the_other(self):
        # "Newer" must not mean "None".
        older = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="ONE LENDER", account_mask="X1234",
                      balance_amount=Decimal("269587.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2025, 10, 6))
        newer = entry(entry_id=2, user_id=200, category="mortgage",
                      lender="ONE LENDER", account_mask="X1234",
                      balance_amount=None,
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2026, 2, 1))
        rows = merge_entries([older], [newer])
        self.assertEqual(rows[0]["balance_amount"], Decimal("269587.00"))

    def test_both_original_figures_stay_visible_on_the_sources(self):
        # The rep must still be able to see the two records that were
        # collapsed, whichever figure the row now shows.
        older = entry(entry_id=1, user_id=100, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("269587.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2025, 10, 6))
        newer = entry(entry_id=2, user_id=200, category="mortgage",
                      lender="LOANDEPOT.COM",
                      balance_amount=Decimal("265004.00"),
                      payment_amount=Decimal("2091.47"),
                      created_at=datetime(2026, 2, 1))
        rows = merge_entries([older], [newer])
        self.assertEqual(
            [s["balance_amount"] for s in rows[0]["sources"]],
            [Decimal("269587.00"), Decimal("265004.00")],
        )
