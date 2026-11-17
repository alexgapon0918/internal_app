"""The 15-year option: the same new loan, priced by the engine over 180 months.

Every GoodLoan offer today is a 30-year loan (new_term_with_goodloan is 360 on
every financial_status row). Reps asked to show a client the same loan as a
15-year, side by side, on the client page.

ONE ENGINE
----------
This module does no loan arithmetic of its own. Both columns are read from
the canonical engine (services.UserFinancialStatus): the offer column from the
page's own run, the 15-year column from a second run of the same engine on
the same file with the term set to 180 months and the rate set to the offer's
rate plus FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT (views.fifteen_year_engine_data
does the run). So the 15-year figures follow every rule the 30-year quote
follows:

* P&I is services.calculate_payment_without_escrow on the engine's loan,
  rate and term -- the VA funding fee and FHA upfront premium stay financed in
  the loan exactly as the 30-year quote finances them.
* FHA monthly MIP is the engine's: fha_annual_mip_rate picks HUD's table for
  terms of 15 years or less (0.15% / 0.40% / 0.65%) from the 180-month term,
  and fha_monthly_mip prices it.
* APR is the engine's estimatedAPR (UserFinancialStatus.calculate_apr): 4%
  closing costs on the base loan, VA funding fee waived, FHA upfront MIP a
  prepaid finance charge, monthly MIP in the payment stream for its HUD
  duration.
* The monthly total is the engine's newTotalPaymentGoodLoan: P&I + MIP +
  escrow + the payment on any debt the loan leaves unpaid, as the 30-year
  side shows it.

Only the schedule-shaped figures the engine does not report -- total
interest, the balance at each year end, the payoff month -- are derived here,
from the engine's P&I by exact amortization (services.projected_loan_balance
for balances). Nothing is rounded before display.

WHAT IS A DECISION, NOT A FACT
------------------------------
* The 15-year rate. No rate data in this app carries 15-year pricing: base
  rates are one figure per product, and calculate_new_rate adds only the 30-year
  rate sheets' LLPAs, none of them for term. So the 15-year rate is the
  offer's rate plus FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT (-0.50 percentage
  points; settings: SCENARIO_15YR_RATE_ADJUSTMENT_PCT). It is a product
  assumption for Salvador to confirm or replace, not market data.
* The debt-to-income limit, DEFAULT_DTI_LIMIT_PCT (50%). Above it is flagged;
  exactly at it is not.
* Home value is held flat. Equity here is home value minus the new loan's
  balance; no appreciation is assumed, because nothing on file supports a
  figure.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
    localcontext,
)
from typing import Optional

from sales_app.services import (
    calculate_payment_without_escrow,
    projected_loan_balance,
)

MONTHS_IN_YEAR = 12

FIFTEEN_YEAR_MONTHS = 180
THIRTY_YEAR_MONTHS = 360

# Percentage points added to the offer's rate to price the 15-year. Negative
# is cheaper. A product assumption until 15-year pricing exists (settings:
# SCENARIO_15YR_RATE_ADJUSTMENT_PCT).
FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT = Decimal("-0.50")

# Debt-to-income, in percent, above which the 15-year payment is flagged
# (settings: SCENARIO_15YR_DTI_LIMIT_PCT).
DEFAULT_DTI_LIMIT_PCT = Decimal("50")

NO_INCOME_MESSAGE = "Can't check affordability: no income on file"
NO_OFFER_MESSAGE = "No offer on file yet, so there's no 15-year option to compare."
NOT_PRICED_MESSAGE = "The 15-year option couldn't be calculated for this client."


# ----------------------------------------------------------------- helpers


def to_decimal(value) -> Optional[Decimal]:
    """A Decimal, or None for anything that is not a finite number.

    Floats go through str() so 0.0675 stays 0.0675 rather than becoming its
    binary expansion. str() of a float round-trips, so nothing is rounded.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value).strip())
        except (InvalidOperation, ValueError, TypeError):
            return None
    if not result.is_finite():
        return None
    return result


def add_months(start: date, months: int) -> date:
    """The first of the month `months` after `start`'s month."""
    index = start.year * 12 + (start.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def _num(mapping, key) -> Optional[Decimal]:
    return to_decimal((mapping or {}).get(key))


# ------------------------------------------------------------------- rate


def fifteen_year_rate(
    offer_rate, adjustment_pct=FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT
) -> Decimal:
    """The 15-year rate as a fraction: the offer's rate plus `adjustment_pct`
    percentage points, floored at zero."""
    rate = to_decimal(offer_rate)
    adjustment = to_decimal(adjustment_pct) or Decimal("0")
    if rate is None:
        raise ValueError("offer_rate must be a number")
    return max(rate + adjustment / 100, Decimal("0"))


def fifteen_year_quoted_rate_pct(
    offer_rate, adjustment_pct=FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT
) -> float:
    """The 15-year rate as the engine's quoted_rate input: a PERCENT
    (6.75 = 6.75%), the convention of financial_status.quoted_rate."""
    return float(fifteen_year_rate(offer_rate, adjustment_pct) * 100)


# ---------------------------------------------------------- affordability


@dataclass
class Affordability:
    # "ok", "over_limit" or "unknown".
    state: str
    message: str
    limit_pct: Decimal
    dti_offer_pct: Optional[Decimal] = None
    dti_15_pct: Optional[Decimal] = None

    @property
    def flagged(self) -> bool:
        return self.state == "over_limit"

    @property
    def unknown(self) -> bool:
        return self.state == "unknown"


def _pct_text(value: Decimal) -> str:
    """53.2 -> "53.2%", 50 -> "50%"."""
    text = format(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), "f")
    if text.endswith(".0"):
        text = text[:-2]
    return f"{text}%"


def affordability(
    *,
    monthly_income,
    other_monthly_debts,
    offer_payment,
    fifteen_payment,
    limit_pct=DEFAULT_DTI_LIMIT_PCT,
) -> Affordability:
    """Debt-to-income with each option's payment, against `limit_pct`.

    `offer_payment` and `fifteen_payment` are each option's monthly total;
    `other_monthly_debts` is anything owed monthly beyond it, the same for
    both options.

    Flags only ABOVE the limit: exactly at it passes. With no income on file it
    says so and computes nothing -- it never assumes one.
    """
    limit = to_decimal(limit_pct)
    if limit is None:
        limit = DEFAULT_DTI_LIMIT_PCT
    income = to_decimal(monthly_income)
    if income is None or income <= 0:
        return Affordability(
            state="unknown", message=NO_INCOME_MESSAGE, limit_pct=limit
        )

    other = max(to_decimal(other_monthly_debts) or Decimal("0"), Decimal("0"))
    with localcontext() as ctx:
        ctx.prec = 40
        dti_offer = (other + to_decimal(offer_payment)) / income * 100
        dti_15 = (other + to_decimal(fifteen_payment)) / income * 100

    if dti_15 > limit:
        if dti_offer > limit:
            message = (
                f"Both options are above the {_pct_text(limit)} limit. "
                f"Debt-to-income is {_pct_text(dti_offer)} with the current offer "
                f"and {_pct_text(dti_15)} with the 15-year payment."
            )
        else:
            message = (
                f"The 15-year payment puts debt-to-income at {_pct_text(dti_15)}, "
                f"above the {_pct_text(limit)} limit."
            )
        state = "over_limit"
    else:
        message = (
            f"Debt-to-income with the 15-year payment is {_pct_text(dti_15)}, "
            f"within the {_pct_text(limit)} limit."
        )
        state = "ok"
    return Affordability(
        state=state,
        message=message,
        limit_pct=limit,
        dti_offer_pct=dti_offer.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP),
        dti_15_pct=dti_15.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP),
    )


# --------------------------------------------------------------- scenario


@dataclass
class TermOption:
    """One column of the panel, read from one engine run."""

    months: int
    annual_rate: Decimal
    loan_amount: Decimal
    monthly_pi: Decimal
    monthly_mip: Decimal
    monthly_escrow: Decimal
    # Payment on debt the loan leaves unpaid: the engine's leftoverPayment.
    leftover_payment: Decimal
    # Everything paid monthly after closing: the engine's
    # newTotalPaymentGoodLoan, the figure the 30-year side shows.
    monthly_total: Decimal
    total_interest: Decimal
    payoff_date: date
    apr: Optional[Decimal]
    mip_annual_rate: Optional[Decimal]
    mip_duration: Optional[str]
    # Balance owed at the end of year 0, 1, 2 ...; index 0 is the loan amount.
    yearly_balances: list = field(default_factory=list)

    @property
    def years(self) -> int:
        return self.months // MONTHS_IN_YEAR

    @property
    def rate_pct(self) -> Decimal:
        return self.annual_rate * 100

    @property
    def apr_pct(self) -> Optional[Decimal]:
        return None if self.apr is None else self.apr * 100

    @property
    def mip_rate_pct(self) -> Optional[Decimal]:
        return None if self.mip_annual_rate is None else self.mip_annual_rate * 100


def balance_after(loan_amount, annual_rate, term_months: int, months_paid: int):
    """What the loan still owes after `months_paid` scheduled payments, exact
    (unrounded) amortization. services.projected_loan_balance does the
    arithmetic; at 0% it declines to, and the balance falls in a straight
    line."""
    if months_paid <= 0:
        return to_decimal(loan_amount)
    if months_paid >= term_months:
        return Decimal("0")
    projected = projected_loan_balance(
        float(loan_amount), float(annual_rate) * 100, term_months, months_paid
    )
    if projected is None:
        loan = to_decimal(loan_amount)
        return loan - loan * months_paid / term_months
    return max(to_decimal(projected), Decimal("0"))


def option_from_engine(engine_data, *, chart_years: int, first_payment: date):
    """A TermOption from one engine run (UserFinancialStatus.to_dict()).

    None when the run carries no priced offer.
    """
    calc = (engine_data or {}).get("calculatedData") or {}
    fin = (engine_data or {}).get("financialData") or {}
    loan = _num(calc, "newLoanAmountGoodLoan")
    rate = _num(calc, "newRateGoodLoan")
    term = _num(fin, "newTermWithGoodloan")
    total = _num(calc, "newTotalPaymentGoodLoan")
    if (
        loan is None
        or loan <= 0
        or rate is None
        or rate < 0
        or term is None
        or term <= 0
        or total is None
    ):
        return None
    months = int(term)

    # The engine's own call (UserFinancialStatus: new_payment_without_escrow).
    pi = to_decimal(
        calculate_payment_without_escrow(
            annual_interest_rate=float(rate),
            loan_amount=float(loan),
            total_periods=months,
        )
    )
    # The engine adds monthly MIP to the payment only for an FHA file.
    is_fha = bool(calc.get("isFhaClient"))
    mip = (_num(calc, "fhaMonthlyMip") or Decimal("0")) if is_fha else Decimal("0")

    with localcontext() as ctx:
        ctx.prec = 40
        total_interest = pi * months - loan
        balances = [
            balance_after(loan, rate, months, year * MONTHS_IN_YEAR)
            for year in range(chart_years + 1)
        ]

    return TermOption(
        months=months,
        annual_rate=rate,
        loan_amount=loan,
        monthly_pi=pi,
        monthly_mip=mip,
        monthly_escrow=_num(calc, "estimatedMonthlyEscrow") or Decimal("0"),
        leftover_payment=max(_num(calc, "leftoverPayment") or Decimal("0"), 0),
        monthly_total=total,
        total_interest=total_interest,
        payoff_date=add_months(first_payment, months - 1),
        apr=_num(calc, "estimatedAPR"),
        mip_annual_rate=_num(calc, "fhaAnnualMipRate") if is_fha else None,
        mip_duration=calc.get("fhaMipDuration") if is_fha else None,
        yearly_balances=balances,
    )


@dataclass
class EquityRow:
    year: int
    offer_balance: Decimal
    fifteen_balance: Decimal
    offer_equity: Optional[Decimal]
    fifteen_equity: Optional[Decimal]


@dataclass
class Comparison:
    home_value: Optional[Decimal]
    first_payment_date: date
    offer: TermOption
    fifteen: TermOption
    rate_adjustment_pct: Decimal
    affordability: Affordability
    equity_rows: list

    @property
    def loan_amount(self) -> Decimal:
        return self.offer.loan_amount

    @property
    def monthly_escrow(self) -> Decimal:
        return self.offer.monthly_escrow

    @property
    def shows_mip(self) -> bool:
        return self.offer.monthly_mip > 0 or self.fifteen.monthly_mip > 0

    @property
    def shows_leftover(self) -> bool:
        return self.offer.leftover_payment > 0 or self.fifteen.leftover_payment > 0

    @property
    def interest_saved(self) -> Decimal:
        return self.offer.total_interest - self.fifteen.total_interest

    @property
    def extra_per_month(self) -> Decimal:
        """The difference in the monthly total: P&I and MIP both move with
        the term; escrow and leftover debt do not."""
        return self.fifteen.monthly_total - self.offer.monthly_total

    @property
    def years_sooner(self) -> int:
        return self.offer.years - self.fifteen.years

    @property
    def rate_adjustment_abs(self) -> Decimal:
        return abs(self.rate_adjustment_pct)


# ------------------------------------------------------------------ chart

CHART_WIDTH = 640
CHART_HEIGHT = 240
_PAD_LEFT, _PAD_RIGHT, _PAD_TOP, _PAD_BOTTOM = 72, 16, 14, 34


def _nice_step(span: Decimal) -> Decimal:
    """A 1/2/5 x 10^n step giving at most five gridlines across `span`."""
    if span <= 0:
        return Decimal("1")
    raw = span / 5
    magnitude = Decimal(10) ** (len(str(int(raw))) - 1) if raw >= 1 else Decimal("1")
    for multiple in (1, 2, 5, 10):
        step = magnitude * multiple
        if span / step <= 5:
            return step
    return magnitude * 10


def _short_money(value: Decimal) -> str:
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000:
        text = (
            format((value / 1_000_000).quantize(Decimal("0.1")), "f")
            .rstrip("0")
            .rstrip(".")
        )
        return f"{sign}${text}M"
    if value >= 1_000:
        return (
            f"{sign}${int((value / 1000).to_integral_value(rounding=ROUND_HALF_UP))}k"
        )
    return f"{sign}${int(value)}"


def equity_chart(comparison: Comparison) -> dict:
    """Geometry for a small inline SVG: one line per term, by year.

    Equity when the home value is known, otherwise the remaining balance --
    the chart says which in `measure`. Coordinates only; the template draws.
    """
    rows = comparison.equity_rows
    by_equity = comparison.home_value is not None
    if by_equity:
        offer_values = [r.offer_equity for r in rows]
        fifteen_values = [r.fifteen_equity for r in rows]
    else:
        offer_values = [r.offer_balance for r in rows]
        fifteen_values = [r.fifteen_balance for r in rows]

    values = offer_values + fifteen_values
    low = min(min(values), Decimal("0"))
    high = max(values)
    step = _nice_step(high - low)
    y_min = (low / step).to_integral_value(rounding=ROUND_FLOOR) * step
    y_max = (high / step).to_integral_value(rounding=ROUND_CEILING) * step
    if y_max == y_min:
        y_max = y_min + step

    years = rows[-1].year or 1
    plot_w = CHART_WIDTH - _PAD_LEFT - _PAD_RIGHT
    plot_h = CHART_HEIGHT - _PAD_TOP - _PAD_BOTTOM

    def x(year):
        return round(_PAD_LEFT + plot_w * year / years, 1)

    def y(value):
        return round(float(_PAD_TOP + plot_h * (y_max - value) / (y_max - y_min)), 1)

    def points(series):
        return " ".join(f"{x(r.year)},{y(v)}" for r, v in zip(rows, series))

    y_ticks = []
    tick = y_min
    while tick <= y_max:
        y_ticks.append({"y": y(tick), "label": _short_money(tick)})
        tick += step
    x_ticks = [{"x": x(year), "label": str(year)} for year in range(0, years + 1, 5)]

    return {
        "width": CHART_WIDTH,
        "height": CHART_HEIGHT,
        "measure": "equity" if by_equity else "balance",
        "plot_left": _PAD_LEFT,
        "y_label_x": _PAD_LEFT - 8,
        "plot_right": CHART_WIDTH - _PAD_RIGHT,
        "plot_bottom": CHART_HEIGHT - _PAD_BOTTOM,
        "x_label_y": CHART_HEIGHT - 10,
        "offer_points": points(offer_values),
        "fifteen_points": points(fifteen_values),
        "y_ticks": y_ticks,
        "x_ticks": x_ticks,
    }


# ------------------------------------------------------------- page input


def first_payment_after(today: date) -> date:
    """First payment for a loan that closes this month: the first of the
    month after next, the usual skip-a-month schedule."""
    return add_months(today, 2)


def unavailable_reason(calculated_data) -> Optional[str]:
    """Why the page's offer cannot have a 15-year option, or None if it can.

    Checked before the 15-year engine run, so a client with no offer costs
    nothing extra.
    """
    calculated = (calculated_data or {}).get("calculatedData") or {}
    financial = (calculated_data or {}).get("financialData") or {}
    if not calculated:
        return NO_OFFER_MESSAGE
    if calculated.get("isHomeEquityLoan"):
        return (
            "This client's offer is a home-equity loan behind the first mortgage. "
            "The 15-year option covers first-mortgage refinances only."
        )
    loan_amount = _num(calculated, "newLoanAmountGoodLoan")
    offer_rate = _num(calculated, "newRateGoodLoan")
    if loan_amount is None or loan_amount <= 0 or offer_rate is None or offer_rate < 0:
        return NO_OFFER_MESSAGE
    term = _num(financial, "newTermWithGoodloan")
    if term is not None and 0 < term <= FIFTEEN_YEAR_MONTHS:
        return "This offer is already 15 years or shorter."
    return None


def panel_for_client(
    calculated_data,
    fifteen_year_data,
    *,
    client_level=None,
    today: date,
    rate_adjustment_pct=FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT,
    dti_limit_pct=DEFAULT_DTI_LIMIT_PCT,
) -> dict:
    """What the client page's "15-year option" panel shows.

    `calculated_data` is the page's engine run (UserFinancialStatus.to_dict());
    `fifteen_year_data` is the same engine run at 180 months
    (views.fifteen_year_engine_data). Every figure is read from one or the
    other by key name. Never raises for a missing figure: returns
    {"available": False, "reason": ...} so the page can say why instead of
    breaking.
    """

    def unavailable(reason):
        return {"available": False, "reason": reason}

    reason = unavailable_reason(calculated_data)
    if reason:
        return unavailable(reason)

    calculated = calculated_data.get("calculatedData") or {}
    financial = calculated_data.get("financialData") or {}
    first_payment = first_payment_after(today)

    fifteen_term = _num(
        (fifteen_year_data or {}).get("financialData"), "newTermWithGoodloan"
    )
    if fifteen_term != FIFTEEN_YEAR_MONTHS:
        return unavailable(NOT_PRICED_MESSAGE)

    offer_term = _num(financial, "newTermWithGoodloan")
    offer_months = (
        int(offer_term)
        if offer_term is not None and offer_term > 0
        else THIRTY_YEAR_MONTHS
    )
    chart_years = -(-max(offer_months, FIFTEEN_YEAR_MONTHS) // MONTHS_IN_YEAR)

    offer = option_from_engine(
        calculated_data, chart_years=chart_years, first_payment=first_payment
    )
    if offer is None:
        return unavailable(NO_OFFER_MESSAGE)
    fifteen = option_from_engine(
        fifteen_year_data, chart_years=chart_years, first_payment=first_payment
    )
    if fifteen is None:
        return unavailable(NOT_PRICED_MESSAGE)

    # Each option's monthly total already holds escrow, FHA mortgage
    # insurance and the payment on any debt the loan could not absorb.
    # An IRRRL refinances the mortgage alone, so every other debt is still
    # owed when the loan is underwritten and counts against income here.
    # Since ISA-07 the engine's total carries the part the skipped-payment
    # cash would NOT pay off (leftoverPayment); swap it for all of them, so an
    # affordability check never leans on a payoff the client has yet to make.
    # The engine computes both the same way at either term.
    # The accounts the rep left unticked are still paid after closing, so they
    # count against income in both columns (Salvador, 2026-10-21). Neither
    # option's total carries them: each total is newTotalPaymentGoodLoan.
    other = _num(calculated, "untickedDebtPayment") or Decimal("0")
    if client_level == 2:
        other -= _num(calculated, "leftoverPayment") or Decimal("0")
        # The ticked accounts only: totalNonMortgagePayment now counts the
        # unticked ones too, and they are already in `other` above.
        plan_non_mortgage = _num(calculated, "planNonMortgagePayment")
        if plan_non_mortgage is None:
            plan_non_mortgage = _num(calculated, "totalNonMortgagePayment")
        other += plan_non_mortgage or Decimal("0")
    other = max(other, Decimal("0"))

    salary = _num(calculated, "estimatedAnnualSalary")
    monthly_income = (
        salary / MONTHS_IN_YEAR if salary is not None and salary > 0 else None
    )

    home = _num(financial, "homeMarketValue")
    if home is not None and home <= 0:
        home = None
    rows = []
    for year in range(chart_years + 1):
        ob = offer.yearly_balances[year]
        fb = fifteen.yearly_balances[year]
        rows.append(
            EquityRow(
                year=year,
                offer_balance=ob,
                fifteen_balance=fb,
                offer_equity=None if home is None else home - ob,
                fifteen_equity=None if home is None else home - fb,
            )
        )

    comparison = Comparison(
        home_value=home,
        first_payment_date=first_payment,
        offer=offer,
        fifteen=fifteen,
        rate_adjustment_pct=to_decimal(rate_adjustment_pct) or Decimal("0"),
        affordability=affordability(
            monthly_income=monthly_income,
            other_monthly_debts=other,
            offer_payment=offer.monthly_total,
            fifteen_payment=fifteen.monthly_total,
            limit_pct=dti_limit_pct,
        ),
        equity_rows=rows,
    )
    milestones = [
        row
        for row in comparison.equity_rows
        if row.year in (5, 10, 15, 20) or row.year == comparison.equity_rows[-1].year
    ]
    return {
        "available": True,
        "comparison": comparison,
        "chart": equity_chart(comparison),
        "milestones": milestones,
        "is_fha": bool(calculated.get("isFhaClient")),
    }
