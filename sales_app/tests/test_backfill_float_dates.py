"""backfill_float_dates: decimal-written dates rewritten on every client file.

"20200910.0" and "196805.0" are the same dates as "20200910" and "196805"; the
command rewrites those and only reports values that are no date at all.
"""

from datetime import date
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase

from sales_app.household_property import canonical
from sales_app.management.commands import backfill_float_dates as cmd
from sales_app.models import ClientFieldEdit, FinancialStatus, Users
from sales_app.signals import financial_status_refresh_cached_savings


class Canonical(SimpleTestCase):
    def test_a_real_date_loses_its_float_tail(self):
        self.assertEqual(canonical("original_loan_date", "20200910.0"), "20200910")
        self.assertEqual(canonical("va_loan_date", " 20200910.00 "), "20200910")
        self.assertEqual(canonical("birth_date", "196805.0"), "196805")

    def test_anything_that_is_not_a_date_is_left_alone(self):
        for column, value in (
            ("birth_date", "199100.0"),  # month 00
            ("birth_date", "199100"),
            ("birth_date", "0"),
            ("birth_date", "0.0"),
            ("birth_date", "19680512.0"),  # a whole date in a month column
            ("original_loan_date", "20201345.0"),
            ("original_loan_date", "202009.0"),
            ("original_loan_date", "20200910"),
            ("original_loan_date", None),
            ("lender", "20200910.0"),
        ):
            with self.subTest(column=column, value=value):
                self.assertEqual(canonical(column, value), value)


class BackfillFloatDates(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(
            user_id=948201, first_name="Pat", last_name="Float", birth_date="196805.0"
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            original_loan_date="20200910.0",
            va_loan_date="20210101",
            new_term_with_goodloan=360,
        )
        # Not in any household: the household backfill never reached it.
        self.odd = Users.objects.create(
            user_id=948202, first_name="Sam", last_name="Odd", birth_date="199100"
        )
        self.zero = Users.objects.create(
            user_id=948203, first_name="Lee", last_name="Zero", birth_date="0"
        )

    def test_a_dry_run_reports_and_writes_nothing(self):
        out = StringIO()
        call_command("backfill_float_dates", "--sample", "5", stdout=out)
        text = out.getvalue()
        self.assertIn("DRY RUN -- nothing written", text)
        self.assertIn("Client files to be changed: 1", text)
        self.assertIn("  birth_date: 1", text)
        self.assertIn("  original_loan_date: 1", text)
        self.assertIn(
            f"client 948201: birth_date; original_loan_date (row {self.fs.pk})", text
        )
        impossible = text.split("Not dates")[1]
        self.assertIn("  birth_date: 2\n", impossible)
        self.assertIn("    '199100': 1\n", impossible)
        self.assertIn("    '0': 1\n", impossible)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birth_date, "196805.0")
        self.assertFalse(ClientFieldEdit.objects.exists())

    def test_apply_rewrites_logs_and_leaves_impossible_values(self):
        with patch.object(
            cmd, "_refresh_cached_savings", wraps=cmd._refresh_cached_savings
        ) as refresh, patch.object(
            FinancialStatus, "save", autospec=True, side_effect=FinancialStatus.save
        ) as save:
            call_command("backfill_float_dates", "--apply", stdout=StringIO())
        # One save of the row, one recalculation, though two files changed.
        self.assertEqual(save.call_count, 1)
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(refresh.call_args.args[0].pk, self.fs.pk)

        self.user.refresh_from_db()
        self.fs.refresh_from_db()
        self.assertEqual(self.user.birth_date, "196805")
        self.assertEqual(self.fs.original_loan_date, "20200910")
        self.assertEqual(self.fs.va_loan_date, "20210101")
        self.odd.refresh_from_db()
        self.zero.refresh_from_db()
        self.assertEqual(self.odd.birth_date, "199100")
        self.assertEqual(self.zero.birth_date, "0")

        edits = {
            e.field_key: e
            for e in ClientFieldEdit.objects.filter(
                user_id=948201, screen="date_backfill"
            )
        }
        self.assertEqual(set(edits), {"birth_date", "original_loan_date"})
        self.assertEqual(edits["original_loan_date"].old_value, "20200910.0")
        self.assertEqual(edits["original_loan_date"].financial_status_id, self.fs.pk)
        self.assertIsNone(edits["birth_date"].financial_status_id)
        self.assertIn('"196805.0"', edits["birth_date"].note)

        # The per-save recalculation is reconnected afterwards.
        self.assertTrue(
            post_save.disconnect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        )
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )

        # A second run finds nothing left to do.
        out = StringIO()
        call_command("backfill_float_dates", "--apply", stdout=out)
        self.assertIn("Client files changed: 0", out.getvalue())

    def test_limit_stops_after_n_client_files(self):
        Users.objects.create(
            user_id=948204, first_name="Kim", last_name="Two", birth_date="197001.0"
        )
        out = StringIO()
        call_command("backfill_float_dates", "--apply", "--limit", "1", stdout=out)
        self.assertIn("Stopped at --limit 1.", out.getvalue())
        self.assertEqual(Users.objects.get(pk=948204).birth_date, "197001.0")
