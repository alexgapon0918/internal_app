"""Loan-level price adjustments (LLPAs) for VA, FHA and DSCR paper, from lenders' rate sheets.

The new rate is the movable base rate (the base_rates table, edited by an admin) plus
the AVERAGE of the lenders' LLPAs for the loan; there are no hardcoded LLPAs.

How a sheet's LLPAs become a rate (pricer.py): the loan's ladder (30-year, high
balance, IRRRL, or a conditional ladder the sheet defines) and every adjustment whose
conditions it meets (FICO, loan amount, LTV, state, cash-out / IRRRL, high balance,
property, occupancy, note-rate hits) give the lowest rate at which the loan prices at
or above par on that sheet; minus the sheet's par rate for the standard 30-year product
is that lender's adjustment, in rate. Sheets that cannot reach par for this loan are
left out of the average unless none can. The average is rounded to the nearest 1/8 so
quotes stay on eighths whatever the base, and for VA it is capped at +1.00%.

The loan is priced as single-family, 1 unit, owner-occupied, 30-year fixed refinance:
VA cash-out at level 1, VA IRRRL at level 2, FHA cash-out. "High balance" means above the
one-unit conforming baseline in force on the pricing date (sales_app/loan_limits.py,
conforming_loan_limit(as_of, state); each year's limit switches on October 1). The sheets'
own high-balance ladder and adjusters are the ONLY high-balance pricing: there is no
separate high-balance add-on on top of them (SCHEMA.md).

Sheets: sheets/<lender>_<va|fha>_<YYYY-MM-DD>.json (format: SCHEMA.md), the newest per
lender. Today: HomeXpress, MLB, Newrez, PRMG (wholesale) and Rocket Mortgage
(correspondent), 10/14/2026, each transcribed and checked value by value against the
lender's PDF or workbook. Refresh by adding newer files; no code change.

DSCR (`dscr_llpa`, used by sales_app/dscr_pricing.py): sheets/<lender>_dscr_<date>.json,
HomeXpress InvestorX (10/13/2026) and LoanStream (09/28/2026). Same averaging and 1/8
rounding, no cap, no state and no conforming limit; each sheet's `fico_floor` and NA
cells decide eligibility (SCHEMA.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Optional, Tuple

from sales_app.loan_limits import conforming_loan_limit

from .pricer import Loan, load_sheets, rate_adjustment

VA, FHA, DSCR = "va", "fha", "dscr"
# Maximum LLPA for a VA loan, in rate: 1.00 percentage point above the base rate.
MAX_ADJUSTMENT_PCT = {VA: Decimal("1.000"), FHA: None, DSCR: None}
ADJUSTMENT_STEP_PCT = Decimal("0.125")


@dataclass(frozen=True)
class Llpa:
    family: str
    adjustment_pct: (
        Decimal  # added to the base rate, percentage points (after cap and rounding)
    )
    average_pct: Decimal  # the raw average of the lenders used
    capped: bool
    lenders: Tuple[
        Tuple[str, Decimal, bool], ...
    ]  # (lender, adjustment in rate, used in the average)
    sheet_date: str

    @property
    def adjustment(self) -> float:
        """As a decimal rate (0.00125 = 0.125%)."""
        return float(self.adjustment_pct / 100)


def _round_to_step(raw: Decimal, family: str) -> Tuple[Decimal, bool]:
    """The average LLPA, capped for VA and rounded to the nearest 1/8."""
    cap = MAX_ADJUSTMENT_PCT[family]
    capped = cap is not None and raw > cap
    stepped = (min(raw, cap) if capped else raw) / ADJUSTMENT_STEP_PCT
    rounded = stepped.quantize(Decimal(1), rounding=ROUND_HALF_UP) * ADJUSTMENT_STEP_PCT
    if cap is not None:
        rounded = min(rounded, cap)
    return rounded, capped


def _as_llpa(family: str, adj) -> "Llpa":
    raw = adj.adjustment
    rounded, capped = _round_to_step(raw, family)
    used = {id(p) for p in adj.used}
    return Llpa(
        family=family,
        adjustment_pct=rounded.quantize(Decimal("0.001")),
        average_pct=raw.quantize(Decimal("0.001")),
        capped=capped,
        lenders=tuple((p.lender, p.rate_adjustment, id(p) in used) for p in adj.all),
        sheet_date=max(p.effective for p in adj.all)[:10],
    )


def _dec(v) -> Optional[Decimal]:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).replace(",", "").replace("$", "").strip())
    except Exception:  # noqa: BLE001 - anything unparseable is "unknown"
        return None
    return None if d.is_nan() else d


def llpa(
    family: str,
    *,
    ltv,
    loan_amount,
    fico,
    state,
    purpose: str = "cash_out",
    as_of: Optional[date] = None,
    sheets=None,
) -> Optional[Llpa]:
    """The average rate-sheet LLPA for a VA or FHA loan, or None with no loan or no sheet.

    ``ltv`` is a ratio (0.85); ``purpose`` is "cash_out" or "irrrl" (VA only); ``as_of`` is
    the pricing date (default today), which picks the conforming limit for high balance.
    """
    amount = _dec(loan_amount)
    if family not in (VA, FHA) or amount is None or amount <= 0:
        return None
    ratio = _dec(ltv)
    st = str(state or "").strip().upper()
    loan = Loan(
        amount=amount,
        ltv=ratio * 100 if ratio is not None else None,
        fico=_dec(fico),
        state=st,
        purpose=purpose if family == VA else "cash_out",
        high_balance=amount > conforming_loan_limit(as_of=as_of, state=st),
    )
    adj = rate_adjustment(loan, family, "mean", sheets)
    if adj is None:
        return None
    return _as_llpa(family, adj)


def dscr_fico_floor(sheets=None) -> Optional[int]:
    """The lowest FICO any DSCR sheet prices (its ``fico_floor``), or None with no sheet."""
    floors = [
        s.get("fico_floor")
        for s in (sheets if sheets is not None else load_sheets(DSCR))
    ]
    floors = [f for f in floors if f is not None]
    return min(floors) if floors else None


def dscr_llpa(
    *,
    ltv,
    loan_amount,
    fico,
    dscr_ratio,
    units: int = 1,
    prepay_years: int = 3,
    purpose: str = "cash_out",
    sheets=None,
) -> Optional[Llpa]:
    """The average rate-sheet LLPA for a DSCR loan, or None when no DSCR sheet prices it.

    Unlike VA / FHA there is no state and no conforming limit: DSCR is priced without
    state adjustments and has no high-balance ladder (product rule, 2026-10-21). The loan
    is investment, 30-year fixed, fully amortising, escrowed, 30-day lock, U.S. borrower
    with a clean housing history; ``units`` and ``prepay_years`` select those rows.

    ``ltv`` is a ratio (0.75), rounded UP to 0.01% so a loan never falls between two of a
    sheet's LTV columns (50 / 50.01). ``dscr_ratio`` is rent over PITIA on the new loan,
    rounded DOWN to 0.01 for the same reason (1.249 is in the 1.00-1.24 tier). ``fico``
    must be known: a sheet whose ``fico_floor`` it is under does not price the loan, and
    a missing FICO is the caller's to assume (sales_app.dscr_pricing).

    None when no sheet prices the loan -- a FICO under every floor, or an NA cell (an
    LTV, loan size or ratio the sheet does not lend at) on every sheet.
    """
    amount = _dec(loan_amount)
    ratio = _dec(ltv)
    score = _dec(fico)
    if amount is None or amount <= 0 or ratio is None or score is None:
        return None
    coverage = _dec(dscr_ratio)
    loan = Loan(
        amount=amount.quantize(Decimal("0.01")),
        ltv=(ratio * 100).quantize(Decimal("0.01"), rounding=ROUND_UP),
        fico=score,
        state="",
        purpose=purpose,
        high_balance=False,
        occupancy="Investment",
        units=int(units or 1),
        dscr_ratio=(
            coverage.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if coverage is not None
            else None
        ),
        prepay_years=prepay_years,
    )
    adj = rate_adjustment(loan, DSCR, "mean", sheets)
    if adj is None:
        return None
    return _as_llpa(DSCR, adj)
