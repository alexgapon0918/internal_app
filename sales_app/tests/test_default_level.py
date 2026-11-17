"""ISA-19: a missing level defaults to VA cash-out (VA evidence) or FHA cash-out (none).

Salvador, 2026-10-20: "Always have the default settings for loan program to be
either VA or FHA cash out, then we can analyze further to offer a second lien
product." Never Conventional (the EXSTNGIMPL-337 default) and never a bare 1
(the old model default, which asserted a VA loan nobody had checked).
"""

import datetime
import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from sales_app.client_types import (
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_VA_CASHOUT,
)
from sales_app.default_level import (
    EVIDENCE_NONE,
    EVIDENCE_SOFT_PULL,
    EVIDENCE_TITLE,
    EVIDENCE_VA_LOAN_DATE,
    decide_default_level,
    default_level,
    parse_va_loan_date,
)
from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    PropertyRecord,
    SoftPullEntry,
    Users,
)
from sales_app.tests.test_user_edit_row_selection import SignedInRepTestCase

TODAY = datetime.date(2026, 10, 20)


def title(current=(), history=()):
    """A PropertyDetail payload with these loan types, the shape deed.py reads."""
    return {
        "data": {
            "currentMortgages": [{"loanType": t, "position": "First"} for t in current],
            "mortgageHistory": [{"loanType": t} for t in history],
        }
    }


class TheRuleTests(SimpleTestCase):
    """decide_default_level: evidence in hand, no database."""

    def test_a_va_loan_date_means_va_cash_out(self):
        d = decide_default_level(va_loan_date="20190612", today=TODAY)
        self.assertEqual(
            (d.level, d.evidence), (LEVEL_VA_CASHOUT, EVIDENCE_VA_LOAN_DATE)
        )

    def test_every_stored_date_shape_counts(self):
        for value in ("20190612", "20190612.0", "2019-06-12", "06/12/2019"):
            with self.subTest(value=value):
                self.assertEqual(
                    decide_default_level(va_loan_date=value, today=TODAY).level,
                    LEVEL_VA_CASHOUT,
                )

    def test_a_date_that_cannot_be_a_va_loan_is_not_evidence(self):
        """Before the first VA home loan (22 Jun 1944), the 01/01/1900 placeholder,
        a future date, or garbage: none of them is a VA loan."""
        for value in ("19000101", "19440621", "20271231", "not a date", "0", ""):
            with self.subTest(value=value):
                d = decide_default_level(va_loan_date=value, today=TODAY)
                self.assertEqual((d.level, d.evidence), (LEVEL_FHA, EVIDENCE_NONE))

    def test_the_first_va_loan_day_counts(self):
        self.assertEqual(
            decide_default_level(va_loan_date="19440622", today=TODAY).level,
            LEVEL_VA_CASHOUT,
        )

    def test_a_current_va_lien_on_title_means_va_cash_out(self):
        d = decide_default_level(title_payload=title(current=["Va"]), today=TODAY)
        self.assertEqual((d.level, d.evidence), (LEVEL_VA_CASHOUT, EVIDENCE_TITLE))

    def test_a_va_lien_only_in_title_history_still_counts(self):
        """Refinanced out of a VA loan into a conventional one: still a veteran
        with the benefit, so still VA cash-out (not IRRRL, which a default never is)."""
        d = decide_default_level(
            title_payload=title(current=["Conventional"], history=["VA"]), today=TODAY
        )
        self.assertEqual((d.level, d.evidence), (LEVEL_VA_CASHOUT, EVIDENCE_TITLE))

    def test_the_vendor_loan_type_code_counts_too(self):
        payload = {
            "data": {"currentMortgages": [{"loanTypeCode": "VA", "loanType": ""}]}
        }
        self.assertEqual(
            decide_default_level(title_payload=payload, today=TODAY).level,
            LEVEL_VA_CASHOUT,
        )

    def test_a_title_with_no_va_lien_is_fha(self):
        d = decide_default_level(
            title_payload=title(current=["Fha"], history=["Conventional"]), today=TODAY
        )
        self.assertEqual((d.level, d.evidence), (LEVEL_FHA, EVIDENCE_NONE))

    def test_a_malformed_payload_is_no_evidence_not_a_crash(self):
        for payload in (
            {},
            {"data": None},
            {"data": {"currentMortgages": "x", "mortgageHistory": [1, None]}},
            [],
            "x",
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    decide_default_level(title_payload=payload, today=TODAY).level,
                    LEVEL_FHA,
                )

    def test_a_va_soft_pull_tradeline_means_va_cash_out(self):
        d = decide_default_level(soft_pull_va=True, today=TODAY)
        self.assertEqual((d.level, d.evidence), (LEVEL_VA_CASHOUT, EVIDENCE_SOFT_PULL))

    def test_no_evidence_is_fha_cash_out(self):
        d = decide_default_level(today=TODAY)
        self.assertEqual((d.level, d.evidence), (LEVEL_FHA, EVIDENCE_NONE))

    def test_the_default_is_never_conventional_irrrl_or_a_second_lien(self):
        payloads = (
            None,
            title(current=["Va"]),
            title(current=["Conventional"]),
            title(current=["Fha"]),
        )
        for va_date in (None, "20190612", "19000101"):
            for payload in payloads:
                for soft_pull in (False, True):
                    level = decide_default_level(
                        va_date, payload, soft_pull, TODAY
                    ).level
                    self.assertIn(level, (LEVEL_VA_CASHOUT, LEVEL_FHA))

    def test_parse_va_loan_date(self):
        self.assertEqual(parse_va_loan_date("20190612.0"), datetime.date(2019, 6, 12))
        self.assertIsNone(parse_va_loan_date("20191332"))
        self.assertIsNone(parse_va_loan_date(None))


class TheLookupTests(TestCase):
    """default_level: reads the client's title record and soft pull."""

    UID = 9701

    def test_a_title_hit_with_a_va_lien(self):
        PropertyRecord.objects.create(
            user_id=self.UID,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload=title(current=["Va"]),
        )
        self.assertEqual(default_level(user_id=self.UID).evidence, EVIDENCE_TITLE)

    def test_a_title_that_is_not_a_hit_is_ignored(self):
        PropertyRecord.objects.create(
            user_id=self.UID,
            address_used="X",
            outcome=PropertyRecord.Outcome.NO_MORTGAGE,
            payload=title(current=["Va"]),
        )
        self.assertEqual(default_level(user_id=self.UID).level, LEVEL_FHA)

    def test_a_va_mortgage_tradeline(self):
        SoftPullEntry.objects.create(
            user_id=self.UID,
            category="mortgage",
            lender="LOANCARE",
            subcategory="va_real_estate_mortgage_vetera",
            balance_amount=200000,
            payment_amount=1500,
        )
        self.assertEqual(default_level(user_id=self.UID).evidence, EVIDENCE_SOFT_PULL)

    def test_a_non_va_mortgage_tradeline_is_not_evidence(self):
        SoftPullEntry.objects.create(
            user_id=self.UID,
            category="mortgage",
            lender="LOANCARE",
            subcategory="conventional_re_mortgage",
            balance_amount=200000,
            payment_amount=1500,
        )
        self.assertEqual(default_level(user_id=self.UID).level, LEVEL_FHA)

    def test_a_client_being_created_has_only_the_date(self):
        self.assertEqual(default_level(va_loan_date="20190612").level, LEVEL_VA_CASHOUT)
        self.assertEqual(default_level().level, LEVEL_FHA)


class TheModelTests(TestCase):
    def test_a_row_created_without_a_level_is_not_filed_as_va(self):
        """default=1 filed it as VA cash-out. Now nothing is assumed."""
        Users.objects.create(
            user_id=9702, first_name="No", last_name="Level", zip_code="92101"
        )
        fs = FinancialStatus.objects.create(
            user_id=9702, created_at=TODAY, new_term_with_goodloan=360
        )
        fs.refresh_from_db()
        self.assertIsNone(fs.level)


class TheCreateViewTests(SignedInRepTestCase):
    """save_new_client_view: the Add Client page's JSON endpoint."""

    def setUp(self):
        self.sign_in()

    def _create(self, last_name, **extra):
        data = {
            "first_name": "New",
            "last_name": last_name,
            "zip": "92101",
            "created_date": "10/20/2026",
            "new_term_with_goodloan": "360",
        }
        data.update(extra)
        response = self.client.post("/save-new-client", data)
        self.assertTrue(response.json()["success"], response.json())
        return FinancialStatus.objects.get(user_id=response.json()["user_id"])

    def test_no_type_and_a_va_loan_date_is_va_cash_out(self):
        self.assertEqual(
            self._create("Vadate", type="", va_loan_date="06/12/2019").level,
            LEVEL_VA_CASHOUT,
        )

    def test_no_type_and_no_va_evidence_is_fha_cash_out(self):
        self.assertEqual(self._create("Noevidence", type="").level, LEVEL_FHA)

    def test_an_unrecognised_type_falls_to_the_evidence_not_conventional(self):
        self.assertEqual(self._create("Garbage", type="NOT_A_PRODUCT").level, LEVEL_FHA)

    def test_the_reps_choice_wins_over_the_evidence(self):
        fs = self._create("Chosen", type="CONVENTIONAL", va_loan_date="06/12/2019")
        self.assertEqual(fs.level, LEVEL_CONVENTIONAL)


class TheEditViewTests(SignedInRepTestCase):
    """save_user_edit_view on a client stored with no level (the 10,904)."""

    UID = 9703

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID,
            first_name="Edit",
            last_name="Null9703",
            address="3 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
        )
        self.fs = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=datetime.date(2025, 6, 1),
            new_term_with_goodloan=360,
            level=None,
        )

    def _post(self, **extra):
        data = {"first_name": "Edit", "last_name": "Null9703", "zip": "92101"}
        data.update(extra)
        response = self.client.post(f"/user/{self.UID}/edit/save/", data)
        self.assertTrue(response.json()["success"], response.json())
        self.fs.refresh_from_db()

    def test_a_null_level_with_a_va_title_becomes_va_cash_out(self):
        PropertyRecord.objects.create(
            user_id=self.UID,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload=title(current=["Conventional"], history=["Va"]),
        )
        self._post(type="")
        self.assertEqual(self.fs.level, LEVEL_VA_CASHOUT)

    def test_a_null_level_with_no_evidence_becomes_fha_not_conventional(self):
        self._post(type="")
        self.assertEqual(self.fs.level, LEVEL_FHA)

    def test_a_va_date_typed_in_the_same_save_counts(self):
        self._post(type="", va_loan_date="06/12/2019")
        self.assertEqual(self.fs.level, LEVEL_VA_CASHOUT)

    def test_a_stored_level_is_never_replaced_by_the_default(self):
        self.fs.level = LEVEL_DSCR
        self.fs.save()
        PropertyRecord.objects.create(
            user_id=self.UID,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload=title(current=["Va"]),
        )
        self._post(type="")
        self.assertEqual(self.fs.level, LEVEL_DSCR)


class TheBackfillCommandTests(TestCase):
    """apply_default_level: previews by default, writes with --apply, reverts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.audit = os.path.join(self.tmp, "audit.jsonl")
        for uid in (9711, 9712, 9713, 9714):
            Users.objects.create(
                user_id=uid, first_name="Bf", last_name=f"Client{uid}", zip_code="92101"
            )
        mk = lambda uid, **kw: FinancialStatus.objects.create(
            user_id=uid, created_at=TODAY, new_term_with_goodloan=360, **kw
        )
        self.va_date = mk(9711, level=None, va_loan_date="20190612")
        self.va_title = mk(9712, level=None)
        PropertyRecord.objects.create(
            user_id=9712,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload=title(current=["Va"]),
        )
        self.none = mk(9713, level=None)
        self.has_level = mk(9714, level=LEVEL_DSCR)

    def _run(self, *args):
        out = StringIO()
        call_command("apply_default_level", *args, stdout=out)
        return out.getvalue()

    def _levels(self):
        return {
            fs.user_id: fs.level
            for fs in FinancialStatus.objects.filter(
                user_id__in=(9711, 9712, 9713, 9714)
            )
        }

    def test_a_bare_run_writes_nothing(self):
        out = self._run()
        self.assertIn("rows with no level: 3", out)
        self.assertIn("preview only", out)
        self.assertEqual(
            self._levels(), {9711: None, 9712: None, 9713: None, 9714: LEVEL_DSCR}
        )
        self.assertFalse(ClientFieldEdit.objects.exists())

    def test_apply_needs_an_operator(self):
        with self.assertRaises(CommandError):
            self._run("--apply")

    def test_apply_writes_the_default_an_edit_row_and_an_audit_line(self):
        self._run("--apply", "--operator", "tester", "--audit-file", self.audit)
        self.assertEqual(
            self._levels(),
            {
                9711: LEVEL_VA_CASHOUT,
                9712: LEVEL_VA_CASHOUT,
                9713: LEVEL_FHA,
                9714: LEVEL_DSCR,
            },
        )
        edits = ClientFieldEdit.objects.filter(
            screen="default_level", field_key="level"
        )
        self.assertEqual(edits.count(), 3)
        self.assertTrue(
            all(e.edited_by == "system:default-level (tester)" for e in edits)
        )
        self.assertIn("VA lien on the title record", edits.get(user_id=9712).note)
        with open(self.audit) as handle:
            lines = [json.loads(line) for line in handle]
        self.assertEqual(
            {(e["user_id"], e["new_level"], e["evidence"]) for e in lines},
            {(9711, 1, "va_loan_date"), (9712, 1, "title"), (9713, 3, "none")},
        )

    def test_a_level_set_after_the_preview_is_not_overwritten(self):
        """A rep chose a type between preview and apply: the guard skips it."""
        FinancialStatus.objects.filter(pk=self.none.pk).update(level=LEVEL_CONVENTIONAL)
        out = self._run("--apply", "--operator", "tester", "--audit-file", self.audit)
        self.assertEqual(self._levels()[9713], LEVEL_CONVENTIONAL)
        self.assertIn("wrote 2 levels", out)

    def test_revert_restores_null_and_keeps_the_history(self):
        self._run("--apply", "--operator", "tester", "--audit-file", self.audit)
        FinancialStatus.objects.filter(pk=self.none.pk).update(
            level=LEVEL_DSCR
        )  # a rep changed it since
        self._run("--revert", self.audit)  # preview
        self.assertEqual(self._levels()[9711], LEVEL_VA_CASHOUT)
        out = self._run("--revert", self.audit, "--apply", "--operator", "tester")
        self.assertIn("reverted 2", out)
        self.assertEqual(
            self._levels(), {9711: None, 9712: None, 9713: LEVEL_DSCR, 9714: LEVEL_DSCR}
        )
        # Append-only: the original three plus two revert rows.
        self.assertEqual(
            ClientFieldEdit.objects.filter(screen="default_level").count(), 5
        )

    def test_limit_and_user_ids(self):
        self.assertIn("rows with no level: 1", self._run("--user-ids", "9713"))
        self.assertIn("rows with no level: 2", self._run("--limit", "2"))
