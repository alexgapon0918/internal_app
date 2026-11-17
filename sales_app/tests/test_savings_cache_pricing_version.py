"""A product base-rate change reaches every surface at once.

Before this, two copies of a client's savings outlived a base-rate change:

* the engine's result cache (views.get_user_financial_data_from_objects) was
  keyed on the client's own row and own rate only, so it served the old
  figures for up to an hour while a freshly computed book showed the new ones;
* financial_status.cached_monthly_savings -- the client list's Saving column
  and its sort -- was rewritten only when the client's own row was saved, so
  it kept the old figure until someone ran precompute_savings by hand.

Now the cache key carries pricing_version() (every global pricing input), and
a BaseRate save marks the product's clients stale (NULL) in the same
transaction and recomputes them after commit (sales_app/savings_refresh.py).
"""

import tempfile
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase, override_settings

from sales_app import savings_refresh
from sales_app.models import (
    BaseRate,
    ClientBaseRateOverride,
    ConformingLoanLimit,
    FhaCalculation,
    FinancialStatus,
    Users,
)
from sales_app.pricing_version import (
    code_fingerprint,
    forget_pricing_version,
    loan_limit_in_force,
    pricing_version,
)
from sales_app.views import (
    _sort_cached_savings_subquery,
    get_user_financial_data,
    get_user_financial_data_from_objects,
)

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

VA_CASHOUT = 1  # client_type "cashout"
IRRRL = 2  # client_type "irrrl"


def _user(uid):
    return Users.objects.create(
        user_id=uid,
        first_name="Rate",
        last_name=f"Client{uid}",
        address="1 Test St",
        zip_code="92101",
        city="San Diego",
        state="CA",
        email=f"rate{uid}@example.com",
        phone_number="6195550100",
        fico=720,
    )


def _fs(uid, level=VA_CASHOUT, **extra):
    """Saved through the ORM, so signals.py stores its cached savings."""
    fields = {
        "user_id": uid,
        "created_at": date(2026, 6, 1),
        "new_term_with_goodloan": 360,
        "level": level,
        "home_market_value": Decimal("600000"),
        "purchase_price": Decimal("450000"),
        "mortgage_overall_balance": Decimal("300000"),
        "mortgage_monthly_payment": Decimal("2000"),
        "mortgage_current_rate": Decimal("7.5"),
        "mortgage_term_length": 360,
        "original_loan_date": "20230601",
        "monthly_payment": Decimal("3500"),
        "resolving_debt": Decimal("40000"),
        "resolving_debt_monthly_payment": Decimal("900"),
        "installment_debt": Decimal("20000"),
        "installment_total_monthly_payment": Decimal("400"),
        "auto_loan_total_balance": Decimal("15000"),
    }
    fields.update(extra)
    return FinancialStatus.objects.create(**fields)


def _fresh_savings(uid):
    """What the client page and a book compute right now, with no cache."""
    calc = get_user_financial_data(uid)["calculated_data"]["calculatedData"]
    return calc["totalMonthlySavingsWithTaxes"]


def _cached_engine_savings(uid):
    """The engine through its result cache (bulk PDFs, --use-cache)."""
    user = Users.objects.prefetch_related("financialstatus_set").get(pk=uid)
    fs = FinancialStatus.objects.filter(user_id=uid).latest("created_at")
    result = get_user_financial_data_from_objects(user, fs, {}, use_cache=True)
    return result["calculated_data"]["calculatedData"]["totalMonthlySavingsWithTaxes"]


def _list_savings(uid):
    """The client list's Saving column: the latest row's cached value."""
    return (
        Users.objects.filter(pk=uid)
        .annotate(s=_sort_cached_savings_subquery())
        .values_list("s", flat=True)
        .get()
    )


def _cents(value):
    return None if value is None else Decimal(str(value)).quantize(Decimal("0.01"))


def _set_rate(client_type, rate):
    row = BaseRate.objects.get(client_type=client_type)
    row.base_rate = Decimal(rate)
    row.save()


class PricingVersionTests(TestCase):
    def test_stable_while_nothing_changes(self):
        self.assertEqual(pricing_version(), pricing_version())

    def test_moves_with_any_product_rate_even_one_written_without_signals(self):
        """Read from the table on every call, so a migration or raw SQL counts
        too, and every gunicorn worker sees it at once."""
        before = pricing_version()
        BaseRate.objects.filter(client_type="dscr").update(base_rate=Decimal("0.0999"))
        self.assertNotEqual(pricing_version(), before)

    def test_moves_with_the_conforming_loan_limit_in_force(self):
        """An edit on the Base Rates page writes the table; no deploy needed."""
        before = pricing_version()
        ConformingLoanLimit.objects.filter(effective=loan_limit_in_force()[0]).update(
            baseline=700_000
        )
        self.assertNotEqual(pricing_version(), before)

    def test_unreadable_inputs_never_hit_the_cache(self):
        with patch(
            "sales_app.pricing_version._database_inputs",
            side_effect=DatabaseError("no table"),
        ), self.assertLogs("sales_app.pricing_version", level="ERROR"):
            self.assertNotEqual(pricing_version(), pricing_version())


class CodeFingerprintTests(SimpleTestCase):
    """Rate sheets are refreshed by adding a JSON file, with no code change, and
    the cache table outlives a deploy: the fingerprint has to see the files."""

    def tearDown(self):
        code_fingerprint.cache_clear()

    def fingerprint(self, sheets_dir):
        code_fingerprint.cache_clear()
        with patch("sales_app.rate_sheets.pricer.SHEETS_DIR", sheets_dir):
            return code_fingerprint()

    def test_moves_with_a_new_or_edited_rate_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            sheets = Path(tmp)
            first = sheets / "acme_va_2026-10-14.json"
            first.write_text('{"lender": "Acme"}')
            before = self.fingerprint(sheets)
            self.assertEqual(self.fingerprint(sheets), before)

            first.write_text('{"lender": "Acme", "edited": true}')
            edited = self.fingerprint(sheets)
            self.assertNotEqual(edited, before)

            (sheets / "acme_va_2026-11-01.json").write_text('{"lender": "Acme"}')
            self.assertNotEqual(self.fingerprint(sheets), edited)


@override_settings(PRICING_VERSION_MAX_AGE_SECONDS=60)
class PricingVersionMemoTests(TestCase):
    """Bulk paths read the token once per client; the memo keeps that to one
    pair of queries per process per max-age window."""

    def setUp(self):
        forget_pricing_version()
        self.addCleanup(forget_pricing_version)

    def test_reuses_the_token_within_max_age(self):
        before = pricing_version()
        with self.assertNumQueries(0):
            self.assertEqual(pricing_version(), before)

    def test_a_base_rate_save_in_this_process_clears_it_at_once(self):
        before = pricing_version()
        _set_rate("dscr", "0.0999")
        self.assertNotEqual(pricing_version(), before)

    def test_fresh_reads_through_the_memo(self):
        before = pricing_version()
        BaseRate.objects.filter(client_type="dscr").update(base_rate=Decimal("0.0999"))
        self.assertEqual(pricing_version(), before)
        self.assertNotEqual(pricing_version(fresh=True), before)

    def test_expires_after_max_age(self):
        before = pricing_version()
        BaseRate.objects.filter(client_type="dscr").update(base_rate=Decimal("0.0999"))
        with patch("sales_app.pricing_version.time.monotonic", return_value=10**9):
            self.assertNotEqual(pricing_version(), before)


@override_settings(CACHES=LOCMEM)
class EngineCacheFollowsTheBaseRateTests(TestCase):
    def setUp(self):
        _user(9701)
        _fs(9701)

    def test_a_rate_change_is_seen_through_the_cache_immediately(self):
        old = _cached_engine_savings(9701)  # warms the cache
        self.assertIsNotNone(old)

        # .update(): no signal fires. Only the cache key can catch this.
        BaseRate.objects.filter(client_type="cashout").update(
            base_rate=Decimal("0.05000")
        )

        new = _cached_engine_savings(9701)
        self.assertNotEqual(new, old)
        self.assertEqual(new, _fresh_savings(9701))

    def test_nothing_changed_still_hits_the_cache(self):
        first = _cached_engine_savings(9701)
        with patch("sales_app.views.UserFinancialStatus", side_effect=AssertionError):
            self.assertEqual(_cached_engine_savings(9701), first)


@override_settings(CACHES=LOCMEM, SAVINGS_REFRESH_IN_BACKGROUND=False)
class CachedSavingsFollowTheBaseRateTests(TestCase):
    def setUp(self):
        _user(9711)
        _fs(9711)  # VA cash-out: priced off "cashout"
        _user(9712)
        _fs(9712, level=IRRRL)  # another product
        _user(9713)
        _fs(9713)  # VA cash-out with its own rate
        ClientBaseRateOverride.objects.create(
            user_id=9713, base_rate=Decimal("0.05500"), set_by="rep"
        )

    def _cached(self, uid):
        return FinancialStatus.objects.get(user_id=uid).cached_monthly_savings

    def test_the_rate_change_marks_the_product_stale_in_its_own_transaction(self):
        self.assertIsNotNone(self._cached(9711))
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            _set_rate("cashout", "0.05000")
        self.assertIsNone(self._cached(9711))
        self.assertEqual(len(callbacks), 1)

    def test_then_recomputes_it_after_commit_and_every_surface_agrees(self):
        old = self._cached(9711)
        _cached_engine_savings(9711)  # a warm engine cache must not leak through

        with self.captureOnCommitCallbacks(execute=True):
            _set_rate("cashout", "0.05000")

        fresh = _fresh_savings(9711)
        self.assertNotEqual(_cents(fresh), old)
        self.assertEqual(self._cached(9711), _cents(fresh))
        self.assertEqual(_list_savings(9711), _cents(fresh))
        self.assertEqual(_cached_engine_savings(9711), fresh)

    def test_clients_the_rate_cannot_move_are_left_alone(self):
        other = self._cached(9712)
        own_rate = self._cached(9713)
        with self.captureOnCommitCallbacks(execute=False):
            _set_rate("cashout", "0.05000")
        self.assertEqual(self._cached(9712), other)
        self.assertEqual(self._cached(9713), own_rate)

    def test_an_unchanged_save_marks_nothing(self):
        """The Base Rates page saves on every submit."""
        rate = BaseRate.objects.get(client_type="cashout").base_rate
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            _set_rate("cashout", str(rate))
        self.assertIsNotNone(self._cached(9711))
        self.assertEqual(callbacks, [])

    def test_deleting_the_rate_marks_the_product_stale(self):
        with self.captureOnCommitCallbacks(execute=False):
            BaseRate.objects.get(client_type="cashout").delete()
        self.assertIsNone(self._cached(9711))

    def test_the_fha_rate_reaches_fha_overlaid_clients_at_any_level(self):
        FhaCalculation.objects.create(user_id=9712)
        rows = savings_refresh.rows_priced_by("fha")
        self.assertIn(9712, [uid for _, uid in rows])
        self.assertNotIn(9711, [uid for _, uid in rows])

    def test_only_the_latest_row_is_marked(self):
        older = FinancialStatus.objects.get(user_id=9711)
        _fs(9711, created_at=date(2026, 7, 1))
        older_value = older.cached_monthly_savings
        with self.captureOnCommitCallbacks(execute=False):
            _set_rate("cashout", "0.05000")
        older.refresh_from_db()
        self.assertEqual(older.cached_monthly_savings, older_value)
        self.assertIsNone(
            FinancialStatus.objects.filter(user_id=9711)
            .latest("created_at")
            .cached_monthly_savings
        )

    def test_precompute_only_null_finishes_what_the_web_process_did_not(self):
        with self.captureOnCommitCallbacks(execute=False):
            _set_rate("cashout", "0.05000")
        self.assertIsNone(self._cached(9711))

        call_command("precompute_savings", "--only-null", stdout=open("/dev/null", "w"))

        self.assertEqual(self._cached(9711), _cents(_fresh_savings(9711)))

    def test_a_marking_failure_does_not_block_the_rate_change(self):
        with patch(
            "sales_app.savings_refresh.base_rate_changed",
            side_effect=DatabaseError("boom"),
        ), self.assertLogs("sales_app.signals", level="ERROR"):
            _set_rate("cashout", "0.05000")
        self.assertEqual(
            BaseRate.objects.get(client_type="cashout").base_rate, Decimal("0.05")
        )


@override_settings(SAVINGS_REFRESH_IN_BACKGROUND=False)
class RefreshBatchTests(TestCase):
    def setUp(self):
        _user(9721)
        _fs(9721)
        FinancialStatus.objects.filter(user_id=9721).update(cached_monthly_savings=None)

    def test_a_batch_priced_across_a_rate_change_is_retried_not_written(self):
        with patch("sales_app.pricing_version.pricing_version", side_effect=["a", "b"]):
            retry = savings_refresh.refresh_users([9721])
        self.assertEqual(retry, [9721])
        self.assertIsNone(
            FinancialStatus.objects.get(user_id=9721).cached_monthly_savings
        )

    def test_a_steady_batch_is_written(self):
        self.assertEqual(savings_refresh.refresh_users([9721]), [])
        self.assertIsNotNone(
            FinancialStatus.objects.get(user_id=9721).cached_monthly_savings
        )


class BackgroundWorkerTests(TestCase):
    """The thread itself, with the pricing stubbed: a worker thread cannot see
    a TestCase's uncommitted rows."""

    @override_settings(SAVINGS_REFRESH_IN_BACKGROUND=True)
    def test_one_worker_drains_every_id_and_retries_a_discarded_batch(self):
        seen = []
        first_call = threading.Event()

        def fake_refresh(batch):
            seen.append(list(batch))
            if not first_call.is_set():
                first_call.set()
                return list(batch)  # discarded once: pricing moved mid-batch
            return []

        ids = list(range(1, savings_refresh.BATCH_SIZE + 6))
        with patch.object(savings_refresh, "refresh_users", side_effect=fake_refresh):
            savings_refresh.enqueue_recompute(ids)
            worker = savings_refresh._worker
            self.assertIsNotNone(worker)
            worker.join(timeout=10)

        self.assertFalse(worker.is_alive())
        self.assertIsNone(savings_refresh._worker)
        self.assertEqual(savings_refresh.pending_count(), 0)
        done = [uid for batch in seen[1:] for uid in batch]
        self.assertEqual(sorted(done), ids)
