"""Point the existing provenance exceptions at the row they actually describe.

EXSTNGIMPL-315 follow-up. The 8,043 rows written by ``import_field_provenance``
name no ``financial_status_id``, because its input CSV was a list of distinct
user_ids. For the 261 clients with more than one row that is ambiguous, and for
168 of them it is wrong: the page renders the newest row and the exception
belonged to an older one.

The repaired rows are still identifiable -- the "-1" repair wrote one of exactly
two values, 2.25 or 5.75, and 8,042 of the 8,043 clients own exactly one such
row. Anything ambiguous is deliberately left alone rather than guessed at: a
NULL keeps today's behaviour, which is the safe direction.
"""

from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from sales_app.models import FieldProvenance, FinancialStatus, Users


def _fs(uid, when, rate):
    return FinancialStatus.objects.create(
        user_id=uid,
        created_at=when,
        new_term_with_goodloan=180,
        level=1,
        mortgage_current_rate=Decimal(rate),
    )


def _exception(uid, financial_status_id=None):
    return FieldProvenance.objects.create(
        user_id=uid,
        field_key="mortgageCurrentRate",
        source="estimated",
        financial_status_id=financial_status_id,
    )


class BackfillPointsAnExceptionAtItsRowTests(TestCase):
    def _user(self, uid):
        Users.objects.create(user_id=uid, first_name="B", last_name=f"User{uid}")

    def test_one_repaired_row_is_claimed(self):
        self._user(9401)
        repaired = _fs(9401, date(2024, 3, 1), "5.75")
        _fs(9401, date(2026, 1, 22), "4.15")
        exc = _exception(9401)

        call_command("backfill_provenance_row_scope", "--apply")

        exc.refresh_from_db()
        self.assertEqual(exc.financial_status_id, repaired.financial_status_id)

    def test_two_repaired_rows_are_left_alone(self):
        """Ambiguous. A NULL keeps today's behaviour; a guess could mark the
        wrong row and there is no evidence left to settle it."""
        self._user(9402)
        _fs(9402, date(2024, 3, 1), "5.75")
        _fs(9402, date(2025, 3, 1), "2.25")
        exc = _exception(9402)

        call_command("backfill_provenance_row_scope", "--apply")

        exc.refresh_from_db()
        self.assertIsNone(exc.financial_status_id)

    def test_no_repaired_row_is_left_alone(self):
        self._user(9403)
        _fs(9403, date(2024, 3, 1), "4.15")
        exc = _exception(9403)

        call_command("backfill_provenance_row_scope", "--apply")

        exc.refresh_from_db()
        self.assertIsNone(exc.financial_status_id)

    def test_preview_is_the_default_and_writes_nothing(self):
        self._user(9404)
        _fs(9404, date(2024, 3, 1), "5.75")
        exc = _exception(9404)

        call_command("backfill_provenance_row_scope")

        exc.refresh_from_db()
        self.assertIsNone(exc.financial_status_id)

    def test_an_already_scoped_row_is_not_rewritten(self):
        self._user(9405)
        repaired = _fs(9405, date(2024, 3, 1), "5.75")
        other = _fs(9405, date(2025, 1, 1), "2.25")
        exc = _exception(9405, financial_status_id=other.financial_status_id)

        call_command("backfill_provenance_row_scope", "--apply")

        exc.refresh_from_db()
        self.assertEqual(exc.financial_status_id, other.financial_status_id)
        self.assertNotEqual(exc.financial_status_id, repaired.financial_status_id)


class ImportRecordsTheRowItMeansTests(TestCase):
    """A fresh import must not recreate the bug the backfill just cleaned up.

    ``import_field_provenance`` takes a CSV of user_ids, so it never knew which
    row it meant. It resolves one the same way the backfill does, and leaves the
    id NULL when it cannot -- never guesses.
    """

    def _csv(self, uid):
        import tempfile
        from pathlib import Path

        p = Path(tempfile.mkdtemp()) / "ids.csv"
        p.write_text(f"user_id\n{uid}\n", encoding="utf-8")
        return str(p)

    def test_the_import_names_the_repaired_row(self):
        Users.objects.create(user_id=9501, first_name="I", last_name="User9501")
        repaired = _fs(9501, date(2024, 3, 1), "5.75")
        _fs(9501, date(2026, 1, 22), "4.15")

        call_command("import_field_provenance", "--input-csv", self._csv(9501), "--apply")

        exc = FieldProvenance.objects.get(user_id=9501, field_key="mortgageCurrentRate")
        self.assertEqual(exc.financial_status_id, repaired.financial_status_id)

    def test_the_import_leaves_an_ambiguous_client_unscoped(self):
        Users.objects.create(user_id=9502, first_name="I", last_name="User9502")
        _fs(9502, date(2024, 3, 1), "5.75")
        _fs(9502, date(2025, 3, 1), "2.25")

        call_command("import_field_provenance", "--input-csv", self._csv(9502), "--apply")

        exc = FieldProvenance.objects.get(user_id=9502, field_key="mortgageCurrentRate")
        self.assertIsNone(exc.financial_status_id)
