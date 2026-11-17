"""EXSTNGIMPL-357 -- collections from the pull reach the debt table.

Collections and charge-offs came back from the pull, were stored as adverse
facts and were DISPLAYED in the read-only ADVERSE CREDIT panel -- but nothing
carried them into the Collections, Judgements & Liens category, so they
contributed $0 to every total and to every figure built on one.

Client 302614 in production:

    CITICARDS CBNA        charged off, opened 2022, open $15,085
    JPMCB CARD SERVICES   charged off, opened 2022, open  $6,000
    JPMCB CARD SERVICES   paid for less than full balance, opened 2016,   $0

$21,085 visible on the page and absent from TOTAL NON-MORTGAGE ($80,132).

It fails silently: no gap, no warning, no zero-state. The page looks complete
and a deal can be structured on it. Book-wide at the time of the fix: 10
clients, $335,274 of balances, and not one `collections` row in production --
the mapping had never worked.

EXSTNGIMPL-340 added the category and taught calculate_soft_pull_totals to
fold it into the installment fields. This is the mapping that was missing.
"""

from django.test import SimpleTestCase

from sales_app.utils.prefi.mapping import (
    collection_is_settled,
    collections_to_rows,
    to_soft_pull_rows,
)

# The three rows on 302614, as adverse.py actually parses them. Two carry the
# report's trailing "Account closed by credit grantor." inside the lender and
# remark=None, because that sentence is not in adverse.py's four-remark
# vocabulary and it refuses to guess where an unknown remark begins.
CITI = {
    "lender": "CITICARDS CBNA Charged off account. Account closed by credit grantor.",
    "remark": None,
    "opened_year": 2022,
    "account_status": "OPEN",
    "balance_amount": 15085,
}
JPMCB_OPEN = {
    "lender": "JPMCB CARD SERVICES Charged off account. Account closed by credit grantor.",
    "remark": None,
    "opened_year": 2022,
    "account_status": "OPEN",
    "balance_amount": 6000,
}
JPMCB_PAID = {
    "lender": "JPMCB CARD SERVICES Account paid for less than full balance.",
    "remark": "Paid charge off.",
    "opened_year": 2016,
    "account_status": "OPEN",
    "balance_amount": 0,
}

UID = 302614


def _rows(*collections):
    return collections_to_rows(list(collections), UID)


class TheCategoryIsPopulatedTests(SimpleTestCase):
    def test_a_collection_becomes_a_debt_row(self):
        row = _rows(CITI)[0]
        self.assertEqual(row["category"], "collections")
        self.assertEqual(row["balance_amount"], 15085)

    def test_the_row_carries_what_save_soft_pull_entry_reads(self):
        """The module header's target contract. A row missing one of these is
        dropped silently by SoftPullEntryForm -- the rep sees nothing."""
        row = _rows(CITI)[0]
        for key in (
            "category",
            "balance_amount",
            "payment_amount",
            "account_name",
            "flag_for_including",
        ):
            self.assertIn(key, row)

    def test_the_source_marks_it_as_coming_from_the_pull(self):
        """Not a rep estimate. softpull_origin reads this to badge the row."""
        self.assertEqual(_rows(CITI)[0]["source"], "prefi")

    def test_nothing_is_re_entered_by_hand(self):
        """Three items in, three rows out."""
        self.assertEqual(len(_rows(CITI, JPMCB_OPEN, JPMCB_PAID)), 3)


class WhatCountsTowardTheTotalsTests(SimpleTestCase):
    """flag_for_including is the gate: calculate_soft_pull_totals sums only
    ticked rows, so an unticked row is visible and contributes nothing."""

    def test_an_open_balance_counts(self):
        self.assertTrue(_rows(CITI)[0]["flag_for_including"])

    def test_the_302614_total_is_21085(self):
        rows = _rows(CITI, JPMCB_OPEN, JPMCB_PAID)
        counted = sum(r["balance_amount"] for r in rows if r["flag_for_including"])
        self.assertEqual(counted, 21085)

    def test_a_zero_balance_is_excluded(self):
        self.assertFalse(_rows(JPMCB_PAID)[0]["flag_for_including"])

    def test_a_paid_charge_off_with_a_balance_is_still_excluded(self):
        """Zero-balance and settled are listed as separate criteria, so a paid
        item carrying a residual figure must not count either."""
        paid = dict(JPMCB_PAID, balance_amount=250)
        self.assertFalse(_rows(paid)[0]["flag_for_including"])

    def test_an_excluded_item_is_still_shown(self):
        """Surfaced, not silently dropped -- the failure mode this ticket is
        about is a page that looks complete."""
        rows = _rows(JPMCB_PAID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "collections")

    def test_the_settled_test_reads_the_lender_when_the_remark_is_absent(self):
        """adverse.py leaves remark=None whenever the closing sentence is not
        one of its four, which is the case on two of 302614's three rows.
        Reading only `remark` would read nothing."""
        self.assertTrue(
            collection_is_settled(
                {
                    "lender": "SOME BANK Account paid for less than full balance.",
                    "remark": None,
                }
            )
        )
        self.assertTrue(
            collection_is_settled({"lender": "SOME BANK", "remark": "Paid collection."})
        )
        self.assertFalse(
            collection_is_settled(
                {"lender": "CITICARDS CBNA Charged off account.", "remark": None}
            )
        )


class TheNoPaymentProblemTests(SimpleTestCase):
    def test_the_payment_is_zero_not_invented(self):
        """A collection has a balance and no monthly payment. The report
        states none, so neither do we."""
        self.assertEqual(_rows(CITI)[0]["payment_amount"], 0)

    def test_the_balance_still_counts_with_no_payment(self):
        row = _rows(CITI)[0]
        self.assertEqual(row["payment_amount"], 0)
        self.assertTrue(row["flag_for_including"])
        self.assertEqual(row["balance_amount"], 15085)

    def test_the_weight_column_is_guarded_everywhere_it_renders(self):
        """balance / payment divides by zero on every one of these rows. The
        page must not print infinity, and must not print a ratio of 0.00 that
        reads as a real weight."""
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        # Every server-side weight cell tests the payment before dividing.
        # (The division itself is the payments_left filter, figures.whole.)
        divisions = source.count("entry|payments_left")
        guards = source.count("entry.payment_amount > 0")
        self.assertEqual(
            divisions, guards, "a weight cell divides without guarding the payment"
        )

    def test_the_pull_path_passes_the_payment_through_untouched(self):
        """insertPrefiRows is what a pull calls, and it hands row.payment_amount
        straight to the prefill -- it invents nothing.

        The 2%-of-balance substitution that would matter here lives in
        insertBulkEntries, which only ever runs on parseBulkData's output. That
        parser emits installment, revolving, auto_loan, student_loan and
        mortgage, and never collections, so no collection can reach it.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        start = source.index("function insertPrefiRows(")
        body = source[start : source.index("function renderPrefiSummary(", start)]
        self.assertIn("payment: row.payment_amount", body)
        self.assertNotIn("0.02", body)
        # And it files a collection in the collections accordion.
        self.assertIn("case 'collections':", source)


class LatePaysAreNotDebtTests(SimpleTestCase):
    def test_only_the_collections_section_produces_rows(self):
        """A late payment is a fact ABOUT an account that already has its own
        tradeline row. Turning one into a debt row would invent a balance and
        double-count the account. 302614 carries three late pays."""
        import inspect

        from sales_app.utils.prefi import mapping

        source = inspect.getsource(mapping.to_soft_pull_rows)
        self.assertIn("parse_collections", source)
        self.assertNotIn("parse_late_pays", source)

    def test_an_empty_report_yields_no_collection_rows(self):
        self.assertEqual(collections_to_rows([], UID), [])
        self.assertEqual(collections_to_rows(None, UID), [])


class ARePullDoesNotDuplicateTests(SimpleTestCase):
    """Rows upsert on client_token. Without one every pull files the same
    collection again -- the duplicate defect EXSTNGIMPL-341 fixed elsewhere."""

    def test_every_row_carries_a_token(self):
        for row in _rows(CITI, JPMCB_OPEN, JPMCB_PAID):
            self.assertTrue(row["client_token"])

    def test_the_token_is_stable_across_pulls(self):
        self.assertEqual(_rows(CITI)[0]["client_token"], _rows(CITI)[0]["client_token"])

    def test_two_accounts_from_one_issuer_do_not_collide(self):
        """Both JPMCB rows are the same issuer, different accounts."""
        rows = _rows(JPMCB_OPEN, JPMCB_PAID)
        self.assertNotEqual(rows[0]["client_token"], rows[1]["client_token"])

    def test_a_status_change_refreshes_rather_than_duplicates(self):
        """OPEN -> CLOSED is the same account. Keying on status would leave the
        client holding two rows for one debt."""
        closed = dict(CITI, account_status="CLOSED")
        self.assertEqual(
            _rows(CITI)[0]["client_token"], _rows(closed)[0]["client_token"]
        )

    def test_a_balance_change_refreshes_rather_than_duplicates(self):
        paid_down = dict(CITI, balance_amount=9000)
        self.assertEqual(
            _rows(CITI)[0]["client_token"], _rows(paid_down)[0]["client_token"]
        )

    def test_two_clients_do_not_share_a_token(self):
        self.assertNotEqual(
            collections_to_rows([CITI], 302614)[0]["client_token"],
            collections_to_rows([CITI], 999999)[0]["client_token"],
        )


class TheWholePullTests(SimpleTestCase):
    """to_soft_pull_rows is what the pull endpoint calls."""

    SAMPLE = """
COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE
CITICARDS CBNA Charged off account. 2022 OPEN $15,085
JPMCB CARD SERVICES Paid charge off. 2016 OPEN $0
""".strip()

    def test_collections_reach_the_rows(self):
        rows = to_soft_pull_rows({}, UID, report_text=self.SAMPLE)
        collections = [r for r in rows if r["category"] == "collections"]
        self.assertEqual(len(collections), 2)

    def test_the_open_one_counts_and_the_paid_one_does_not(self):
        rows = to_soft_pull_rows({}, UID, report_text=self.SAMPLE)
        counted = [
            r
            for r in rows
            if r["category"] == "collections" and r["flag_for_including"]
        ]
        self.assertEqual(len(counted), 1)
        self.assertEqual(counted[0]["balance_amount"], 15085)

    def test_a_file_with_no_adverse_items_still_reads_zero(self):
        """The empty case, which the acceptance criteria ask to be verified
        alongside 302614."""
        rows = to_soft_pull_rows({}, UID, report_text="NOTHING ADVERSE HERE")
        self.assertEqual([r for r in rows if r["category"] == "collections"], [])

    def test_no_report_text_yields_no_collections(self):
        rows = to_soft_pull_rows({}, UID, report_text=None)
        self.assertEqual([r for r in rows if r["category"] == "collections"], [])


class TheTypeMatchesEveryOtherRowTests(SimpleTestCase):
    """report._money returns float; adverse._decimal returns Decimal.

    These rows travel back to the browser beside tradeline rows in one
    JsonResponse, and DjangoJSONEncoder renders a Decimal as the STRING
    "15085" where a float becomes the number 15085. One list, two types.
    """

    def test_a_collection_balance_is_a_float(self):
        self.assertIsInstance(_rows(CITI)[0]["balance_amount"], float)

    def test_it_survives_the_json_boundary_as_a_number(self):
        """Fed a Decimal, which is what adverse._decimal actually returns --
        the constants above use ints, and an int already encodes as a number,
        so it would not exercise this at all."""
        import json
        from decimal import Decimal

        from django.core.serializers.json import DjangoJSONEncoder

        rows = _rows(dict(CITI, balance_amount=Decimal("15085.00")))
        encoded = json.loads(json.dumps(rows, cls=DjangoJSONEncoder))
        self.assertNotIsInstance(
            encoded[0]["balance_amount"],
            str,
            "a Decimal reaches the browser as a string where floats are numbers",
        )
        self.assertEqual(encoded[0]["balance_amount"], 15085.0)

    def test_a_decimal_from_the_parser_is_converted(self):
        from decimal import Decimal

        row = _rows(dict(CITI, balance_amount=Decimal("15085.00")))[0]
        self.assertIsInstance(row["balance_amount"], float)

    def test_every_row_in_one_pull_agrees_on_the_type(self):
        rows = to_soft_pull_rows({}, UID, report_text=TheWholePullTests.SAMPLE)
        types = {type(r["balance_amount"]).__name__ for r in rows}
        self.assertEqual(len(types), 1, f"mixed balance types in one pull: {types}")


class TwoCollectionsNeverCollideTests(SimpleTestCase):
    """_tradeline_token carries the account mask specifically "so two cards
    from the same issuer cannot collide into one token". A collections line
    has no mask, so the same care has to come from somewhere else -- and a
    collision here merges two debts into one row and loses a balance, which is
    the exact failure this ticket exists to fix.
    """

    def test_same_issuer_same_year_different_remark(self):
        """Separated by the ordinal, NOT by the remark -- see
        TheRemarkIsNotAnIdentityTests for why the remark cannot be in the key.
        """
        a = dict(CITI, remark="Collection account.")
        b = dict(CITI, remark="Charged off account.")
        rows = _rows(a, b)
        self.assertNotEqual(rows[0]["client_token"], rows[1]["client_token"])

    def test_same_issuer_same_year_same_remark_still_gets_two_rows(self):
        """Indistinguishable in the data -- separated by position so the second
        debt is not swallowed by the first."""
        a = dict(CITI, balance_amount=15085)
        b = dict(CITI, balance_amount=2500)
        rows = _rows(a, b)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["client_token"], rows[1]["client_token"])

    def test_both_balances_survive(self):
        a = dict(CITI, balance_amount=15085)
        b = dict(CITI, balance_amount=2500)
        rows = _rows(a, b)
        self.assertEqual(
            sum(r["balance_amount"] for r in rows if r["flag_for_including"]), 17585
        )

    def test_the_ordinal_does_not_disturb_a_lone_collection(self):
        """A client with one collection per issuer -- the normal case -- must
        get the same token on every pull."""
        self.assertEqual(
            _rows(CITI, JPMCB_OPEN)[0]["client_token"], _rows(CITI)[0]["client_token"]
        )


class AdverseItemsDoNotAttachToThemselvesTests(SimpleTestCase):
    """_persist_adverse passes to_soft_pull_rows()'s full output into
    attach_collections -- and that output now contains the collections rows
    built from the same parsed section, each named with the collection's own
    lender.

    Left alone, a collection matches itself: one that used to attach to its
    tradeline sees two candidates and attaches to nothing, and one that matched
    no tradeline attaches to its own debt row. Both silently.
    """

    TRADELINE = {
        "account_name": "CITICARDS CBNA",
        "category": "revolving",
        "client_token": "prefi_tradeline",
    }

    def _attach(self, collection, rows):
        from sales_app.utils.prefi.adverse import attach_collections

        return attach_collections([collection], rows)[0]["matched_client_token"]

    def test_a_collection_does_not_attach_to_its_own_debt_row(self):
        collection = {"lender": "CITICARDS CBNA", "account_status": "OPEN"}
        own_row = {
            "account_name": "CITICARDS CBNA",
            "category": "collections",
            "client_token": "prefi_its_own_row",
        }
        self.assertIsNone(self._attach(collection, [own_row]))

    def test_its_own_row_does_not_block_a_real_tradeline_match(self):
        """The regression that hides behind the other one: two candidates make
        the match ambiguous, so a collection that attached correctly before
        stops attaching at all."""
        collection = {"lender": "CITICARDS CBNA", "account_status": "OPEN"}
        own_row = {
            "account_name": "CITICARDS CBNA",
            "category": "collections",
            "client_token": "prefi_its_own_row",
        }
        self.assertEqual(
            self._attach(collection, [self.TRADELINE, own_row]), "prefi_tradeline"
        )

    def test_a_genuine_tradeline_match_still_works(self):
        collection = {"lender": "CITICARDS CBNA", "account_status": "OPEN"}
        self.assertEqual(self._attach(collection, [self.TRADELINE]), "prefi_tradeline")

    def test_late_pays_are_protected_by_the_same_filter(self):
        """attach_late_pays shares _match_single_token, so a late pay whose
        lender matches a collection's could otherwise attach to a debt row."""
        from sales_app.utils.prefi.adverse import attach_late_pays

        late = {"lender": "CITICARDS CBNA", "account_status": "Open"}
        own_row = {
            "account_name": "CITICARDS CBNA",
            "category": "collections",
            "client_token": "prefi_its_own_row",
        }
        attached = attach_late_pays([late], [own_row])[0]["matched_client_token"]
        self.assertIsNone(attached)


class TheRemarkIsNotAnIdentityTests(SimpleTestCase):
    """The remark looks like a descriptor and behaves like a status.

    Two of adverse.py's four recognised remarks are the PAID forms of the
    other two -- "Charged off account." becomes "Paid charge off.", and
    collection_is_settled exists precisely because that transition happens.

    With the remark in the token, paying a collection off produced a new
    token, so the upsert filed a second row. This path never deletes, so the
    stale row stayed ticked at its old balance: paying a collection off would
    have INCREASED the client's counted debt, permanently. The mirror of the
    understatement this ticket fixes.
    """

    def test_a_charge_off_being_paid_keeps_its_token(self):
        before = dict(CITI, remark="Charged off account.", balance_amount=15085)
        after = dict(CITI, remark="Paid charge off.", balance_amount=0)
        self.assertEqual(
            _rows(before)[0]["client_token"], _rows(after)[0]["client_token"]
        )

    def test_a_collection_being_paid_keeps_its_token(self):
        before = dict(CITI, remark="Collection account.", balance_amount=4300)
        after = dict(CITI, remark="Paid collection.", balance_amount=0)
        self.assertEqual(
            _rows(before)[0]["client_token"], _rows(after)[0]["client_token"]
        )

    def test_a_full_payoff_moves_remark_status_and_balance_together(self):
        """All three mutate at once in practice. None of them may be in the
        key, or the row is duplicated rather than refreshed."""
        before = dict(
            CITI,
            remark="Charged off account.",
            account_status="OPEN",
            balance_amount=15085,
        )
        after = dict(
            CITI, remark="Paid charge off.", account_status="CLOSED", balance_amount=0
        )
        self.assertEqual(
            _rows(before)[0]["client_token"], _rows(after)[0]["client_token"]
        )

    def test_the_paid_row_replaces_rather_than_adds(self):
        """What the upsert does with the tokens above: one row, not two, and
        it stops counting."""
        before = _rows(dict(CITI, remark="Charged off account.", balance_amount=15085))[
            0
        ]
        after = _rows(dict(CITI, remark="Paid charge off.", balance_amount=0))[0]
        self.assertEqual(before["client_token"], after["client_token"])
        self.assertTrue(before["flag_for_including"])
        self.assertFalse(after["flag_for_including"])

    def test_no_mutable_field_reaches_the_identity(self):
        """status, balance and remark all change over an account's life. Only
        lender and year opened do not."""
        base = dict(
            CITI,
            remark="Charged off account.",
            account_status="OPEN",
            balance_amount=15085,
        )
        token = _rows(base)[0]["client_token"]
        for field, value in (
            ("remark", "Paid charge off."),
            ("account_status", "CLOSED"),
            ("balance_amount", 0),
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    _rows(dict(base, **{field: value}))[0]["client_token"],
                    token,
                    f"{field} changed the token; it moves over the account's life",
                )

    def test_the_fields_that_do_identify_it_still_do(self):
        base = dict(CITI, remark="Charged off account.")
        token = _rows(base)[0]["client_token"]
        self.assertNotEqual(
            _rows(dict(base, lender="OTHER BANK"))[0]["client_token"], token
        )
        self.assertNotEqual(
            _rows(dict(base, opened_year=2016))[0]["client_token"], token
        )
