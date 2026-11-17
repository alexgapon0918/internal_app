"""National conforming loan limits, by the date each one takes effect (audit D11).

The rate engine adds a high-balance adjustment above the one-unit conforming
baseline. That baseline was hardcoded at $806,500 -- the 2025 figure -- so all
of 2026 priced loans between $806,500 and $832,750 as high balance.

Salvador, 2026-10-19: the new limit takes effect on OCTOBER 1 of the year
before it applies to (FHFA's own effective date is January 1). Add FHFA's row
on the Base Rates page when it is published, dated October 1; pricing switches
with no other change (the rows live in the conforming_loan_limits table since
2026-10-23). FHFA usually publishes in late November, so between October 1 and
the day the row is added the table is behind: the newest row is still used and
a warning is logged, once per process, so the gap is visible.

Loans above the baseline but under a high-cost county's limit are still
conforming ("high balance"), and investors price them with a high-balance
adjustment, so the national baseline -- not the county limit -- is the line
the adjustment turns on. The county limits HUD publishes live in
sales_app/utils/hud_fha_limits.py and drive the portal badges.

The same baseline splits the FHA annual MIP tables (HUD Mortgagee Letter
2023-05: the base-loan threshold is "the national conforming loan limit"), so
services.fha_mip_loan_threshold reads it here too. One row a year moves both.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import nullcontext
from datetime import date
from typing import Optional

from django.conf import settings
from django.db import DatabaseError, connection, transaction

logger = logging.getLogger(__name__)

# (effective date, one-unit baseline, one-unit baseline in AK, HI, GU and VI).
# Source: FHFA conforming loan limit announcements. Effective October 1 of the
# year before the limit's year (Salvador's rule). The table was seeded with
# these (migration 0069); they price only while it cannot be read -- before its
# SQL is applied in production, or in a test with no database.
CONFORMING_LOAN_LIMITS = (
    (date(2024, 10, 1), 806_500, 1_209_750),  # 2025 limits
    (date(2025, 10, 1), 832_750, 1_249_125),  # 2026 limits
)

_warned_stale = set()

# Statutory high-cost baseline areas: their baseline is 150% of the national one.
HIGH_BASELINE_STATES = frozenset({"AK", "HI", "GU", "VI"})

# Every priced loan reads the limit, so each process reuses its last read for
# PRICING_VERSION_MAX_AGE_SECONDS, as pricing_version() does with base rates.
_memo_lock = threading.Lock()
_memo = {"rows": None, "at": 0.0}


def forget_limits() -> None:
    """Drop this process's memoized rows, so the next call re-reads the table."""
    with _memo_lock:
        _memo["rows"] = None


def limit_rows() -> tuple:
    """Every (effective, baseline, high_baseline) row in the table."""
    max_age = float(getattr(settings, "PRICING_VERSION_MAX_AGE_SECONDS", 0) or 0)
    with _memo_lock:
        rows, at = _memo["rows"], _memo["at"]
    if rows is not None and time.monotonic() - at < max_age:
        return rows
    from .models import ConformingLoanLimit

    # A savepoint inside a transaction, so a failed read does not poison it.
    # Only there: a SimpleTestCase's forbidden query raised while entering
    # atomic() would leave the worker's connection stuck in the block.
    guard = transaction.atomic() if connection.in_atomic_block else nullcontext()
    try:
        with guard:
            rows = tuple(
                ConformingLoanLimit.objects.values_list(
                    "effective", "baseline", "high_baseline"
                )
            )
    except DatabaseError:
        logger.warning("conforming_loan_limits unreadable; using the built-in rows")
        rows = ()
    except AssertionError:
        # Django's DatabaseOperationForbidden: a SimpleTestCase pricing a loan.
        rows = ()
    rows = rows or CONFORMING_LOAN_LIMITS
    with _memo_lock:
        _memo["rows"], _memo["at"] = rows, time.monotonic()
    return rows


def limit_in_force(as_of: Optional[date] = None) -> tuple:
    """The row in force on ``as_of`` (default today); the oldest before any."""
    as_of = as_of or date.today()
    rows = limit_rows()
    in_force = [row for row in rows if row[0] <= as_of] or [min(rows)]
    return max(in_force, key=lambda row: row[0])


def missing_row(as_of: Optional[date] = None) -> Optional[date]:
    """The October 1 whose row is missing on ``as_of``, or None if up to date."""
    as_of = as_of or date.today()
    effective = limit_in_force(as_of)[0]
    next_switch = effective.replace(year=effective.year + 1)
    return next_switch if as_of >= next_switch else None


def conforming_loan_limit(
    as_of: Optional[date] = None, state: Optional[str] = None
) -> int:
    """The one-unit conforming baseline in force on ``as_of`` (default today)."""
    as_of = as_of or date.today()
    _effective, baseline, high_baseline = limit_in_force(as_of)
    missing = missing_row(as_of)
    if missing and missing not in _warned_stale:
        _warned_stale.add(missing)
        logger.warning(
            "Conforming loan limit table has no row effective %s; add FHFA's %s "
            "limits on the Base Rates page",
            missing.isoformat(),
            missing.year + 1,
        )
    if (state or "").strip().upper() in HIGH_BASELINE_STATES:
        return high_baseline
    return baseline
