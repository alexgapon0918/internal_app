"""EXSTNGIMPL-396 -- figures the printed client sheet (SSP) shows as sums.

Client 365707's book printed

    $7,007 current payments - $3,269 GoodLoan payment + $-991 tax = $2,747

The tax cell was never read from the tax figure. The template back-computed it
as savings + GoodLoan payment - current payments, so anything the three printed
terms left out landed on the tax line.

What they left out is debt the loan does not pay off. Two kinds:

* Debt the new loan was too small to absorb. services.py counts its payment
  (leftoverPayment) inside totalLiabilityPayment and so inside the saving
  (EXSTNGIMPL-329).
* Accounts the rep left unticked on the soft pull. Every surface reads one
  result (views.get_user_financial_data): "current state" figures such as
  totalMonthlyPayment include them, while the GoodLoan plan and the saving are
  computed without them. Their payments are in the printed "current payments"
  and in nothing else on the page.

Either way the saving is right and the page was not. The functions here build
the equation from the figures the engine already computed, with the leftover as
its own line, and round each term once so the printed terms add up to the
printed total.

Nothing here changes a figure services.py produces.
"""

from decimal import ROUND_HALF_UP, Decimal
import logging

from sales_app import figures

logger = logging.getLogger(__name__)

# The unticked accounts' payment and balance, as views.get_user_financial_data
# adds them to calculatedData. Absent (so 0) on a context built some other way.
UNTICKED_DEBT_PAYMENT = "untickedDebtPayment"
UNTICKED_DEBT_BALANCE = "untickedDebtBalance"
# The book's original names for the same two figures (EXSTNGIMPL-396), still
# set beside the neutral ones and read when those are absent.
BOOK_EXCLUDED_DEBT_PAYMENT = "bookExcludedDebtPayment"
BOOK_EXCLUDED_DEBT_BALANCE = "bookExcludedDebtBalance"

# A rounding gap above this means the engine's own figures disagree, not that
# rounding moved a dollar. It is logged, not hidden.
_ROUNDING_TOLERANCE = 2


def _number(value):
    """A float for any figure the engine may hand over; 0 for blanks."""
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _whole_dollars(value):
    """Whole dollars, half up: the display layer's rule (figures.money)."""
    return figures.money(_number(value)) or 0


def _get(calculated, key):
    """Read a key without tripping dict subclasses that invent missing keys."""
    try:
        return calculated[key] if key in calculated else None
    except TypeError:
        return None


def _unticked(calculated, key, book_key):
    """The unticked accounts' figure under its neutral key or the book's."""
    value = _get(calculated, key)
    return _get(calculated, book_key) if value is None else value


def kept_student_loans(financial):
    """(monthly payment, balance) of the student loans the client keeps.

    EXSTNGIMPL-355 (Salvador, 2026-10-20): since PR #233/#235 student loans are
    left out of the payoff unless the rep opts them in
    (consolidateStudentLoans; services.student_loan_consolidation returns 0, 0
    otherwise). Those are kept on purpose, so the sheet must not call them
    "debts this loan doesn't pay off". When the rep opted them in they are part
    of the plan, and any balance the loan could not cover is ordinary leftover.
    """
    if not financial or _get(financial, "consolidateStudentLoans"):
        return 0.0, 0.0
    return (
        max(_number(_get(financial, "studentLoanPayment")), 0.0),
        max(_number(_get(financial, "studentLoanBalance")), 0.0),
    )


def build_savings_equation(calculated, financial=None):
    """The monthly-savings equation exactly as the page prints it.

        current - goodloan_payment - kept_student_payment - unpaid_payment
            + tax = total

    current               totalMonthlyPayment, what the client pays today (on
                          the book, every account, ticked or not).
    goodloan_payment      the new loan's own payment, escrow included
                          (newMortgagePaymentGoodLoan).
    kept_student_payment  student loans the client keeps (EXSTNGIMPL-355): the
                          unconsolidated studentLoanPayment, but only the part
                          that is inside `current`. The engine leaves kept
                          student loans out of its own current-payment total, so
                          on the book they can only arrive with the unticked
                          accounts (untickedDebtPayment); that caps it.
                          Subtracting more would break the sum.
    unpaid_payment        payments on other debts this loan does not pay off:
                          whatever totalLiabilityPayment adds on top of the new
                          loan's payment (the leftover; the kept first mortgage
                          for the home-equity loan), plus on the book the
                          unticked accounts, less the kept student loans.
    tax                   monthlyTaxSavings, floored at 0 (EXSTNGIMPL-289).
    total                 totalMonthlySavingsWithTaxes, the headline everywhere.

    Each term is rounded once. Rounding can leave the rounded terms a dollar
    away from the rounded total; that dollar goes to the tax line when there is
    one (it is printed nowhere else), then the unpaid line, then the student
    line, otherwise to the GoodLoan payment.
    """
    current_raw = _number(_get(calculated, "totalMonthlyPayment"))
    total_raw = _number(_get(calculated, "totalMonthlySavingsWithTaxes"))
    liability_raw = _number(_get(calculated, "totalLiabilityPayment"))

    new_payment = _get(calculated, "newMortgagePaymentGoodLoan")
    if new_payment is None:
        # Older cached results predate EXSTNGIMPL-377's key.
        new_payment_raw = liability_raw - max(
            _number(_get(calculated, "leftoverPayment")), 0
        )
    else:
        new_payment_raw = _number(new_payment)

    tax = _get(calculated, "monthlyTaxSavings")
    if tax is None:
        tax_raw = total_raw - _number(_get(calculated, "paymentReduction"))
    else:
        tax_raw = _number(tax)
    tax_raw = max(tax_raw, 0.0)

    excluded_raw = max(
        _number(
            _unticked(calculated, UNTICKED_DEBT_PAYMENT, BOOK_EXCLUDED_DEBT_PAYMENT)
        ),
        0.0,
    )
    kept_student_raw = min(kept_student_loans(financial)[0], excluded_raw)
    unpaid_raw = (
        max(liability_raw - new_payment_raw, 0.0) + excluded_raw - kept_student_raw
    )

    current = _whole_dollars(current_raw)
    total = _whole_dollars(total_raw)
    tax_savings = _whole_dollars(tax_raw)
    goodloan_payment = _whole_dollars(new_payment_raw)
    kept_student_payment = _whole_dollars(kept_student_raw)
    unpaid_payment = _whole_dollars(unpaid_raw)

    gap = (
        current
        - goodloan_payment
        - kept_student_payment
        - unpaid_payment
        + tax_savings
        - total
    )
    if abs(gap) > _ROUNDING_TOLERANCE:
        logger.warning(
            "SSP savings equation off by $%s before balancing: current=%s "
            "goodloan=%s kept_student=%s unpaid=%s tax=%s total=%s",
            gap,
            current,
            goodloan_payment,
            kept_student_payment,
            unpaid_payment,
            tax_savings,
            total,
        )
    if gap:
        # The tax line first: it is printed nowhere else, while the payments
        # and the leftover appear on other pages and must read the same
        # there (round-once, 2026-10-22).
        if tax_savings > 0 and tax_savings + gap >= 0:
            tax_savings += gap
        elif unpaid_payment > 0 and unpaid_payment + gap >= 0:
            unpaid_payment += gap
        elif kept_student_payment > 0 and kept_student_payment + gap >= 0:
            kept_student_payment += gap
        else:
            goodloan_payment += gap

    show_unpaid = unpaid_payment > 0
    show_kept_student = kept_student_payment > 0
    # Everything still paid outside the new loan, for copy that must not call
    # the new payment the client's only one.
    kept_payment = unpaid_payment + kept_student_payment
    return {
        "current": current,
        "goodloan_payment": goodloan_payment,
        "kept_student_payment": kept_student_payment,
        "show_kept_student": show_kept_student,
        "unpaid_payment": unpaid_payment,
        "show_unpaid": show_unpaid,
        # 4, 5 or 6 printed terms; the book's row narrows its cells to fit.
        "extra_terms": int(show_unpaid) + int(show_kept_student),
        "kept_payment": kept_payment,
        "tax_savings": tax_savings,
        "total": total,
        # "Your GoodLoan saving" before tax, on the rebuttals sheet.
        "before_tax": total - tax_savings,
    }


def build_unpaid_debt(calculated, financial=None):
    """Balances this loan leaves owing, for the "accounts paid off" copy.

    `balance` is debt the loan does not pay off: leftoverBalance (what it was
    too small to absorb) plus untickedDebtBalance (unticked
    accounts). Neither contains kept student loans -- the engine leaves them
    out of totalCurrentBalance -- so this is already the non-student remainder.
    `kept_student_balance` is reported on its own (EXSTNGIMPL-355).
    """
    balance = max(_number(_get(calculated, "leftoverBalance")), 0.0) + max(
        _number(
            _unticked(calculated, UNTICKED_DEBT_BALANCE, BOOK_EXCLUDED_DEBT_BALANCE)
        ),
        0.0,
    )
    rounded = _whole_dollars(balance)
    kept_student = _whole_dollars(kept_student_loans(financial)[1])
    return {
        "balance": rounded,
        "remains": rounded >= 1,
        "kept_student_balance": kept_student,
        "keeps_student_loans": kept_student >= 1,
    }


def _compact(value, unit):
    """$35K / $1.25M / $512, as the cash pages print figures."""
    if unit == 1_000_000:
        # value is in hundredths of $1M; trailing zeros dropped as
        # figures.compact prints them ($1.2M, $2M).
        return "${}M".format("{:,.2f}".format(value / 100).rstrip("0").rstrip("."))
    if unit == 1_000:
        return "${:,}K".format(value)
    return "${:,}".format(value)


def build_cash_equation(calculated):
    """additional cash + debt in the plan = total cash available, as printed.

    totalAvailableCashOut is, by services.calculate_total_cash_available's
    definition, the debt the loan clears plus additionalCashAvailable, both
    included-only. The book printed nonMortgageBalance as the middle term, and
    the hybrid book replaces that key with the ticked-plus-unticked figure, so
    365707's page read $35K + $233K = $198K.

    The middle term is therefore the total less the additional cash, in the
    same unit as the printed total, so the three cells add up after rounding.
    Returns None when the engine could not compute the total.
    """
    total_raw = _get(calculated, "totalAvailableCashOut")
    if total_raw is None or _number(total_raw) < 0:
        return None
    total_raw = _number(total_raw)
    additional_raw = max(_number(_get(calculated, "additionalCashAvailable")), 0.0)

    if total_raw >= 1_000_000:
        unit, scale = 1_000_000, Decimal("0.01")
    elif total_raw >= 1_000:
        unit, scale = 1_000, Decimal("1")
    else:
        unit, scale = 1, Decimal("1")

    def in_unit(value):
        quantized = (Decimal(str(value)) / unit).quantize(scale, rounding=ROUND_HALF_UP)
        # Work in integers: hundredths for $M, whole units otherwise.
        return int(quantized * 100) if unit == 1_000_000 else int(quantized)

    total = in_unit(total_raw)
    additional = min(in_unit(additional_raw), total)
    debt = total - additional
    return {
        "additional": _compact(additional, unit) if additional else "$0",
        "debt": _compact(debt, unit) if debt else "$0",
        "total": _compact(total, unit) if total else "$0",
    }


def build_non_mortgage_payment_share(chart_payment):
    """The "non-mortgage payment is N% of total payments" figure.

    It divided totalNonMortgagePayment (then included-only on the book; all
    debts since views.get_user_financial_data became the one result) by
    totalMonthlyPayment (ticked and unticked), so 365707 read 57% beside
    category shares summing to 71.2%. It is now the sum of the category shares
    printed under the chart.
    """
    return figures.share_label(
        sum(float(item.get("pct") or 0) for item in chart_payment)
    )


def build_show_low_rate_copy(financial, calculated):
    """True only when the client's current rate is at or below GoodLoan's.

    "Super low mortgage rate" copy told a 7.78% borrower, offered 6.75%, that
    her rate was fantastic. An unknown current rate gets the neutral copy.
    """
    current = _number(_get(financial, "mortgageCurrentRate"))  # percent
    offer = _get(calculated, "newRateGoodLoan")
    if offer is None:
        offer = _get(calculated, "personalizedGoodloanRate")
    offer = _number(offer)  # decimal
    if current <= 0 or offer <= 0:
        return False
    return round(current, 3) <= round(offer * 100, 3)


def build_ssp_context(calculated, financial, chart_payment):
    """Everything above, keyed as the templates read it."""
    return {
        "savings_equation": build_savings_equation(calculated, financial),
        "unpaid_debt": build_unpaid_debt(calculated, financial),
        "cash_equation": build_cash_equation(calculated),
        "non_mortgage_payment_pct": build_non_mortgage_payment_share(chart_payment),
        "show_low_rate_copy": build_show_low_rate_copy(financial, calculated),
    }
