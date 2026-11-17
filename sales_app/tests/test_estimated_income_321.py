"""EXSTNGIMPL-321: estimated income, materialised.

WHY A COLUMN AND NOT AN EXPRESSION. Salvador kept the Income filter and asked it
to use the same calculation the client page shows. That calculation is
`total_monthly_payment * 100 / debt_to_income * 12`, and `total_monthly_payment`
is not a column: `services.py` branches on client level, calls an amortisation
formula (`calculate_payment_without_escrow`) for level 2 behind a
`loan_amount_supported_by_payment` guard, and for everything else consults
soft-pull HELOC provenance to decide whether the stored `monthly_payment` should
override the categorised sum. Mirroring that in SQL is a reimplementation, and
`_sort_nmb_subquery` has already drifted from its Python twice.

So the figure is computed exactly once, by the Python that already computes it,
and stored. There is then nothing to keep in step.

WHY A SEPARATE MANAGED TABLE and not a column on `financial_status`: that table
is `managed = False`, so Django never creates the column and it has to be applied
to prod by hand. Worse, `_user_positional_data` reads financial_status columns BY
POSITION across dozens of call sites, so the model's field order is a contract.
A managed side table keyed on a plain `user_id` -- the pattern `property_entries`
and `household_members` already use -- avoids both.
"""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from sales_app.client_filters import FILTERS_BY_KEY, apply_client_filters
from sales_app.models import (
    ClientEstimatedIncome,
    FinancialMetrics,
    FinancialStatus,
    Users,
)


def _user(uid):
    return Users.objects.create(
        user_id=uid,
        first_name="Inc",
        last_name=f"User{uid}",
        address="1 Test St",
        zip_code="92101",
        city="San Diego",
        state="CA",
        email=f"inc{uid}@example.com",
        phone_number="6195550100",
    )


def _fs(uid, **extra):
    fields = {
        "user_id": uid,
        "created_at": date(2026, 6, 1),
        "new_term_with_goodloan": 360,
        "level": 1,
        "home_market_value": Decimal("600000"),
        "mortgage_overall_balance": Decimal("300000"),
        "mortgage_monthly_payment": Decimal("2000"),
        "monthly_payment": Decimal("3500"),
        "resolving_debt": Decimal("40000"),
        "resolving_debt_monthly_payment": Decimal("900"),
        "installment_debt": Decimal("20000"),
        "installment_total_monthly_payment": Decimal("400"),
        "auto_loan_total_balance": Decimal("15000"),
    }
    fields.update(extra)
    return FinancialStatus.objects.create(**fields)


class TheFigureIsStoredOnSaveTests(TestCase):
    """The write path. The row has to appear without anyone remembering to ask."""

    def test_saving_a_financial_status_row_stores_an_income_figure(self):
        _user(9500)
        FinancialMetrics.objects.create(user_id=9500, debt_to_income=35)
        fs = _fs(9500)

        row = ClientEstimatedIncome.objects.get(user_id=9500)
        self.assertIsNotNone(row.annual_income)
        self.assertEqual(row.source_financial_status_id, fs.financial_status_id)

    def test_the_stored_figure_is_what_the_client_page_shows(self):
        """The whole point of materialising: the filter and the page cannot
        disagree, because only one of them does the arithmetic."""
        from sales_app.views import get_user_financial_data

        _user(9501)
        FinancialMetrics.objects.create(user_id=9501, debt_to_income=35)
        _fs(9501)

        page = get_user_financial_data(9501)["calculated_data"]["calculatedData"]
        shown = page.get("estimatedAnnualSalary")
        stored = ClientEstimatedIncome.objects.get(user_id=9501).annual_income

        self.assertIsNotNone(shown, "fixture produced no income on the page")
        self.assertAlmostEqual(float(stored), float(shown), places=2)

    def test_a_second_save_updates_rather_than_duplicating(self):
        _user(9502)
        FinancialMetrics.objects.create(user_id=9502, debt_to_income=35)
        fs = _fs(9502)
        first = ClientEstimatedIncome.objects.get(user_id=9502).annual_income

        fs.resolving_debt_monthly_payment = Decimal("1800")
        fs.save()

        self.assertEqual(ClientEstimatedIncome.objects.filter(user_id=9502).count(), 1)
        self.assertNotEqual(
            ClientEstimatedIncome.objects.get(user_id=9502).annual_income, first
        )

    def test_income_is_null_when_there_is_no_dti_to_divide_by(self):
        """`services.py` returns None when dti or the payment total is 0 -- the
        figure is undefined, not zero, and a zero would answer every 'income >='
        filter at the bottom of the range."""
        _user(9503)
        _fs(9503)  # no FinancialMetrics row at all, so no dti
        row = ClientEstimatedIncome.objects.get(user_id=9503)
        self.assertIsNone(row.annual_income)

    def test_a_cached_savings_only_write_does_not_recompute(self):
        """Mirrors the guard the savings receiver already carries, so a
        bulk_update of one cached column does not trigger the whole engine."""
        _user(9504)
        FinancialMetrics.objects.create(user_id=9504, debt_to_income=35)
        fs = _fs(9504)
        ClientEstimatedIncome.objects.filter(user_id=9504).update(
            annual_income=Decimal("123456.78")
        )

        fs.save(update_fields=["cached_monthly_savings"])

        self.assertEqual(
            ClientEstimatedIncome.objects.get(user_id=9504).annual_income,
            Decimal("123456.78"),
        )


class TheIncomeFilterTests(TestCase):
    """The read path."""

    def setUp(self):
        _user(9510)
        FinancialMetrics.objects.create(user_id=9510, debt_to_income=35)
        _fs(9510)
        _user(9511)
        FinancialMetrics.objects.create(user_id=9511, debt_to_income=10)
        _fs(9511)

    def _ids(self, params, *uids):
        qs, _ = apply_client_filters(Users.objects.filter(user_id__in=uids), params)
        return set(qs.values_list("user_id", flat=True))

    def test_the_filter_is_enabled_now_that_a_source_exists(self):
        self.assertTrue(FILTERS_BY_KEY["income"].enabled)

    def test_it_is_a_minimum_not_a_maximum(self):
        """Labelled 'Estimated income (min $)', so the operator is >=."""
        low = ClientEstimatedIncome.objects.get(user_id=9510).annual_income
        high = ClientEstimatedIncome.objects.get(user_id=9511).annual_income
        # dti 10 implies a far larger income than dti 35 for the same payments
        self.assertGreater(high, low)

        cutoff = int((low + high) / 2)
        self.assertEqual(self._ids({"income": str(cutoff)}, 9510, 9511), {9511})

    def test_a_client_with_no_income_figure_does_not_answer_a_bound(self):
        _user(9512)
        _fs(9512)  # no dti -> NULL income
        self.assertNotIn(9512, self._ids({"income": "0"}, 9510, 9511, 9512))

    def test_it_reveals_a_column(self):
        self.assertTrue(FILTERS_BY_KEY["income"].reveal)


class BackfillCommandTests(TestCase):
    """225,000 clients already have rows that no save will touch again."""

    def test_it_fills_in_a_client_with_no_row_yet(self):
        from django.core.management import call_command

        _user(9520)
        FinancialMetrics.objects.create(user_id=9520, debt_to_income=35)
        _fs(9520)
        ClientEstimatedIncome.objects.filter(user_id=9520).delete()

        call_command(
            "backfill_estimated_income", "--user-id", "9520", "--commit", verbosity=0
        )

        self.assertIsNotNone(
            ClientEstimatedIncome.objects.get(user_id=9520).annual_income
        )

    def test_without_commit_it_writes_nothing(self):
        """Dry-run is the default, not an opt-in: a command that can touch
        225,000 rows should need a second, deliberate invocation."""
        from django.core.management import call_command

        _user(9522)
        FinancialMetrics.objects.create(user_id=9522, debt_to_income=35)
        _fs(9522)
        ClientEstimatedIncome.objects.filter(user_id=9522).delete()

        call_command("backfill_estimated_income", "--user-id", "9522", verbosity=0)

        self.assertFalse(ClientEstimatedIncome.objects.filter(user_id=9522).exists())

    def test_dry_run_writes_nothing(self):
        """The house default for anything touching 225k rows."""
        from django.core.management import call_command

        _user(9521)
        FinancialMetrics.objects.create(user_id=9521, debt_to_income=35)
        _fs(9521)
        ClientEstimatedIncome.objects.filter(user_id=9521).delete()

        call_command(
            "backfill_estimated_income", "--user-id", "9521", "--dry-run", verbosity=0
        )

        self.assertFalse(ClientEstimatedIncome.objects.filter(user_id=9521).exists())


class ResumeKeyTests(TestCase):
    """Which rows a restart re-does -- the difference between a 21h run and a
    29h one that loses its first 8 hours.

    The full-book run died four times (an ended session, a console Ctrl+C, a
    laptop sleep, and a deliberate stop), and under ``--only-missing`` three of
    those four restarts bought NOTHING: that flag keys on
    ``annual_income IS NULL``, so the ~53,000 clients whose row is a stored
    NULL are recomputed on every single attempt. A stored NULL is not a gap --
    it is the recorded answer "computed, nothing derivable" -- so recomputing
    it cannot change it.

    ``--skip-computed`` keys on "has a row at all" instead. Both flags are kept:
    --only-missing is still the right choice after a formula change, when the
    NULLs genuinely must be revisited.
    """

    def _seed(self, uid, dti=35):
        _user(uid)
        FinancialMetrics.objects.create(user_id=uid, debt_to_income=dti)
        _fs(uid)
        ClientEstimatedIncome.objects.filter(user_id=uid).delete()

    def _seed_stored_row(self, uid, income, dti=35):
        """A pre-existing row with a sentinel source id.

        The sentinel is the observable: re-processing rewrites
        ``source_financial_status_id`` to the real financial_status id, and
        unlike ``computed_at`` it does not depend on auto_now semantics. Row
        content alone cannot tell us -- update_or_create rewrites the same
        values, which is exactly why the redo was invisible in production.
        """
        self._seed(uid, dti=dti)
        ClientEstimatedIncome.objects.create(
            user_id=uid, annual_income=income, source_financial_status_id=-1
        )

    def _was_reprocessed(self, uid):
        row = ClientEstimatedIncome.objects.get(user_id=uid)
        return row.source_financial_status_id != -1

    # --- the existing flag: pinned so the fix cannot quietly change it -------

    def test_only_missing_skips_a_client_who_already_has_a_figure(self):
        from django.core.management import call_command

        self._seed_stored_row(9530, Decimal("123456.00"))

        call_command(
            "backfill_estimated_income", "--commit", "--only-missing", verbosity=0
        )

        self.assertFalse(self._was_reprocessed(9530))

    def test_only_missing_REDOES_a_stored_null(self):
        """The 53,000-row trap, pinned. This is not a bug to fix in place --
        it is what the flag means -- but it must be visible in a test."""
        from django.core.management import call_command

        self._seed_stored_row(9531, None)

        call_command(
            "backfill_estimated_income", "--commit", "--only-missing", verbosity=0
        )

        self.assertTrue(
            self._was_reprocessed(9531),
            "--only-missing is defined as keying on annual_income IS NULL; if "
            "this stops being true the 29h/21h tradeoff in the launcher is wrong",
        )

    # --- the new flag -------------------------------------------------------

    def test_skip_computed_skips_a_stored_null(self):
        """The whole point: a restart does not redo the NULL population."""
        from django.core.management import call_command

        self._seed_stored_row(9532, None)

        call_command(
            "backfill_estimated_income", "--commit", "--skip-computed", verbosity=0
        )

        self.assertFalse(self._was_reprocessed(9532))

    def test_skip_computed_skips_a_stored_figure(self):
        from django.core.management import call_command

        self._seed_stored_row(9533, Decimal("123456.00"))

        call_command(
            "backfill_estimated_income", "--commit", "--skip-computed", verbosity=0
        )

        self.assertFalse(self._was_reprocessed(9533))

    def test_skip_computed_still_fills_a_client_with_no_row(self):
        """Skipping computed rows must not turn into skipping everything --
        the run still has 149,000 untouched clients to get through."""
        from django.core.management import call_command

        self._seed(9534)

        call_command(
            "backfill_estimated_income", "--commit", "--skip-computed", verbosity=0
        )

        self.assertIsNotNone(
            ClientEstimatedIncome.objects.get(user_id=9534).annual_income
        )

    def test_the_two_flags_disagree_about_exactly_one_population(self):
        """A negative control for the pair: same stored NULL, same command,
        opposite outcomes. If both flags behaved alike this would fail, and
        every claim about the resume cost would be unfounded."""
        from django.core.management import call_command

        self._seed_stored_row(9535, None)
        self._seed_stored_row(9536, None)

        call_command(
            "backfill_estimated_income",
            "--commit",
            "--only-missing",
            "--user-id",
            "9535",
            verbosity=0,
        )
        call_command(
            "backfill_estimated_income",
            "--commit",
            "--skip-computed",
            "--user-id",
            "9536",
            verbosity=0,
        )

        self.assertTrue(self._was_reprocessed(9535), "--only-missing should redo it")
        self.assertFalse(self._was_reprocessed(9536), "--skip-computed should skip it")
