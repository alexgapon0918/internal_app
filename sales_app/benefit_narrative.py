"""Collateral benefit narrative: which story (effective rate vs cash) matches the numbers."""

import math


def _safe_total_component(value):
    """Return a finite float, or None if missing/invalid."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def show_effective_rate_benefit_from_totals(calculated, rate_diff_book):
    """
    Whether PDF collateral should emphasize the effective-rate story vs cash-available.

    Prefers lifetime total dollars paid (principal + interest) for current path vs
    GoodLoan structure. Falls back to blended-vs-effective rate (rate_diff_book =
    blended_pct - effective_pct) when totals are unavailable.

    Args:
        calculated: calculatedData dict from financial context.
        rate_diff_book: currentBlendedRate as percent minus effective rate percent.

    Returns:
        bool: True = show effective-rate benefit; False = emphasize cash available.
    """
    tb = _safe_total_component(calculated.get("totalCurrentBalance"))
    ti = _safe_total_component(calculated.get("totalInterestToBePaid"))
    nb = _safe_total_component(calculated.get("newLoanAmountGoodLoan"))
    gi = _safe_total_component(calculated.get("interestWithGoodLoanSavingsApplied"))
    if tb is None or ti is None or nb is None or gi is None:
        return rate_diff_book >= 0
    total_current = tb + ti
    total_goodloan = nb + gi
    if not math.isfinite(total_current) or not math.isfinite(total_goodloan):
        return rate_diff_book >= 0
    return total_goodloan <= total_current
