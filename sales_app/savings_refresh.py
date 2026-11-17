"""Keep financial_status.cached_monthly_savings current when a product base
rate changes.

The client list's Saving column (and its sort) reads cached_monthly_savings.
signals.py rewrites it whenever the client's own financial_status row is
saved, but nothing rewrote it when a product's base rate moved -- the column
kept the old figure until someone ran `precompute_savings` by hand, while the
client page and the book priced at the new rate.

What happens now when a BaseRate row is saved or deleted (signals.py):

1. In the same transaction as the rate change, every client whose figures
   read that product's rate has cached_monthly_savings set to NULL on their
   latest financial_status row -- one UPDATE, no engine runs, so the save is
   not held up. NULL is the "stale" mark: the list shows a NULL row by
   computing it live for the page on screen (views._ensure_page_sort_annotated),
   so the column never shows the old figure, and `precompute_savings
   --only-null` picks up anything left over.
2. After commit, those clients go to a background thread in the web process
   that recomputes them in batches of BATCH_SIZE, the same way
   `precompute_savings` does. There is no task queue in this app; the bulk
   PDF jobs use the same thread pattern.

If that thread dies before it finishes (a deploy, a worker recycle), the rows
it had not reached stay NULL. Finish them with:

    ALLOW_PROD=1 python manage.py precompute_savings --only-null

(see docs/runbooks/prod-management-commands.md). A rate written with raw SQL
or a data migration fires no signal: run `precompute_savings` in full after
one. The engine's result cache needs neither -- it is keyed on
pricing_version(), which reads the table itself.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Iterable, List, Tuple

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F, OuterRef, Q, Subquery

logger = logging.getLogger(__name__)

# Clients recomputed per batch by the background thread (~330 ms each).
BATCH_SIZE = 200
# Rows per UPDATE when marking stale, to keep each IN list bounded.
STALE_UPDATE_CHUNK = 1000


# ---------------------------------------------------------------- which rows


def levels_priced_by(client_type: str) -> List[int]:
    """The client levels whose product is `client_type` (services.LEVEL_MAPPING)."""
    from .services import LEVEL_MAPPING

    return [level for level, name in LEVEL_MAPPING.items() if name == client_type]


def _latest_rows():
    """Each client's latest financial_status row -- the one the list shows.

    Same ordering as views._sort_cached_savings_subquery and precompute_savings.
    """
    from .models import FinancialStatus

    latest = Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("user_id"))
        .order_by("-created_at", "financial_status_id")
        .values("financial_status_id")[:1]
    )
    return FinancialStatus.objects.annotate(_latest_id=latest).filter(
        financial_status_id=F("_latest_id")
    )


def _override_user_ids() -> set:
    """Clients with their own base rate: a product rate change cannot move them.

    Fails open (no exclusions) like services.get_base_rate_override, which
    ships before its table may exist.
    """
    from .models import ClientBaseRateOverride

    try:
        with transaction.atomic():
            return set(ClientBaseRateOverride.objects.values_list("user_id", flat=True))
    except DatabaseError:
        logger.warning("savings_refresh: could not read base-rate overrides")
        return set()


def rows_priced_by(client_type: str) -> List[Tuple[int, int]]:
    """(financial_status_id, user_id) of every latest row priced off this rate.

    A slight over-count, never an under-count: clients at the product's level,
    plus -- for "fha" -- every client with an fha_calculations row, since the
    FHA overlay prices them at the FHA rate whatever their level
    (services.UserFinancialStatus). A level-N client who is FHA-overlaid is
    still included for product N; recomputing them is merely redundant.
    Clients with their own base rate are left out.
    """
    from .models import FhaCalculation

    match = Q(level__in=levels_priced_by(client_type))
    if client_type == "fha":
        match |= Q(user_id__in=FhaCalculation.objects.values("user_id"))
    overrides = _override_user_ids()
    return [
        (pk, user_id)
        for pk, user_id in _latest_rows()
        .filter(match)
        .values_list("financial_status_id", "user_id")
        if user_id not in overrides
    ]


# ------------------------------------------------------------- mark + enqueue


def mark_stale(financial_status_ids: Iterable[int]) -> int:
    """NULL cached_monthly_savings on these rows. QuerySet.update: no signals."""
    from .models import FinancialStatus

    ids = list(financial_status_ids)
    count = 0
    for start in range(0, len(ids), STALE_UPDATE_CHUNK):
        count += FinancialStatus.objects.filter(
            financial_status_id__in=ids[start : start + STALE_UPDATE_CHUNK]
        ).update(cached_monthly_savings=None)
    return count


def base_rate_changed(client_type: str) -> int:
    """A product's base rate was saved or deleted: mark and schedule its clients.

    Call inside the transaction that changed the rate. Returns the number of
    rows marked stale.
    """
    rows = rows_priced_by(client_type)
    marked = mark_stale(pk for pk, _ in rows)
    user_ids = [user_id for _, user_id in rows]
    logger.info(
        "Base rate for %s changed: %s client(s) marked for a savings recompute",
        client_type,
        marked,
    )
    if user_ids:
        transaction.on_commit(lambda: enqueue_recompute(user_ids))
    return marked


# -------------------------------------------------------------- recompute


def compute_latest_savings(user_ids, use_cache=False):
    """Recompute cached_monthly_savings for each user's latest row, unsaved.

    Returns (rows, errors, skipped_no_fs): `rows` are FinancialStatus objects
    with cached_monthly_savings set, ready for bulk_update; `errors` is a list
    of (user_id, message). Shared by precompute_savings and the background
    refresh so both price exactly the same way.
    """
    from .models import FinancialMetrics, FinancialStatus, Users
    from .views import compute_cached_monthly_savings_decimal

    user_ids = list(user_ids)
    # prefetch_related is required, not an optimization: the calculation
    # engine reads its input by position and Django's prefetch cache occupies
    # one of those slots. Without it every financial field is read shifted by
    # one. See _user_positional_data in views.py.
    users = {
        user.user_id: user
        for user in Users.objects.filter(user_id__in=user_ids).prefetch_related(
            "financialstatus_set"
        )
    }
    latest = {}
    for fs in FinancialStatus.objects.filter(user_id__in=user_ids).order_by(
        "user_id", "-created_at", "financial_status_id"
    ):
        latest.setdefault(fs.user_id, fs)
    metrics = {}
    for row in FinancialMetrics.objects.filter(user_id__in=user_ids).order_by(
        "user_id", "metrics_id"
    ):
        metrics.setdefault(row.user_id, []).append(row)

    rows, errors, skipped_no_fs = [], [], 0
    started = time.time()
    for idx, user_id in enumerate(user_ids, 1):
        if idx % 100 == 0:
            elapsed = time.time() - started
            rate = idx / elapsed if elapsed > 0 else 0
            eta = (len(user_ids) - idx) / rate if rate > 0 else 0
            logger.info(
                "  Progress: %s/%s in batch, ~%ss remaining in batch",
                idx,
                len(user_ids),
                int(eta),
            )
        user = users.get(user_id)
        if user is None:
            continue
        fs = latest.get(user_id)
        if fs is None:
            skipped_no_fs += 1
            continue
        try:
            fs.cached_monthly_savings = compute_cached_monthly_savings_decimal(
                user=user,
                financial_status=fs,
                financial_metrics_dict=metrics,
                use_cache=use_cache,
            )
        except Exception as exc:
            logger.warning("User %s: %s", user_id, str(exc)[:100])
            errors.append((user_id, str(exc)))
            fs.cached_monthly_savings = None
        rows.append(fs)
    return rows, errors, skipped_no_fs


def refresh_users(user_ids) -> list:
    """Recompute and store these users' cached savings. Returns ids to retry.

    If the pricing inputs change while the batch is being priced, the batch is
    discarded and handed back: writing it would store figures priced at a
    rate that is no longer current, over the NULL the newer change wrote.
    """
    from .models import FinancialStatus
    from .pricing_version import pricing_version

    version = pricing_version(fresh=True)
    rows, errors, _ = compute_latest_savings(user_ids)
    if pricing_version(fresh=True) != version:
        logger.info(
            "savings_refresh: pricing changed mid-batch; retrying %s client(s)",
            len(user_ids),
        )
        return list(user_ids)
    if rows:
        FinancialStatus.objects.bulk_update(
            rows, ["cached_monthly_savings"], batch_size=500
        )
    if errors:
        logger.warning(
            "savings_refresh: %s of %s client(s) could not be priced",
            len(errors),
            len(user_ids),
        )
    return []


# One worker thread per process drains a shared set of pending user ids, so
# two rate changes in a row do not start two threads pricing the same clients.
_lock = threading.Lock()
_pending: set = set()
_worker = None


def enqueue_recompute(user_ids) -> None:
    """Recompute these users' cached savings, in the background by default.

    settings.SAVINGS_REFRESH_IN_BACKGROUND = False runs it inline instead
    (the test suite, where a thread cannot see the test's transaction).
    """
    global _worker
    user_ids = list(user_ids)
    if not user_ids:
        return
    if not getattr(settings, "SAVINGS_REFRESH_IN_BACKGROUND", True):
        for start in range(0, len(user_ids), BATCH_SIZE):
            refresh_users(user_ids[start : start + BATCH_SIZE])
        return
    with _lock:
        _pending.update(user_ids)
        if _worker is None:
            _worker = threading.Thread(
                target=_drain, name="savings-refresh", daemon=True
            )
            _worker.start()


def _next_batch() -> list:
    global _worker
    with _lock:
        batch = sorted(_pending)[:BATCH_SIZE]
        _pending.difference_update(batch)
        if not batch:
            _worker = None
        return batch


def _drain() -> None:
    global _worker
    done = 0
    try:
        while True:
            batch = _next_batch()
            if not batch:
                logger.info("savings_refresh: done, %s client(s) recomputed", done)
                return
            try:
                retry = refresh_users(batch)
            except Exception:
                logger.exception("savings_refresh: batch failed; left NULL")
                retry = []
            done += len(batch) - len(retry)
            if retry:
                with _lock:
                    _pending.update(retry)
    except BaseException:
        logger.exception("savings_refresh: worker stopped")
    finally:
        with _lock:
            if _worker is threading.current_thread():
                _worker = None
        connection.close()


def pending_count() -> int:
    with _lock:
        return len(_pending)
