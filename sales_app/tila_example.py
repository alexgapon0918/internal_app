"""The TILA payment example on the book's legal page (EXSTNGIMPL-389).

The legal page in pdf_book.html and in the short book printed a hard-coded
example -- "$300,000 at 6.75% (7.02% APR) ... 360 monthly payments of
$1,946.49" -- in three sentences, twice over. The payment was wrong ($300,000
at 6.75% over 360 months is $1,945.79), and the rate never followed the base
rate the portal's "Update" button sets, so the example drifted from the rate
the rest of the book quotes.

Everything here is pure arithmetic so it can be pinned to the cent in tests.
``build_tila_example`` is the one source both books render from.

APR ASSUMPTION. The engine's own (services.UserFinancialStatus.calculate_apr):
the prepaid finance charge is APR_CLOSING_COST_RATE (4%) of the loan ($12,000
on $300,000), and the APR is services.annual_percentage_rate -- the rate at
which 360 payments of the monthly payment repay the amount financed, $300,000
- $12,000. For 6.75% that is 7.130%. It used 2 discount points (2%) before,
so the legal page quoted a different APR basis from every client's quote.

Rates print to 3 decimals and the payment in whole dollars (figures.py).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional, Union

from . import figures
from .services import (
    APR_CLOSING_COST_RATE,
    annual_percentage_rate,
    calculate_payment_without_escrow,
)

EXAMPLE_LOAN_AMOUNT = 300_000
EXAMPLE_TERM_MONTHS = 360
# Prepaid finance charges as a percent of the loan: the engine's APR basis.
EXAMPLE_FINANCE_CHARGE_PERCENT = int(APR_CLOSING_COST_RATE * 100)

# Used when no usable base rate reaches the book. Same value as
# services.DEFAULT_BASE_RATE, the rate the pricing falls back to.
FALLBACK_RATE = Decimal("0.0675")


def _to_rate(value: Union[None, float, int, str, Decimal]) -> Optional[Decimal]:
    """An annual rate as a fraction (0.0675), or None if it is not usable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = Decimal(str(value))
    except Exception:
        return None
    if not rate.is_finite() or rate <= 0 or rate >= 1:
        # base_rates stores a fraction. A percent (6.75) or a zero would print a
        # nonsense example, so it takes the static one instead.
        return None
    return rate


def build_tila_example(
    base_rate: Union[None, float, int, str, Decimal],
) -> dict[str, Any]:
    """Figures for the legal page's TILA example.

    ``base_rate`` is the product's base rate as a fraction (calculatedData's
    ``baseGoodloanRate``). Anything unusable -- None, zero, a percent -- gives
    the static example at 6.75%, still with a correctly computed payment/APR.
    """
    rate = _to_rate(base_rate)
    from_base_rate = rate is not None
    if rate is None:
        rate = FALLBACK_RATE

    payment = calculate_payment_without_escrow(
        float(rate), EXAMPLE_LOAN_AMOUNT, EXAMPLE_TERM_MONTHS
    )
    finance_charge = Decimal(EXAMPLE_LOAN_AMOUNT) * EXAMPLE_FINANCE_CHARGE_PERCENT / 100
    apr = annual_percentage_rate(
        float(Decimal(EXAMPLE_LOAN_AMOUNT) - finance_charge),
        payment,
        EXAMPLE_TERM_MONTHS,
    )
    payment_whole = figures.money(payment)

    return {
        "from_base_rate": from_base_rate,
        "rate": rate,
        "payment": payment_whole,
        "apr": apr,
        "apr_percent": figures.rate(apr),
        "finance_charge": finance_charge,
        "rate_display": f"{figures.rate(rate)}%",
        "apr_display": f"{figures.rate(apr)}%",
        "payment_display": f"${payment_whole:,}",
        "loan_amount_display": f"${EXAMPLE_LOAN_AMOUNT:,}",
        "term_months": EXAMPLE_TERM_MONTHS,
        "term_years": EXAMPLE_TERM_MONTHS // 12,
        "finance_charge_percent": EXAMPLE_FINANCE_CHARGE_PERCENT,
    }
