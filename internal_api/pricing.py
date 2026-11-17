"""POST /internal/pricing/rate/: the engine's rate rule on the app's inputs.

The app prices the Loan Officer's own loan amount and LTV (the 1003's), not
only the file Django has stored, so it sends them and this applies Django's
rule to them. It adds no rule of its own:

- the base rate, in the engine's order (UserFinancialStatus): the client's own
  base rate (ClientBaseRateOverride) -> the FHA product's when the client has
  an fha_calculations row and is not a home-equity file -> the product's
  (get_base_rate(level)). With none of those the quote is unavailable, as on
  the client page (Salvador, 2026-10-19: no rate is invented), so ``rate`` is
  null and ``unavailableReason`` says why. The V3 ticket's 4th step,
  DEFAULT_BASE_RATE, no longer exists in the engine.
- ``rate`` is calculate_new_rate() on that base rate, called the way the
  engine (UserFinancialStatus) calls it: the average rate-sheet LLPA for VA
  paper (levels 1 and 2) and FHA paper (an fha_calculations row), with the
  client's state for the dated conforming limit; every other product quotes
  the base rate. Home-equity files (level 4) price flat at the base rate with
  no adjustments (Salvador, 2026-10-15).
- ``adjustments`` names the rate-sheet LLPA that rule added, for display;
  baseRate plus their sum equals rate.
- A quoted rate on file does not replace ``rate``; it comes back separately
  in ``quotedRate`` (a fraction), so the app can show both.
- Django has no discount-points rule, so ``discountPoints`` is null.
"""

from decimal import Decimal

from sales_app.client_types import (
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_VA_CASHOUT,
    is_home_equity_level,
)
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import FhaCalculation
from sales_app.rate_sheets import llpa as rate_sheet_llpa
from sales_app.services import (
    ASSUMED_FICO,
    LEVEL_MAPPING,
    base_rate_missing_reason,
    calculate_new_rate,
    get_base_rate,
    get_base_rate_override,
    is_known_positive,
)


class PricingInputError(ValueError):
    pass


def _number(body, key):
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PricingInputError(f"{key} must be a number.")
    return float(value)


def _fico(body):
    value = body.get("fico")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PricingInputError("fico must be a whole number or null.")
    return int(value)


def _rate_family(user, level):
    """("va" | "fha" | None, purpose), as UserFinancialStatus picks them."""
    if FhaCalculation.objects.filter(user_id=user.user_id).exists():
        family = "fha"
    elif level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL):
        family = "va"
    else:
        family = None
    return family, "irrrl" if level == LEVEL_IRRRL else "cash_out"


def _adjustments(family, purpose, ltv, loan_amount, fico, state):
    """The rate-sheet LLPA calculate_new_rate adds, named for display."""
    if family is None:
        return []
    adj = rate_sheet_llpa(
        family,
        ltv=ltv,
        loan_amount=loan_amount,
        fico=fico if is_known_positive(fico) else ASSUMED_FICO,
        state=state,
        purpose=purpose,
    )
    if adj is None or adj.adjustment == 0:
        return []
    reason = f"Average {family.upper()} rate-sheet LLPA (sheets of {adj.sheet_date})"
    return [{"reason": reason, "rate": adj.adjustment}]


def resolve_base_rate(user, level):
    """(base rate fraction or None, source or None), in the engine's order."""
    override = get_base_rate_override(user.user_id)
    if override is not None:
        return override, "client"
    if (
        not is_home_equity_level(level)
        and FhaCalculation.objects.filter(user_id=user.user_id).exists()
    ):
        return get_base_rate(LEVEL_FHA), "fha"
    rate = get_base_rate(level)
    return (rate, "product") if rate is not None else (None, None)


def _quoted_rate(financial_status):
    quoted = getattr(financial_status, "quoted_rate", None)
    if quoted is None:
        return None
    # Stored as a percent (7.3750), like mortgage_current_rate.
    return float(Decimal(quoted) / 100)


def price(user, body):
    """The response body for one request. Raises PricingInputError on bad input."""
    loan_amount = _number(body, "loanAmount")
    ltv = _number(body, "ltv")
    fico = _fico(body)
    if loan_amount < 0 or ltv < 0:
        raise PricingInputError("loanAmount and ltv must be zero or more.")

    financial_status = latest_financial_status(user)
    level = getattr(financial_status, "level", None)
    base_rate, source = resolve_base_rate(user, level)
    response = {
        "rate": None,
        "baseRate": base_rate,
        "baseRateSource": source,
        "product": LEVEL_MAPPING.get(level),
        "adjustments": [],
        "discountPoints": None,
        "quotedRate": _quoted_rate(financial_status),
        "ficoKnown": is_known_positive(fico),
        "unavailableReason": None,
    }
    if base_rate is None:
        response["unavailableReason"] = base_rate_missing_reason(level)
        return response
    if is_home_equity_level(level):
        response["rate"] = base_rate
        return response

    family, purpose = _rate_family(user, level)
    rate = calculate_new_rate(
        ltv=ltv,
        loan_amount=loan_amount,
        fico_score=fico if fico is not None else 0,
        today_base_rate=base_rate,
        state=user.state,
        family=family,
        purpose=purpose,
    )
    adjustments = _adjustments(family, purpose, ltv, loan_amount, fico, user.state)
    if abs(base_rate + sum(a["rate"] for a in adjustments) - rate) > 1e-9:
        # The named bands and calculate_new_rate disagree: the rule changed.
        # Serve the engine's rate and no breakdown rather than a wrong one.
        adjustments = None
    response["rate"] = round(rate, 10)
    response["adjustments"] = adjustments
    return response
