"""Loan-level price adjustments from lender rate sheets (format: SCHEMA.md), as a rate.

GoodLoan sets its own base rate; the sheets supply only the loan-level price
adjustments (LLPAs). An LLPA is quoted in price points, so each sheet's own ladder
converts it into a rate: on that sheet, the loan's rate is the lowest rung whose
adjusted price is at or above par (100.000, no points), and its rate adjustment is
that rate minus the sheet's par rate for the standard product (e.g. VA 30-year
cash-out) with no adjustments. High balance, IRRRL / streamline and conditional
ladders therefore count as adjustments too. A sheet where no rung reaches par quotes
its best-priced rung and is left out of the combination unless no sheet reaches par.

The adjustments of the sheets are combined (the sales app uses the average) and added to the base.

"Lowest rate at or above par", not "nearest par": printed ladders are not always
monotonic (Newrez 10/14 prices 7.750% below 7.625%), and nearest-par would then
pick a high rate at a small discount over a lower rate with a credit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from statistics import mean, median
from typing import Dict, Iterable, List, Optional, Tuple

SHEETS_DIR = Path(__file__).resolve().parent / "sheets"
PAR = Decimal("100")


@dataclass(frozen=True)
class Loan:
    amount: Decimal
    ltv: Optional[Decimal]  # percent
    fico: Optional[
        Decimal
    ]  # None or below the sheet's tiers: priced at its lowest tier
    state: str
    purpose: str  # "cash_out" | "irrrl"
    high_balance: bool
    occupancy: str = "Owner-occupied"
    units: int = 1
    property_type: str = "SFR"
    dscr_ratio: Optional[Decimal] = None  # DSCR sheets: rent / PITIA on the new loan
    prepay_years: Optional[int] = None  # DSCR sheets: prepayment-penalty term, 0 = none


@dataclass(frozen=True)
class SheetPrice:
    lender: str
    channel: str
    effective: str
    product: str
    rate: Decimal  # the loan's rate on this sheet
    par_rate: Decimal  # the standard product's par rate, no adjustments
    adjustment: Decimal  # LLPAs applied, price points
    price: Decimal
    applied: Tuple[str, ...]

    @property
    def rate_adjustment(self) -> Decimal:
        """This sheet's LLPAs as a rate: the loan's rate minus the standard product's par rate."""
        return self.rate - self.par_rate

    @property
    def at_par(self) -> bool:
        return self.price >= PAR


@lru_cache(maxsize=None)
def load_sheets(family: str) -> Tuple[dict, ...]:
    """The newest sheet per lender for a product family (files sheets/<lender>_<family>_<date>.json)."""
    newest: Dict[str, dict] = {}
    for path in sorted(SHEETS_DIR.glob(f"*_{family}_*.json")):
        with path.open(encoding="utf-8") as fh:
            sheet = json.load(fh)
        sheet["_file"] = path.name
        cur = newest.get(sheet["lender"])
        if cur is None or sheet["effective"] > cur["effective"]:
            newest[sheet["lender"]] = sheet
    return tuple(newest[k] for k in sorted(newest))


def _in(value, bounds) -> bool:
    if value is None:
        return False
    lo, hi = bounds
    return (lo is None or value >= Decimal(str(lo))) and (
        hi is None or value <= Decimal(str(hi))
    )


def applies(
    when: dict, loan: Loan, product: str, rate: Optional[Decimal] = None
) -> bool:
    """Whether the loan meets every condition. ``note_rate`` conditions need the rung's rate."""
    fico = (
        loan.fico if loan.fico is not None else Decimal(0)
    )  # price_on_sheet fills a missing FICO first
    checks = {
        "note_rate": lambda v: _in(rate, v),
        "products": lambda v: product in v,
        "fico": lambda v: _in(fico, v),
        "ltv": lambda v: _in(loan.ltv, v),
        "loan_amount": lambda v: _in(loan.amount, v),
        "states": lambda v: loan.state in v,
        "purpose": lambda v: loan.purpose in v,
        "high_balance": lambda v: loan.high_balance is bool(v),
        "occupancy": lambda v: loan.occupancy in v,
        "units": lambda v: _in(Decimal(loan.units), v),
        "property_type": lambda v: loan.property_type in v,
        "dscr_ratio": lambda v: _in(loan.dscr_ratio, v),
        "prepay_years": lambda v: loan.prepay_years is not None
        and _in(Decimal(loan.prepay_years), v),
    }
    for key, val in when.items():
        if key not in checks:
            return (
                False  # a condition this pricer doesn't know: never apply it silently
            )
        if not checks[key](val):
            return False
    return True


def _lowest_fico_tier(sheet: dict) -> Decimal:
    """The bottom of the sheet's lowest FICO tier. A missing FICO, or one below every tier the sheet
    prices (many stop at 580), prices at that tier rather than getting no FICO hit at all.
    """
    lows = [
        a["when"]["fico"][0]
        for a in sheet["adjustments"]
        if "fico" in a.get("when", {})
    ]
    if not lows or any(lo is None for lo in lows):
        return Decimal(0)
    return Decimal(str(min(lows)))


def choose_product(sheet: dict, loan: Loan, family: str) -> Optional[str]:
    """A conditional ladder whose conditions the loan meets wins (product_conditions in SCHEMA.md);
    otherwise IRRRL before refinance, high balance before standard."""
    products = sheet["products"]
    for product, when in sheet.get("product_conditions", {}).items():
        if products.get(product) and applies(when, loan, product):
            return product
    base = f"{family}_30"
    order = []
    if loan.purpose in ("irrrl", "streamline"):  # VA IRRRL / FHA streamline ladders
        if loan.high_balance:
            order.append(f"{family}_{loan.purpose}_30_high_balance")
        order.append(f"{family}_{loan.purpose}_30")
    if loan.high_balance:
        order.append(f"{base}_high_balance")
    order.append(base)
    return next((p for p in order if products.get(p)), None)


def _par_rung(ladder: List[List[str]], adjust) -> Tuple[Decimal, Decimal]:
    """The lowest rate whose adjusted price is at or above par; when none is, the best-priced
    rung (fewest points; ties: lower rate). ``adjust(rate)`` is the total adjustment at that rung.
    """
    rungs = [(Decimal(r), Decimal(p) + adjust(Decimal(r))) for r, p in ladder]
    at_par = [x for x in rungs if x[1] >= PAR]
    if at_par:
        return min(at_par, key=lambda x: x[0])
    return max(rungs, key=lambda x: (x[1], -x[0]))


def price_on_sheet(sheet: dict, loan: Loan, family: str) -> Optional[SheetPrice]:
    """The loan's rate on this sheet and its rate adjustment over the sheet's standard par rate.

    None when the sheet cannot price the loan: no ladder for it, a FICO below the sheet's
    ``fico_floor`` (DSCR sheets; VA / FHA sheets have none and price a low or missing FICO
    at their lowest tier), or an adjustment the loan meets whose value is null -- an NA
    cell, i.e. not eligible on this sheet (SCHEMA.md).
    """
    product = choose_product(sheet, loan, family)
    base_product = f"{family}_30"
    if product is None or not sheet["products"].get(base_product):
        return None
    floor = sheet.get("fico_floor")
    if floor is not None and (loan.fico is None or loan.fico < Decimal(str(floor))):
        return None
    ladder = sheet["products"][product]
    lowest = _lowest_fico_tier(sheet)
    if loan.fico is None or loan.fico < lowest:
        loan = replace(loan, fico=lowest)
    fixed, by_rate = [], []
    for a in sheet["adjustments"]:
        when = a.get("when", {})
        if "note_rate" in when:
            if applies(
                {k: v for k, v in when.items() if k != "note_rate"}, loan, product
            ):
                by_rate.append(a)
        elif applies(when, loan, product):
            if a["value"] is None:
                return None
            fixed.append(a)
    base = sum((Decimal(a["value"]) for a in fixed), Decimal(0))

    def at(rate: Decimal):
        return [a for a in by_rate if _in(rate, a["when"]["note_rate"])]

    def adjust(rate: Decimal) -> Decimal:
        return base + sum((Decimal(a["value"]) for a in at(rate)), Decimal(0))

    par_rate, _ = _par_rung(sheet["products"][base_product], lambda r: Decimal(0))
    rate, price = _par_rung(ladder, adjust)
    return SheetPrice(
        lender=sheet["lender"],
        channel=sheet.get("channel", ""),
        effective=sheet["effective"],
        product=product,
        rate=rate,
        par_rate=par_rate,
        adjustment=adjust(rate),
        price=price,
        applied=tuple(a["name"] for a in fixed + at(rate)),
    )


COMBINE = {
    "median": lambda xs: median(xs),
    "mean": lambda xs: mean(xs),
    "best": lambda xs: min(xs),
}


@dataclass(frozen=True)
class RateAdjustment:
    adjustment: Decimal  # combined rate adjustment, percentage points
    method: str
    used: Tuple[SheetPrice, ...]  # sheets combined
    all: Tuple[SheetPrice, ...]


def rate_adjustment(
    loan: Loan,
    family: str,
    method: str = "mean",
    sheets: Optional[Iterable[dict]] = None,
) -> Optional[RateAdjustment]:
    prices = [
        p
        for s in (sheets if sheets is not None else load_sheets(family))
        if (p := price_on_sheet(s, loan, family)) is not None
    ]
    if not prices:
        return None
    used = [p for p in prices if p.at_par] or prices
    adj = Decimal(str(COMBINE[method]([p.rate_adjustment for p in used])))
    return RateAdjustment(
        adjustment=adj, method=method, used=tuple(used), all=tuple(prices)
    )
