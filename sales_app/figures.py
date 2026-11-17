"""One display layer: every figure a surface prints, rounded once, here.

Product rule (Salvador, 2026-10-21): rates and APR print to 3 decimals
(7.125%), dollars whole ($1,946, half up), months and years whole. Rounded
once, in one place, not per template.

Two things live here.

1. ``engine_figures(calc, fin)`` -- raw, UNROUNDED figures every surface needs
   and used to compute for itself (templates, the webapp, the CRM). They are
   added to calculatedData as first-class keys by
   views._finish_financial_result, so the portal, books, letters, emails, the
   mailer export and the quote endpoint all read the same numbers.

2. ``build_display(calculated_data)`` -- the ``display`` dict every template
   prints from: each calculatedData / financialData figure rounded by its kind
   (``display.totalMonthlyPayment`` -> 7007, ``display.newRateGoodLoan`` ->
   "6.750"), the same figures as whole years (``display.years.<months key>``),
   as $35K / $1.25M (``display.compact.<key>``), unsigned
   (``display.abs.<key>``), plus figures the pages print as sums, differences
   or shares. A figure printed beside its terms is built from the ROUNDED
   terms, so the printed terms add up to the printed total (the approach
   ssp_figures.build_savings_equation takes for the savings equation).
   ``display.raw`` is the unrounded merged dict, for anything that still needs
   to do math.

Nothing here changes a figure services.py produces.

New engine keys (raw; definitions)
==================================

=====================================  =========================================
key                                    definition
=====================================  =========================================
interestSavingsWithGoodLoan            totalInterestToBePaid
                                       - interestWithGoodLoanSavingsApplied
lifetimeInterestSaved                  the same figure, under the webapp's name
mortgageInterestSavedWithGoodLoan      totalInterestToBePaidOnHighestMortgage
                                       - interestWithGoodLoanSavingsApplied: the
                                       IRRRL sheet's "Mortgage interest saved"
                                       (interestSavingsWithGoodLoan is the
                                       book's "total interest", all debts)
effectiveRateWithGoodLoanRaw           the engine's effective rate, a fraction
                                       (effectiveRateWithGoodLoan is the "%"
                                       string the pages print)
effectiveRateReduction                 currentBlendedRate
                                       - effectiveRateWithGoodLoanRaw (fraction)
totalPaidCurrentPlan                   totalCurrentBalance + totalInterestToBePaid
totalPaidWithGoodLoan                  newLoanAmountGoodLoan
                                       + interestWithGoodLoanSavingsApplied
currentYearlyMortgageInterest          mortgageOverallBalance
                                       x mortgageCurrentRate / 100
yearlyHomeEquityCurrently              monthlyHomeEquityCurrently x 12
monthlyHomeEquityIncrease              monthlyHomeEquityGoodloanWithSavings
                                       - monthlyHomeEquityCurrently
yearlyHomeEquityIncrease               monthlyHomeEquityIncrease x 12
equityBuiltWithGoodLoan                monthlyHomeEquityGoodloanNoSavings
                                       + totalMonthlySavingsWithTaxes (monthly;
                                       what one_pagers / fourth_letter summed)
yearlyEquityBuiltWithGoodLoan          equityBuiltWithGoodLoan x 12
acceleratedMonthlyPayment              newPaymentGoodLoanNoEscrow
                                       + totalMonthlySavingsWithTaxes
monthlyPaymentNotToEquityCurrently     totalMonthlyPayment
                                       - monthlyHomeEquityCurrently
monthlyPaymentNotToEquityGoodloan      totalMonthlyPayment
                                       - monthlyHomeEquityGoodloanWithSavings
homeValueIncrease                      homeMarketValue - purchasePrice; None
                                       without a purchase price
irrrlCashAtClosingNetOfCosts           cashBenefitDeferredPayment5Escrows
                                       - estimatedClosingCost
irrrlFirstYearImpact                   paymentReduction x 12
                                       + irrrlCashAtClosingNetOfCosts
deferredPaymentPerMonth                twoDeferredPayments / 2
installmentMonthlyPayment              max(installmentTotalMonthlyPayment,
                                       installmentEstimatedMonthlyPayment)
autoLoanTotalMonthlyPayment            autoLoanMaxPayment + autoLoanMaxPayment2
interestSavedWithExtraPayment          (services.py) interest with the
                                       reinvested savings alone less interest
                                       with savings + $300/mo
                                       (services.PRESENTATION_EXTRA_PAYMENT),
                                       via additional_payment_shaves_off
<x>PaymentShare                        a payment as a percent of
                                       totalMonthlyPayment (see SHARE_OF_PAYMENT)
=====================================  =========================================

Every one is None when an input it needs is None (an unavailable quote stays
unavailable). Already-computed keys the other surfaces now read directly:
termReductionWithSavingsAppliedToRemainingTerm, currentYearlyTaxBenefit,
yearlyTaxBenefitDifference, monthlyTaxSavings, additionalCashAvailable,
cashOutBasisValue, cashOutBasisPercent, totalAvailableEquity,
equityThroughPayments, equityThroughOwnership, fhaMonthlyMip, fhaUfmip,
newMortgagePaymentGoodLoan.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Decimal places, by kind: the one rule (Salvador, 2026-10-21; shares and
# DTI whole, 2026-10-22). Pages that
# format in the browser (the soft pull) read these too.
DISPLAY_RULES = {"dollars": 0, "rates": 3, "percents": 0, "terms": 0}

# Rates stored as fractions (0.0675): printed as a percent to 3 decimals.
RATE_FRACTION_KEYS = frozenset(
    {
        "baseGoodloanRate",
        "personalizedGoodloanRate",
        "newRateGoodLoan",
        "currentBlendedRate",
        "effectiveRateWithGoodLoanRaw",
        "effectiveRateReduction",
        "estimatedAPR",
        "fhaAnnualMipRate",
        "irrrlCurrentRate",
    }
)
# Rates stored as percents (7.78): printed to 3 decimals.
RATE_PERCENT_KEYS = frozenset({"mortgageCurrentRate", "secondMortgageCurrentRate"})
# Percents that are not rates (DTI, shares): printed whole.
PERCENT_KEYS = frozenset(
    {"debtToIncome", "goodloanDebtToIncome", "creditCardUtilization"}
)
# Terms in months: whole months; display.years.<key> is the same term in
# whole years.
MONTH_KEYS = frozenset(
    {
        "remainingTermCurrentMortgage",
        "termGoodLoanSavingsApplied",
        "termScenarioMaxTermReduction",
        "termWithSavingsPlus500",
        "termWithSavingsPlus1000",
        "termWithSavingsPlus1500",
        "termWithScenario2",
        "firstThirdDurationMonths",
        "secondThirdDurationMonths",
        "finalThirdDurationMonths",
        "mortgageTermLength",
        "newTermWithGoodloan",
        "secondMortgageTermLength",
    }
)
# Whole numbers that are not dollars: years, ages, counts, scores, days.
WHOLE_KEYS = frozenset(
    {
        "termReductionWithSavingsAppliedToRemainingTerm",
        "termReductionWithSavingsAppliedTo30Years",
        "ageWhenCurrentDebtPaid",
        "yearToUseForInflation",
        "ficoScoreSkyrocket",
        "openAccountsCount",
        "refinanceCount",
        "publicRecordsAndCollections",
        "thatsEnoughToBuyHowManyCarsWithCreditCardInterest",
        "totalMonthlyPaymentsEliminated",
        "oneDollarSavesDays",
        "cashOutBasisPercent",
        "fico",
        "level",
        "userId",
        "financialStatusId",
    }
)
# Printed as given: an assumption, not a computed figure (4.5 months of
# escrow refunded).
AS_IS_KEYS = frozenset({"escrowRefundMonths"})

# <name>PaymentShare = <payment key> / totalMonthlyPayment, as a percent.
SHARE_OF_PAYMENT = {
    "mortgagePaymentShare": "mortgageMonthlyPayment",
    "primaryMortgagePaymentShare": "primaryMortgagePayment",
    "secondMortgagePaymentShare": "helocSecondMortgageMonthlyPayment",
    "revolvingPaymentShare": "revolvingDebtMonthlyPayment",
    "autoLoanPaymentShare": "autoLoanTotalMonthlyPayment",
    "installmentPaymentShare": "installmentMonthlyPayment",
    "nonMortgagePaymentShare": "totalNonMortgagePayment",
    "homeEquityCurrentlyPaymentShare": "monthlyHomeEquityCurrently",
    "homeEquityGoodloanPaymentShare": "monthlyHomeEquityGoodloanWithSavings",
}

# --------------------------------------------------------------------------
# Rounding rules. Decimal, half up: $2,746.50 is $2,747 everywhere (Python's
# round() is banker's rounding and would print $2,746).
# --------------------------------------------------------------------------


def _decimal(value):
    """A finite Decimal for any number the engine hands over; None otherwise."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("%").replace(",", "")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _quantize(number, places):
    return number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def money(value):
    """Whole dollars, half up: 1946.5 -> 1947. None stays None."""
    number = _decimal(value)
    return None if number is None else int(_quantize(number, DISPLAY_RULES["dollars"]))


whole = money  # months, years, counts: the same half-up whole number


# Rates and percents are Decimals: they print as "7.125" / "35.6" and still
# compare as numbers in a template's {% if %}.


def rate(value):
    """A rate stored as a fraction, as a 3-decimal percent: 0.07125 -> 7.125."""
    number = _decimal(value)
    return None if number is None else _quantize(number * 100, DISPLAY_RULES["rates"])


def rate_from_percent(value):
    """A rate stored as a percent, to 3 decimals: 7.78 -> 7.780."""
    number = _decimal(value)
    return None if number is None else _quantize(number, DISPLAY_RULES["rates"])


def share_geometry(value):
    """A share for chart geometry (bar widths, slice angles): 1 decimal, so a
    0.3% debt still draws. Printed shares read share_label instead."""
    number = _decimal(value)
    return None if number is None else _quantize(number, 1)


def share_label(value):
    """A share as printed: whole, half up; "<1" for a share that rounds to 0
    but is not nothing (2026-10-22: never drop a debt from the chart)."""
    number = _decimal(value)
    if number is None:
        return ""
    whole = _quantize(number, DISPLAY_RULES["percents"])
    return "<1" if whole == 0 and number > 0 else str(whole)


def percent(value):
    """A percent that is not a rate (a share, DTI), whole, half up: 71.5 -> 72."""
    number = _decimal(value)
    return None if number is None else _quantize(number, DISPLAY_RULES["percents"])


def years(months):
    """A term in months as whole years, half up: 138 -> 12 (11.5 years)."""
    number = _decimal(months)
    return None if number is None else int(_quantize(number / 12, 0))


def compact(value):
    """$512 / $35K / $1.25M from the whole-dollar figure, or None.

    Thousands are whole; millions keep two decimals with trailing zeros
    dropped ($1.04M, $1.3M, $2M) -- compact_money's rule, now the only one.
    """
    dollars = money(value)
    if dollars is None:
        return None
    sign = "-" if dollars < 0 else ""
    dollars = abs(dollars)
    if dollars >= 1_000_000:
        millions = _quantize(Decimal(dollars) / 1_000_000, 2)
        text = f"{millions:,.2f}".rstrip("0").rstrip(".")
        return f"{sign}${text}M"
    if dollars >= 1_000:
        return f"{sign}${int(_quantize(Decimal(dollars) / 1_000, 0)):,}K"
    return f"{sign}${dollars:,}"


def display_value(key, value):
    """``value`` rounded by the rule for ``key``'s kind; non-numbers as given."""
    if key in AS_IS_KEYS or isinstance(value, (bool, list, dict, tuple)):
        return value
    if _decimal(value) is None or isinstance(value, str):
        # Strings the engine already formats ("8 years 0 months", "2.5%") and
        # blanks pass through untouched.
        return value
    if key in RATE_FRACTION_KEYS:
        return rate(value)
    if key in RATE_PERCENT_KEYS:
        return rate_from_percent(value)
    if key.endswith("PaymentShare"):
        return share_geometry(value)
    if key in PERCENT_KEYS:
        return percent(value)
    return money(value)  # dollars, and the whole-number kinds above


# --------------------------------------------------------------------------
# Raw engine figures (unrounded).
# --------------------------------------------------------------------------


def _num(mapping, key):
    """A float, or None when absent / blank / not a number."""
    number = _decimal(mapping.get(key)) if mapping else None
    return None if number is None else float(number)


def _all(*values):
    return all(v is not None for v in values)


def _minus(a, b):
    return a - b if _all(a, b) else None


def _plus(a, b):
    return a + b if _all(a, b) else None


def _times(a, factor):
    return a * factor if a is not None else None


def engine_figures(calc, fin):
    """The raw keys in the module docstring's table, from the merged result.

    ``calc`` is calculatedData after the current-state merge (so
    totalMonthlyPayment counts every debt) and before effectiveRateWithGoodLoan
    is formatted; ``fin`` is financialData.
    """
    c = lambda key: _num(calc, key)  # noqa: E731
    f = lambda key: _num(fin, key)  # noqa: E731

    interest_saved = _minus(
        c("totalInterestToBePaid"), c("interestWithGoodLoanSavingsApplied")
    )
    effective = c("effectiveRateWithGoodLoan")
    if isinstance(calc.get("effectiveRateWithGoodLoan"), str):
        # Already the page's "6.13%": the fraction is gone, so leave any raw
        # value an earlier pass stored.
        effective = c("effectiveRateWithGoodLoanRaw")
    current_equity = c("monthlyHomeEquityCurrently")
    goodloan_equity = c("monthlyHomeEquityGoodloanWithSavings")
    equity_increase = _minus(goodloan_equity, current_equity)
    equity_built = _plus(
        c("monthlyHomeEquityGoodloanNoSavings"), c("totalMonthlySavingsWithTaxes")
    )
    net_at_closing = _minus(
        c("cashBenefitDeferredPayment5Escrows"), c("estimatedClosingCost")
    )
    overall_balance, current_rate = f("mortgageOverallBalance"), f(
        "mortgageCurrentRate"
    )
    purchase_price = f("purchasePrice")
    installment = [
        v
        for v in (
            f("installmentTotalMonthlyPayment"),
            f("installmentEstimatedMonthlyPayment"),
        )
        if v is not None
    ]
    auto = [v for v in (f("autoLoanMaxPayment"), f("autoLoanMaxPayment2")) if v]
    total_payment = c("totalMonthlyPayment")

    figures = {
        "interestSavingsWithGoodLoan": interest_saved,
        "mortgageInterestSavedWithGoodLoan": _minus(
            c("totalInterestToBePaidOnHighestMortgage"),
            c("interestWithGoodLoanSavingsApplied"),
        ),
        "lifetimeInterestSaved": interest_saved,
        "effectiveRateWithGoodLoanRaw": effective,
        "effectiveRateReduction": _minus(c("currentBlendedRate"), effective),
        "totalPaidCurrentPlan": _plus(
            c("totalCurrentBalance"), c("totalInterestToBePaid")
        ),
        "totalPaidWithGoodLoan": _plus(
            c("newLoanAmountGoodLoan"), c("interestWithGoodLoanSavingsApplied")
        ),
        "currentYearlyMortgageInterest": (
            overall_balance * current_rate / 100
            if _all(overall_balance, current_rate)
            else None
        ),
        "yearlyHomeEquityCurrently": _times(current_equity, 12),
        "monthlyHomeEquityIncrease": equity_increase,
        "yearlyHomeEquityIncrease": _times(equity_increase, 12),
        "equityBuiltWithGoodLoan": equity_built,
        "yearlyEquityBuiltWithGoodLoan": _times(equity_built, 12),
        "acceleratedMonthlyPayment": _plus(
            c("newPaymentGoodLoanNoEscrow"), c("totalMonthlySavingsWithTaxes")
        ),
        "monthlyPaymentNotToEquityCurrently": _minus(total_payment, current_equity),
        "monthlyPaymentNotToEquityGoodloan": _minus(total_payment, goodloan_equity),
        "homeValueIncrease": (
            _minus(f("homeMarketValue"), purchase_price)
            if purchase_price and purchase_price > 0
            else None
        ),
        "irrrlCashAtClosingNetOfCosts": net_at_closing,
        "irrrlFirstYearImpact": _plus(
            _times(c("paymentReduction"), 12), net_at_closing
        ),
        "deferredPaymentPerMonth": _times(c("twoDeferredPayments"), 0.5),
        "installmentMonthlyPayment": max(installment) if installment else None,
        "autoLoanTotalMonthlyPayment": sum(auto) if auto else 0.0,
    }
    merged = {**fin, **calc, **figures}
    for share, key in SHARE_OF_PAYMENT.items():
        part = _num(merged, key)
        figures[share] = (
            part / total_payment * 100 if part is not None and total_payment else None
        )
    return figures


# --------------------------------------------------------------------------
# The display dict.
# --------------------------------------------------------------------------


# Printed as "a - b" beside a and b: the difference of the rounded terms.
DIFFERENCES = {
    "interestSavingsWithGoodLoan": (
        "totalInterestToBePaid",
        "interestWithGoodLoanSavingsApplied",
    ),
    "lifetimeInterestSaved": (
        "totalInterestToBePaid",
        "interestWithGoodLoanSavingsApplied",
    ),
    "mortgageInterestSavedWithGoodLoan": (
        "totalInterestToBePaidOnHighestMortgage",
        "interestWithGoodLoanSavingsApplied",
    ),
    "yearlyTaxBenefitDifference": (
        "potentialTaxBenefitsStartingFirstYear",
        "currentYearlyTaxBenefit",
    ),
    # The deductible interest: the tax benefit less the property taxes in it.
    "currentYearlyTaxBenefitInterest": ("currentYearlyTaxBenefit", "propertyTaxes"),
    "potentialTaxBenefitInterest": (
        "potentialTaxBenefitsStartingFirstYear",
        "propertyTaxes",
    ),
    "monthlyHomeEquityIncrease": (
        "monthlyHomeEquityGoodloanWithSavings",
        "monthlyHomeEquityCurrently",
    ),
    "monthlyPaymentNotToEquityCurrently": (
        "totalMonthlyPayment",
        "monthlyHomeEquityCurrently",
    ),
    "monthlyPaymentNotToEquityGoodloan": (
        "totalMonthlyPayment",
        "monthlyHomeEquityGoodloanWithSavings",
    ),
    "irrrlCashAtClosingNetOfCosts": (
        "cashBenefitDeferredPayment5Escrows",
        "estimatedClosingCost",
    ),
    "newLoanAmountIncrease": ("newLoanAmountGoodLoan", "mortgageHighestBalance"),
    "newTotalPaymentReduction": ("totalMonthlyPayment", "newTotalMonthlyPayment"),
    "totalMonthlyPaymentChange": ("newTotalMonthlyPayment", "totalMonthlyPayment"),
    "mortgagePaymentChange": ("newMortgagePaymentGoodLoan", "totalMortgagePayment"),
    "housingPaymentChange": ("newMortgagePaymentGoodLoan", "currentHousingPayment"),
    "principalPortionGoodloan": (
        "monthlyHomeEquityGoodloanWithSavings",
        "totalMonthlySavingsWithTaxes",
    ),
    "irrrlOtherDebtPaymentChange": (
        "irrrlPaymentStillOwed",
        "planNonMortgagePayment",
    ),
    "firstMonthInterestChange": (
        "firstMonthInterestPaymentGoodloan",
        "firstMonthInterestPaymentCurrent",
    ),
    "firstMonthPrincipalChange": (
        "firstMonthPrincipalPaymentGoodloan",
        "firstMonthPrincipalPaymentCurrent",
    ),
}
# Printed as "a + b" beside a and b: the sum of the rounded terms.
SUMS = {
    "equityBuiltWithGoodLoan": (
        "monthlyHomeEquityGoodloanNoSavings",
        "totalMonthlySavingsWithTaxes",
    ),
    "totalPaidCurrentPlan": ("totalCurrentBalance", "totalInterestToBePaid"),
    "totalPaidWithGoodLoan": (
        "newLoanAmountGoodLoan",
        "interestWithGoodLoanSavingsApplied",
    ),
    "acceleratedMonthlyPayment": (
        "newPaymentGoodLoanNoEscrow",
        "totalMonthlySavingsWithTaxes",
    ),
    "planPayoffBalance": ("planNonMortgageBalance", "totalMortgageBalance"),
    "cashOutPlusMortgageBalance": ("totalAvailableCashOut", "mortgageOverallBalance"),
}


# The "sooner / saved" figures a page hides when they are not a gain.
SAVINGS_FIGURES = (
    "termReductionWithSavingsAppliedToRemainingTerm",
    "termReductionWithSavingsAppliedTo30Years",
    "interestSavingsWithGoodLoan",
    "lifetimeInterestSaved",
    "mortgageInterestSavedWithGoodLoan",
    "interestSavedWithExtraPayment",
    "totalMonthlySavingsWithTaxes",
    "paymentReduction",
    "newTotalPaymentReduction",
    "yearlyTaxBenefitDifference",
    "monthlyTaxSavings",
    "monthlyHomeEquityIncrease",
    "yearlyHomeEquityIncrease",
    "yearlyEquityBuiltIncrease",
    "irrrlFirstYearImpact",
    "irrrlCashAtClosingNetOfCosts",
    "wealthCreatedMonthlyIRRRL",
    "irrrlMortgagePaymentChange",
    "firstYearFinancialImpactIrrrl",
    "effectiveRateReduction",
)


def _is_positive(value):
    return (
        not isinstance(value, bool) and isinstance(value, (int, Decimal)) and value > 0
    )


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def compact_sum(a, b):
    """compact(a + b), written so "$219K + $729K = $948K" adds up.

    When both terms and the total print in thousands, the total is the sum of
    the printed thousands; otherwise it is compact(a + b).
    """
    if not _all(a, b) or "" in (a, b):
        return None
    total = a + b
    if all(1_000 <= abs(v) < 1_000_000 for v in (a, b, total)):
        thousands = sum(int(_quantize(Decimal(v) / 1_000, 0)) for v in (a, b))
        if abs(thousands) < 1_000:
            return f"{'-' if thousands < 0 else ''}${abs(thousands):,}K"
    return compact(total)


def irrrl_equation(display):
    """The IRRRL sheet's payment equation, adding up after rounding.

        today - new mortgage + debt payments eliminated = payment reduction

    The reduction is the headline everywhere (paymentReduction, rounded), so
    the rounding gap goes to the eliminated-payments line, the one figure
    printed nowhere else -- ssp_figures.build_savings_equation's approach.
    """
    today, new, eliminated, reduction = (
        display.get(key)
        for key in (
            "currentHousingPayment",
            "newMortgagePaymentGoodLoan",
            "irrrlPaymentEliminated",
            "paymentReduction",
        )
    )
    if not all(_is_int(v) for v in (today, new, reduction)):
        return None
    eliminated = eliminated if _is_int(eliminated) else 0
    eliminated += reduction - (today - new + eliminated)
    return {
        "today": today,
        "new": new,
        "eliminated": eliminated,
        "reduction": reduction,
        "reduction_abs": abs(reduction),
    }


def build_display(calculated_data):
    """The ``display`` dict for one result. See the module docstring."""
    calc = (calculated_data or {}).get("calculatedData") or {}
    fin = (calculated_data or {}).get("financialData") or {}
    raw = {**fin, **calc}
    display = {key: display_value(key, value) for key, value in raw.items()}
    d = display.get

    money_keys = [
        key
        for key, value in display.items()
        if isinstance(value, int)
        and not isinstance(value, bool)
        and key not in WHOLE_KEYS
        and key not in MONTH_KEYS
    ]
    display["compact"] = {key: compact(display[key]) for key in money_keys}
    display["years"] = years_ = {key: years(raw.get(key)) for key in MONTH_KEYS}

    # Printed beside their terms: built from the rounded terms so they add up.
    derived = {
        # "11 years sooner": current years less GoodLoan years, as printed.
        "termReductionWithSavingsAppliedToRemainingTerm": _minus(
            years_["remainingTermCurrentMortgage"],
            years_["termGoodLoanSavingsApplied"],
        ),
        "termChangeWithGoodLoanYears": _minus(
            years_["termGoodLoanSavingsApplied"],
            years_["remainingTermCurrentMortgage"],
        ),
        "newTermChangeYears": _minus(
            years_["newTermWithGoodloan"], years_["remainingTermCurrentMortgage"]
        ),
        "yearlyHomeEquityCurrently": _times(d("monthlyHomeEquityCurrently"), 12),
        "yearlyHomeEquityGoodloan": _times(
            d("monthlyHomeEquityGoodloanWithSavings"), 12
        ),
        "yearlyTotalMonthlyPayment": _times(d("totalMonthlyPayment"), 12),
        "yearlyMonthlySavings": _times(d("totalMonthlySavingsWithTaxes"), 12),
        "effectiveRateReduction": _minus(
            d("currentBlendedRate"), d("effectiveRateWithGoodLoanRaw")
        ),
        "irrrlRateDrop": _minus(d("irrrlCurrentRate"), d("newRateGoodLoan")),
        "rateChangeFromCurrent": _minus(d("newRateGoodLoan"), d("mortgageCurrentRate")),
        "consumerDebtPaymentToday": _minus(
            _minus(d("totalMonthlyPayment"), d("totalMortgagePayment")),
            d("untickedDebtPayment") or 0,
        ),
        "newTermChangeMonths": _minus(
            d("newTermWithGoodloan"), d("remainingTermCurrentMortgage")
        ),
        "savingsOver6Months": _times(d("totalMonthlySavingsWithTaxes"), 6),
        "savingsOver24Months": _times(d("totalMonthlySavingsWithTaxes"), 24),
        "savingsOver60Months": _times(d("totalMonthlySavingsWithTaxes"), 60),
        "savingsInvestedSNP30yMultiple": (
            whole(
                Decimal(d("savingsInvestedSNP30y")) / d("totalMonthlySavingsWithTaxes")
            )
            if _all(d("savingsInvestedSNP30y")) and d("totalMonthlySavingsWithTaxes")
            else None
        ),
        "consumerDebtBalance": sum(
            d(key) or 0
            for key in ("revolvingDebt", "installmentDebt", "autoLoanTotalBalance")
        ),
        "amortizationTotalMonths": _plus(
            _plus(d("firstThirdDurationMonths"), d("secondThirdDurationMonths")),
            d("finalThirdDurationMonths"),
        ),
        "homeValueBalanceAndEquity": _plus(
            d("mortgageOverallBalance"), d("totalAvailableEquity")
        ),
    }
    for name, (a, b) in DIFFERENCES.items():
        derived[name] = _minus(d(a), d(b))
    for name, (a, b) in SUMS.items():
        derived[name] = _plus(d(a), d(b))
    if derived["yearlyTaxBenefitDifference"] is not None:
        derived["yearlyTaxBenefitDifference"] = max(
            derived["yearlyTaxBenefitDifference"], 0
        )  # the engine floors it at 0 too
    derived["yearlyHomeEquityIncrease"] = _minus(
        derived["yearlyHomeEquityGoodloan"], derived["yearlyHomeEquityCurrently"]
    )
    derived["yearlyEquityBuiltWithGoodLoan"] = _times(
        derived["equityBuiltWithGoodLoan"], 12
    )
    derived["irrrlFirstYearImpact"] = _plus(
        _times(d("paymentReduction"), 12), derived["irrrlCashAtClosingNetOfCosts"]
    )
    derived["newLoanOverPlanPayoff"] = _minus(
        d("newLoanAmountGoodLoan"), derived["planPayoffBalance"]
    )
    derived["yearlyEquityBuiltIncrease"] = _minus(
        derived["yearlyEquityBuiltWithGoodLoan"], derived["yearlyHomeEquityCurrently"]
    )
    derived["consumerDebtPaymentChange"] = _minus(
        derived["consumerDebtPaymentToday"], d("leftoverPayment")
    )
    balance, total = d("mortgageOverallBalance"), derived["homeValueBalanceAndEquity"]
    derived["homeValueBalanceShare"] = (
        share_geometry(Decimal(balance) * 100 / total)
        if _all(balance) and total
        else None
    )
    for share in list(SHARE_OF_PAYMENT) + ["homeValueBalanceShare"]:
        value = derived.get(share, d(share))
        derived[share + "Rest"] = None if value in (None, "") else 100 - value
    derived["homeValueEquityShare"] = derived.pop("homeValueBalanceShareRest")
    # Shares as printed ("71", "<1"); the keys above stay numeric for geometry.
    display["share_text"] = {
        key: share_label(value)
        for key, value in {**display, **derived}.items()
        if key.endswith(("Share", "ShareRest"))
    }

    for key, value in derived.items():
        # A raw key keeps its own rounding when a term it is built from is
        # missing (the engine's 0 fallback for the term reduction).
        if value is not None or key not in display:
            display[key] = value
    for key in SUMS:
        display["compact"][key] = compact_sum(
            display.get(SUMS[key][0]), display.get(SUMS[key][1])
        )
    for key in derived:
        if key not in display["compact"] and _is_int(display[key]):
            display["compact"][key] = compact(display[key])
    display["abs"] = {
        key: abs(value) for key, value in display.items() if _is_int(value)
    }
    for key in ("irrrlPaidOff", "irrrlStillOwed"):
        display[key] = [
            {
                k: money(v) if k in ("amount_applied", "payment", "balance") else v
                for k, v in row.items()
            }
            for row in (raw.get(key) or [])
            if isinstance(row, dict)
        ]
    display["irrrlEquation"] = irrrl_equation(display)
    # An IRRRL quote: the engine sets the mortgage-only change for level 2 only.
    display["isIrrrl"] = raw.get("irrrlMortgagePaymentChange") is not None

    # The effective rate the pages print, with its "%".
    effective = d("effectiveRateWithGoodLoanRaw")
    display["effectiveRateWithGoodLoan"] = (
        f"{effective}%" if effective is not None else "N/A"
    )
    # Product rule (2026-10-22): a "sooner / saved" figure that is zero or
    # negative is not printed -- the line, sentence or tile goes. Templates
    # wrap each in {% if calculated_data.display.show.<key> %}.
    display["show"] = {key: _is_positive(display.get(key)) for key in SAVINGS_FIGURES}
    # A blank prints blank, as floatformat printed it -- never "None".
    for mapping in (display, display["compact"], display["abs"], years_):
        for key, value in mapping.items():
            if value is None:
                mapping[key] = ""
    display["raw"] = raw
    return display


def effective_rate_label(fraction):
    """The page's effective-rate string, "6.125%", or "N/A"."""
    text = rate(fraction)
    return "N/A" if text is None else f"{text}%"


def with_display(calculated_data):
    """``calculated_data`` with its display dict built in place, for a result
    assembled outside views._finish_financial_result (tests, ad hoc contexts)."""
    calculated_data["display"] = build_display(calculated_data)
    return calculated_data


# The soft pull's hooked TOTAL rows (data-figure name -> display key).
SOFT_PULL_FIGURES = {
    "non_mortgage_balance": "nonMortgageBalance",
    "non_mortgage_payment": "totalNonMortgagePayment",
    "current_total_balance": "totalCurrentBalance",
    "current_total_payment": "totalMonthlyPayment",
}


def soft_pull_figures(display):
    """The soft pull's live totals and DTI, as printed: "7,007", "35.0"."""
    printed = {}
    for name, key in SOFT_PULL_FIGURES.items():
        value = display.get(key)
        printed[name] = f"{value:,}" if _is_int(value) else ""
    dti = display.get("debtToIncome")
    printed["dti_before"] = "" if dti in (None, "") else str(dti)
    return printed


def json_display(display):
    """``display`` made JSON-safe, for an API that ships it beside the raw keys.

    The internal quote endpoint returns this under the key "display" so the
    webapp and CRM print the same rounded terms as the pages (sums and
    differences built from rounded terms included) instead of rounding raw
    keys themselves. Decimals (rates, percents) become strings ("6.750");
    the unrounded "raw" mirror is left out -- the raw keys are already in
    calculatedData.
    """

    def safe(value):
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, dict):
            return {k: safe(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [safe(v) for v in value]
        return value

    return {k: safe(v) for k, v in (display or {}).items() if k != "raw"}
