"""One token for "the global pricing inputs as they stand right now".

A client's figures depend on two kinds of input: the client's own rows
(financial_status, financial_metrics, a per-client base rate) and inputs every
client shares -- the product base rates, the conforming loan limit in force,
the LLPA and MIP tables, CPI. The engine's result cache (views.py,
get_user_financial_data_from_objects) was keyed on the first kind only, so a
product base-rate change kept serving the old figures for up to an hour while
a freshly computed book or PDF showed the new ones.

`pricing_version()` folds every shared input into one short hash, so a cache
keyed on it misses the moment any of them changes:

* base_rates -- every product's row, read from the database (at most every
  PRICING_VERSION_MAX_AGE_SECONDS per process), so a change from the Base
  Rates page, the admin, a migration or raw SQL all count, in every process
  (the cache backend is the database, shared by every gunicorn worker);
* cpi_data -- every row (the engine reports inflation figures off it);
* the conforming loan-limit row in force today (sales_app/loan_limits.py), so
  the October 1 switch and an edit on the Base Rates page both count;
* the engine's source code, the lenders' rate sheets (sales_app/rate_sheets,
  the LLPAs) and pricing switches in settings. The FHA MIP chart, UFMIP, VA
  funding fees and closing cost factors are module-level code in services.py,
  so they change only with a deploy -- and the cache table outlives a deploy.
  Hashing the source covers every one of them, including any table added
  later, without a list to keep in step.

The database part costs three tiny queries (a few dozen rows at most), paid
at most once per PRICING_VERSION_MAX_AGE_SECONDS per process.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Optional

from django.conf import settings
from django.db import DatabaseError, transaction

logger = logging.getLogger(__name__)

# Modules whose code prices a loan. Any edit to one is a pricing change.
PRICING_MODULES = (
    "sales_app.services",
    "sales_app.loan_limits",
    "sales_app.insurance_model",
    "sales_app.title_second_mortgage",
    "sales_app.client_types",
    "sales_app.rate_sheets",
    "sales_app.rate_sheets.pricer",
)

# Settings that switch engine behaviour (see settings.py for each).
PRICING_SETTINGS = (
    "FHA_DERIVE_LOAN_AMOUNT_USER_IDS",
    "HELOC_RECOVER_FROM_ALL_BALANCES",
    "HELOC_SPLIT_FROM_TITLE",
    "SECOND_MORTGAGE_FROM_TITLE",
    "INSURANCE_MODEL_ENABLED",
)


@lru_cache(maxsize=1)
def code_fingerprint() -> str:
    """A hash of the pricing modules' source. Fixed for the life of a process."""
    import importlib

    digest = hashlib.sha1()
    for name in PRICING_MODULES:
        digest.update(name.encode())
        try:
            module = importlib.import_module(name)
            digest.update(Path(module.__file__).read_bytes())
        except (ImportError, OSError, TypeError):
            # No source on disk: fall back to the module name alone. A deploy
            # still changes the token through the database inputs only.
            logger.warning("pricing_version: no source for %s", name)
    # The lenders' rate sheets are data files, refreshed by adding a newer one
    # with no code change (sales_app/rate_sheets), so hash them too.
    from .rate_sheets.pricer import SHEETS_DIR

    for path in sorted(Path(SHEETS_DIR).glob("*.json")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    for name in PRICING_SETTINGS:
        digest.update(f"{name}={getattr(settings, name, None)!r}".encode())
    return digest.hexdigest()[:12]


def loan_limit_in_force(as_of: Optional[date] = None) -> tuple:
    """The conforming_loan_limits row conforming_loan_limit() prices with."""
    from .loan_limits import limit_in_force

    return limit_in_force(as_of)


def _database_inputs() -> tuple:
    from .models import BaseRate, CPIData

    rates = sorted(
        (client_type, str(rate))
        for client_type, rate in BaseRate.objects.values_list(
            "client_type", "base_rate"
        )
    )
    cpi = sorted(
        CPIData.objects.values_list("year", "housing", "auto", "food", "energy")
    )
    return tuple(rates), tuple(cpi)


# The token is read once per client by the engine cache, so a list page, a
# bulk print or a mailer run would otherwise pay two queries per client. Each
# process reuses its last token for PRICING_VERSION_MAX_AGE_SECONDS (0 under
# tests). A BaseRate save or delete in this process clears it at once
# (signals.py); a change made by another worker, a migration or raw SQL shows
# up within that many seconds.
_memo_lock = threading.Lock()
_memo = {"value": None, "at": 0.0}


def forget_pricing_version() -> None:
    """Drop this process's memoized token and loan limits, so the next call re-reads."""
    from .loan_limits import forget_limits

    forget_limits()
    with _memo_lock:
        _memo["value"] = None


def pricing_version(fresh: bool = False) -> str:
    """A short hash that changes whenever any global pricing input changes.

    `fresh=True` skips the per-process memo (for code that must compare two
    readings, such as savings_refresh's mid-batch check).

    Fails open towards a cache miss: if the inputs cannot be read, the token
    is unique to this call, so nothing cached under it is ever served.
    """
    max_age = float(getattr(settings, "PRICING_VERSION_MAX_AGE_SECONDS", 0) or 0)
    if not fresh and max_age > 0:
        with _memo_lock:
            value, at = _memo["value"], _memo["at"]
        if value is not None and time.monotonic() - at < max_age:
            return value
    value = _read_pricing_version()
    if not value.startswith("unreadable-"):
        with _memo_lock:
            _memo["value"], _memo["at"] = value, time.monotonic()
    return value


def _read_pricing_version() -> str:
    try:
        # A savepoint, so a failed read does not poison a surrounding
        # transaction (ATOMIC_REQUESTS, a test case, a signal handler).
        with transaction.atomic():
            rates, cpi = _database_inputs()
    except DatabaseError:
        logger.exception("pricing_version: could not read the pricing tables")
        return "unreadable-" + uuid.uuid4().hex
    parts = (code_fingerprint(), loan_limit_in_force(), rates, cpi)
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]
