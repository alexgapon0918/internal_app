import itertools
import logging
import math
from typing import Union, Tuple, Dict, Any, Optional
from decimal import Decimal
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import F
from django.db.models.functions import Abs

from . import figures
from .date_formats import (
    date_digits,
    parse_date,
    parse_purchase_date,
    parse_year_month,
)
from .loan_limits import conforming_loan_limit
from .models import (
    CPIData,
    BaseRate,
    ClientBaseRateOverride,
    FinancialMetrics,
    FhaCalculation,
    PropertyEntry,
    SoftPullEntry,
)


MONTHS_IN_YEAR = 12
DEFAULT_CREDIT_CARD_RATE = 22
DEFAULT_CREDIT_CARD_PAYMENT_PERCENTAGE = 3
DEFAULT_MIN_PAYMENT = 25
DEFAULT_ANNUAL_CAR_RATE = 6
DEFAULT_ANNUAL_OTHER_DEBT_RATE = 10
DEFAULT_HELOC_RATE = 9
DEFAULT_LOAN_TERM = 360
# A balance at or below half a cent is paid off: it rounds to $0.00. Float error
# leaves up to ~6e-5 dollars after the final scheduled payment (measured over
# rates 0.01%-30%, $1k-$2.5M, 5-40 year terms), and treating that as owed added
# a phantom extra month -- a 361-month payoff on a 360-month loan.
AMORTIZATION_BALANCE_EPSILON = 0.005
MAX_MORTGAGE_DEDUCTION = 750000
TAX_SAVINGS_RATE = 0.24
DEFAULT_MONTHLY_PROPERTY_INSURANCE = 125
# NOT a pricing default (Salvador, 2026-10-19): a product with no base_rates
# row, or a client with no product level, has NO base rate and its quote is
# unavailable ("No base rate for product X"). This figure only keeps the
# engine's arithmetic running on such a file; every offer figure built on it is
# blanked before anything shows (to_dict), exactly like an unknown home value.
DEFAULT_BASE_RATE = 0.0675
BASE_RATE_STAND_IN = DEFAULT_BASE_RATE
CLOSING_COST_ADJUSTMENT_IRRRL = 1.025
CLOSING_COST_ADJUSTMENT_CASH_OUT = 1.04
# The fixed home-equity loan (level 4) finances 6% closing costs on the payoff.
CLOSING_COST_ADJUSTMENT_HOME_EQUITY = 1.06
# FHA upfront MIP, financed on top of the base loan. Mirrors
# pipeline/common/fha/constants.py UFMIP_RATE; the identity
# base_loan_amount * (1 + FHA_UFMIP_RATE) == new_offered_loan_amount holds for
# all 17,126 fha_calculations rows in production.
FHA_UFMIP_RATE = 0.0175

# EXSTNGIMPL-293. The VA funding fee, financed on top of the payoff total --
# the same shape as FHA's UFMIP above, and for the same reason: the fee is not
# a closing cost and is allowed on top of the base loan.
#
# It is NOT inside CLOSING_COST_ADJUSTMENT_* today, so adding it on top is a
# new charge appearing in the quote, not a second copy of one already there.
# When 293 shipped, the books' legal page still said the figures assumed a fee
# waiver. EXSTNGIMPL-390 brought that disclosure in line with this code: it now
# says the fee IS included in the loan amount, APR and payment unless the
# borrower is recorded as exempt (va_funding_fee_waived), and that it was
# waived when they are (partials/print_legal_tila_va_funding_fee.html; the flag
# is built in utils/pdf_utils.prepare_book_context).
# EXSTNGIMPL-384, from the VA's own chart (va.gov, effective 2023-04-07) via
# George. 293 shipped a flat 3.4% for cash-out, which is on neither row of it.
VA_FUNDING_FEE_CASHOUT_FIRST_USE = 0.0215
VA_FUNDING_FEE_CASHOUT_SUBSEQUENT = 0.033
# George's rule for an unknown: charge the higher. Quoting 2.15% to a veteran
# who turns out to be a repeat user understates their loan, their payment and
# their APR, and the correction lands after they have seen the offer.
VA_FUNDING_FEE_CASHOUT_DEFAULT = VA_FUNDING_FEE_CASHOUT_SUBSEQUENT
VA_FUNDING_FEE_IRRRL = 0.005
# Sentinel for FHA_DERIVE_LOAN_AMOUNT_USER_IDS meaning "every FHA client".
FHA_DERIVE_FOR_ALL = "__all__"
# Default rollout list, overridden by settings.FHA_DERIVE_LOAN_AMOUNT_USER_IDS.
# The default lives HERE and not only in settings.py because local_settings.py
# was a standalone copy of the settings module rather than an overlay (deleted
# in ISA-16, but untracked copies may survive on laptops): a setting
# added to one and not the other silently changes behaviour between them, and a
# browser run under local_settings showed the old frozen figures while every
# test was green.
FHA_DERIVE_DEFAULT_USER_IDS = (356150,)
# financial_status.home_market_value_source when a human typed the value.
MANUAL_SOURCE = "manual"
CREDIT_APR_DISPLAY = 20.0
CAR_APR_DISPLAY = 7.0
INSTALLMENT_APR_DISPLAY = 10.0

# CALC-09 / due-diligence "NULL -> 0" (Salvador, 2026-10-19): "blanks render
# Unavailable and never crash". The view builders turn every NULL column into 0
# before the engine runs, so a client with no home value was quoted a $0 loan
# with the whole debt as "leftover" (a $900 card showed a $10,296/mo leftover
# payment), and a client with no FICO was priced at the worst tier (+1.00%).
#
# A home value or a FICO of 0 is never a real figure, and the pipeline writes
# -1 for a home value it could not determine (home_value.py), so <= 0 means
# "we do not know". The engine still runs end to end on a safe stand-in (no
# LTV cap on unknown collateral, no FICO surcharge on an unknown score) so
# nothing downstream divides by zero or crashes; the offer figures are then
# blanked to None at the presentation boundary (to_dict). None is what the
# pages already treat as "no figure": benefit_state() renders it as unknown,
# floatformat as blank, the cached savings as NULL.
#
# Keyed by the financialData / userData name; the value is the word a person
# sees in "Unavailable: missing ...".
QUOTE_INPUT_LABELS = {
    "homeMarketValue": "Home value",
    "fico": "FICO score",
    "baseRate": "Base rate",
    "mortgageTermLength": "Mortgage term",
    "newTermWithGoodloan": "GoodLoan term",
}

# A client with no usable FICO is priced at this score and flagged "assumed"
# (Salvador, 2026-10-19), not made unavailable. Mirrors fico_sync.ASSUMED_FICO.
ASSUMED_FICO = 620
FICO_MIN_SCORE, FICO_MAX_SCORE = 300, 850

# The extra monthly payment the "pay a little more" figures assume, on top of
# the reinvested savings (interestSavedWithExtraPayment).
PRESENTATION_EXTRA_PAYMENT = 300

# Every calculatedData figure that describes the GoodLoan OFFER. All of them
# rest on the loan size (home value through the LTV cap) or the rate (home
# value through LTV pricing, FICO through the tier), so one missing input makes
# the whole offer unavailable. Current-state figures (what the client owes and
# pays today) depend on neither and are left alone.
QUOTE_OFFER_KEYS = (
    "personalizedGoodloanRate",
    "newLoanAmountGoodLoan",
    "leftoverBalance",
    "estimatedClosingCost",
    "vaFundingFee",
    "newRateGoodLoan",
    "newPaymentGoodLoanNoEscrow",
    "newTotalPaymentGoodLoan",
    "newMortgagePaymentGoodLoan",
    "totalLiabilityPayment",
    "leftoverPayment",
    "paymentReduction",
    "monthlyTaxSavingsWithGoodloan",
    "monthlyTaxSavings",
    "totalMonthlySavingsWithTaxes",
    "fhaNewOfferedLoan",
    "firstMonthInterestPaymentGoodloan",
    "firstMonthPrincipalPaymentGoodloan",
    "interestWithGoodLoanSavingsApplied",
    "termGoodLoanSavingsApplied",
    "effectiveRateWithGoodLoan",
    "termReductionWithSavingsAppliedToRemainingTerm",
    "termReductionWithSavingsAppliedTo30Years",
    "monthlyHomeEquityGoodloanWithSavings",
    "monthlyHomeEquityGoodloanNoSavings",
    "wealthCreatedMonthlyIRRRL",
    "yearlyNetWorthContribution",
    "termScenarioMaxTermReduction",
    "oneDollarSavesDays",
    "eachDayReductionSavesInInterest",
    "soOneDollarYouPutIntoLoanPayment",
    "potentialTaxBenefitsStartingFirstYear",
    "yearlyTaxBenefitDifference",
    "totalAvailableCashOut",
    "additionalCashAvailable",
    "cashOutBasisValue",
    "estimatedAPR",
    "futureBalanceWithGoodloanTerm",
    "savingsInvestedSNP10y",
    "savingsInvestedSNP15y",
    "savingsInvestedSNP20y",
    "savingsInvestedSNP30y",
    "savingsInvestedHYSA5years",
    "savingsInvestedMidTerm10years",
    "savingsInvestedLongTerm20years",
    "balanceAfterFirstThird",
    "balanceAfterSecondThird",
    "balanceAfterFinalThird",
    "extraCashWithScenario2",
    "termWithScenario2",
    "savingsWithScenario2",
    "termWithSavingsPlus500",
    "interestSavedWithExtraPayment",
    "termWithSavingsPlus1000",
    "termWithSavingsPlus1500",
    "totalMonthlyPaymentsEliminated",
    "goodloanDebtToIncome",
)

# Current-state figures built on the home value alone.
HOME_VALUE_KEYS = ("totalAvailableEquity", "equityThroughOwnership")

# Figures built on the FICO alone.
FICO_KEYS = ("ficoScoreSkyrocket",)


def is_known_positive(value) -> bool:
    """True for a usable positive number; False for NULL, 0, -1, '' or junk.

    The view builders hand the engine 0 for NULL, and the pipeline writes -1
    for "could not determine", so neither may be read as a measured figure.
    """
    try:
        return value is not None and value != "" and float(value) > 0
    except (TypeError, ValueError):
        return False


class QuoteUnavailable(Exception):
    """A printed offer was requested for a client whose quote is unavailable.

    Raised by the book/letter builders instead of letting a blank figure reach
    arithmetic (a 500) or a client-facing page (a letter with blank amounts).
    sales_app.middleware.QuoteUnavailableMiddleware turns it into a page that
    tells the rep which input to add.
    """

    def __init__(self, user_id, reasons):
        self.user_id = user_id
        self.reasons = list(reasons or [])
        super().__init__(
            f"GoodLoan plan unavailable for client {user_id}: missing "
            + ", ".join(self.reasons)
        )


def raise_if_quote_unavailable(calculated_data, user_id=None):
    """Raise QuoteUnavailable when the engine reported a missing quote input."""
    calculated = (calculated_data or {}).get("calculatedData") or {}
    if calculated.get("quoteAvailable") is False:
        raise QuoteUnavailable(user_id, calculated.get("quoteUnavailableReasons"))


def quote_unavailable_reasons(home_value, fico, quoted_rate=None) -> list:
    """The inputs a quote needs and does not have, as financialData keys.

    Empty means the offer can be priced. A rep-entered quoted rate replaces
    the FICO tier entirely, so it waives the FICO requirement; nothing waives
    the home value, which also sizes the loan and the cash available.
    """
    missing = []
    if not is_known_positive(home_value):
        missing.append("homeMarketValue")
    if not is_known_positive(fico) and not is_known_positive(quoted_rate):
        missing.append("fico")
    return missing

# EXSTNGIMPL-315: from January 2026 the vendor writes -1 into
# financial_status.mortgage_current_rate to mean "rate not available", and the
# ingest stores it verbatim. Where the rate is unknown we assume the client
# borrowed at the prevailing rate of their loan's era.
UNKNOWN_RATE_SENTINEL = -1
UNKNOWN_RATE_FALLBACK_LOW_ERA = 2.25
UNKNOWN_RATE_FALLBACK_DEFAULT = 5.75
# EXSTNGIMPL-160: the sentinel is not the only unusable rate. Latest row per
# user on prod, 2026-09-17: 335 clients stored at 0, 26 between 0 and 1, one
# NULL. No mortgage in this book was written below 1%, and the surviving
# fraction-class values (0.13 .. 0.99, nine of them at 0.78) all sit under it.
MIN_PLAUSIBLE_MORTGAGE_RATE = 1.0
# EXSTNGIMPL-160 follow-up: how far above the client's actual monthly payment
# the principal-and-interest implied by original_loan_amount may sit before we
# stop believing the amount.
#
# A stored payment runs a median 1.38x the true P&I and 1.85x at the 90th
# percentile (measured over 20,000 clients with a trustworthy rate on
# 2026-09-17), i.e. P&I is normally 0.5-0.7x the payment and at most about
# 1.0x where no escrow is collected. 2x is therefore already well beyond what
# a real loan reaches, while leaving headroom no genuine record needs.
#
# It is set here rather than looser because the client whose payment is ALSO
# inflated is the hard case: 328647 carried a $5,000,000 business lien against
# a $14,115 payment, a ratio of only 2.3. A 3x threshold -- enough to catch
# every decimal shift -- would have waved that one through. Every one of the
# 156 corrected amounts lands at 1.3x or below, so nothing real is at risk.
LOAN_AMOUNT_PAYMENT_MULTIPLE = 2.0
# EXSTNGIMPL-160 part A: how far apart the title and credit loan dates must sit
# before we stop believing they describe the same mortgage.
#
# original_loan_date is title data (when the loan was RECORDED) and carries a
# real day. va_loan_date is credit data (when it was ORIGINATED) and carries no
# day at all -- 100% of the raw vendor values are the 1st. So the two can never
# agree to the day, and on prod 2026-09-18 they did so for just 375 of 89,462.
#
# Gap distribution across those 89,462: 65.04% within a month, 19.07% one to
# two months, then 6.13% / 1.70% / 1.73% out to two years and 6.33% beyond.
# 84.1% is inside two months -- one loan, recorded a few weeks after it was
# written -- and after that the tail is flat, with no natural boundary.
#
# 24 months is therefore a choice about where we are willing to act, not a
# feature of the data, and it is set at the only cohort whose answer was
# validated: the 5,668 clients more than two years apart. The 8,550 between two
# months and two years are left alone, because a gap that small moves the
# remaining term by at most two years out of thirty and nothing tells us which
# side is right.
LOAN_DATE_DISAGREEMENT_MONTHS = 24
# How close the two projected balances must be before the client's actual
# balance is treated as unable to choose between them. A scheduled-amortization
# projection is only ever approximate -- extra payments, recasts and escrow all
# move the real figure -- so a margin thinner than this is noise, not a verdict.
LOAN_DATE_BALANCE_TIE_FRACTION = 0.02
# Inclusive YYYYMM bounds of the low-rate era (April 2020 - February 2022).
LOW_RATE_ERA_FIRST_MONTH = "202004"
LOW_RATE_ERA_LAST_MONTH = "202202"

logger = logging.getLogger(__name__)

from .insurance_model import modeled_insurance
from .title_second_mortgage import in_mortgage_total, replace_modeled_debt
from .client_types import (
    dscr_combined_mortgage_balance,
    dscr_combined_mortgage_payment,
    enrich_financial_data_for_dscr,
    DEFAULT_MAX_LTV,
    FHA_CASHOUT_MAX_LTV,
    fha_cashout_ltv_cap_enabled,
    is_dscr_level,
    is_fha_level,
    is_home_equity_level,
    max_ltv_cap_for_level,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_VA_CASHOUT,
)
from .utils.debt_sanity import gate_financial_data_payments

from sales_app.rate_sheets import llpa as rate_sheet_llpa

LEVEL_MAPPING = {
    1: "cashout",
    2: "irrrl",
    3: "fha",
    4: "heloc",
    5: "dscr",
    6: "conventional",
    7: "purchase",
    8: "cashout_general",
}


def format_loan_date(original_loan_date):
    """A stored loan date as YYYY-MM-DD, or the raw value if it is unreadable.

    Shares ``_loan_origination_month``'s tolerance of the float-style
    ``'20210415.0'`` tail an earlier import left on 17,085 rows: the display
    path only handled bare eight-digit values, so those rows rendered raw under
    "Recording Date". Anything still unreadable is returned untouched rather
    than blanked -- an unexpected shape is a data defect worth seeing.

    Also used by views.py to restore the column after the NULL->0 coercion,
    which is why it lives here rather than inline (EXSTNGIMPL-69).
    """
    if original_loan_date is None:
        return None
    digits = date_digits(original_loan_date)
    if digits is None:
        return original_loan_date
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


def _loan_origination_month(original_loan_date):
    """Return YYYYMM for a stored loan date, or None if it is not usable.

    ``original_loan_date`` is a CharField and arrives in three shapes: eight
    digits, a float-style ``'20210415.0'`` tail from an earlier import, and the
    integer ``0`` that ``combined_data_list`` substitutes for every NULL before
    the engine sees it.
    """
    digits = date_digits(original_loan_date)
    return digits[:6] if digits else None


def _loan_date_month_index(loan_date):
    """A stored loan date as a running month number, or None if unusable.

    Comparing the two loan dates has to happen at month precision, because the
    credit-side date has no day to compare. Shares
    ``_loan_origination_month``'s tolerance of the float-style tail and of the
    integer 0 that ``combined_data_list`` substitutes for every NULL.
    """
    month = _loan_origination_month(loan_date)
    if month is None:
        return None
    return int(month[:4]) * 12 + int(month[4:6])


def loan_dates_disagree(title_loan_date, credit_loan_date):
    """Are these two dates too far apart to be the same mortgage?

    ``title_loan_date`` (``original_loan_date``) is when the loan was recorded;
    ``credit_loan_date`` (``va_loan_date``) is when it was originated. They
    routinely differ by a few weeks, and the credit side never carries a day,
    so neither the day nor a small gap is evidence of anything.

    Returns True only past ``LOAN_DATE_DISAGREEMENT_MONTHS``, and only when
    both dates are actually readable. A missing or unreadable date is not a
    disagreement: two thirds of the book carries no credit date at all, and
    silence must not read as conflict.
    """
    title_month = _loan_date_month_index(title_loan_date)
    credit_month = _loan_date_month_index(credit_loan_date)
    if title_month is None or credit_month is None:
        return False
    return abs(title_month - credit_month) > LOAN_DATE_DISAGREEMENT_MONTHS


def projected_loan_balance(principal, annual_rate_pct, term_months, months_elapsed):
    """What a loan would still owe after ``months_elapsed`` scheduled payments.

    Returns None whenever the inputs cannot support a projection, rather than a
    plausible-looking number built on a missing rate or amount.
    """
    try:
        amount = float(principal or 0)
        rate = float(annual_rate_pct or 0)
        periods = int(term_months or 0)
        elapsed = int(months_elapsed)
    except (TypeError, ValueError):
        return None

    if amount <= 0 or rate <= 0 or periods <= 0 or elapsed < 0:
        return None
    if elapsed >= periods:
        return 0.0

    monthly_rate = rate / 100 / 12
    try:
        grown_term = (1 + monthly_rate) ** periods
        grown_elapsed = (1 + monthly_rate) ** elapsed
        return amount * (grown_term - grown_elapsed) / (grown_term - 1)
    except (ZeroDivisionError, OverflowError, ValueError):
        return None


def loan_date_supported_by_balance(
    title_loan_date,
    credit_loan_date,
    loan_amount,
    annual_rate_pct,
    term_months,
    current_balance,
):
    """Which start date better predicts the balance the client actually owes?

    Neither date can adjudicate the other -- they come from different vendors
    and each is self-consistent. The balance can, because **neither source
    supplied it**: run the loan forward from each candidate start and keep
    whichever projection lands closer to what is really owed.

    Returns ``"title"``, ``"credit"``, ``"tie"``, or None when the question
    cannot be asked at all. A balance above the original amount is impossible
    and disqualifies both projections, not one -- it means the amount they rest
    on is wrong. That is 1,031 of the 5,668 disagreeing clients; a further
    1,579 carry no amount or no rate.

    This is evidence, not proof: it models *scheduled* amortization against a
    reported balance. It is used only to withhold a correction, never to invent
    a date.
    """
    try:
        balance = float(current_balance or 0)
        amount = float(loan_amount or 0)
    except (TypeError, ValueError):
        return None

    if balance <= 0 or amount <= 0 or balance > amount:
        return None

    title_elapsed = date_difference_in_months(title_loan_date)
    credit_elapsed = date_difference_in_months(credit_loan_date)
    if title_elapsed is None or credit_elapsed is None:
        return None

    title_projection = projected_loan_balance(
        amount, annual_rate_pct, term_months, title_elapsed
    )
    credit_projection = projected_loan_balance(
        amount, annual_rate_pct, term_months, credit_elapsed
    )
    if title_projection is None or credit_projection is None:
        return None

    title_error = abs(title_projection - balance)
    credit_error = abs(credit_projection - balance)
    if abs(title_error - credit_error) < balance * LOAN_DATE_BALANCE_TIE_FRACTION:
        return "tie"
    return "title" if title_error < credit_error else "credit"


def resolve_effective_loan_date(
    title_loan_date,
    credit_loan_date,
    loan_amount,
    annual_rate_pct,
    term_months,
    current_balance,
):
    """Which loan date the calculations should use, and whether to flag it.

    Returns ``(effective_date, verdict)`` where verdict is one of:

    ``"agree"``
        The two dates describe one loan, or there is only one of them. The
        title date is returned untouched, keeping its real day. 84% of clients
        holding both dates, and everyone holding only one.
    ``"corrected"``
        They genuinely disagree and the client's balance backs the credit date,
        or cannot separate the two. George Kartozia's rule applies and the
        credit date is returned.
    ``"review"``
        They genuinely disagree and either the balance backs the *title* date,
        or there is no way to test it. The date on file is left alone and a
        human is asked. jane's rule: correct where we can verify, flag
        otherwise.

    Nothing here ever blocks a quote, and nothing invents a date. A correction
    adopts the credit date exactly as stored -- on the 1st, because credit data
    carries no day. Borrowing the title date's day would be fabrication: past
    ``LOAN_DATE_DISAGREEMENT_MONTHS`` these are two different loans, so that day
    belongs to another event entirely.
    """
    if not loan_dates_disagree(title_loan_date, credit_loan_date):
        return title_loan_date, "agree"

    supported = loan_date_supported_by_balance(
        title_loan_date,
        credit_loan_date,
        loan_amount,
        annual_rate_pct,
        term_months,
        current_balance,
    )
    if supported in ("credit", "tie"):
        return credit_loan_date, "corrected"
    return title_loan_date, "review"


def loan_amount_supported_by_payment(
    loan_amount, monthly_payment, annual_rate_pct, term_months
):
    """Could this client's payment actually service this loan amount?

    The engine prefers a *synthesised* current mortgage payment, computed from
    ``original_loan_amount``, over the payment on file. That is the right call
    when the amount is real and the wrong one when it is not: a bad amount
    produces a fictional payment, and the quoted saving is the gap between that
    fiction and our offer.

    Two classes found in prod on 2026-09-17, 164 clients: a decimal shift
    (4,645,850 stored for 464,585) and a business lien recorded against the
    home, where the face value is a recorded maximum rather than a
    disbursement. Both are invisible to any range check on the amount alone --
    the second is a real figure from the public record. What exposes both is
    the client's own payment.

    Returns False only when we can actually judge and the answer is no.
    Anything we cannot evaluate -- no payment, no usable rate -- returns True,
    because absence of evidence is not evidence of a bad amount, and the cost
    of a false rejection is discarding good data.
    """
    try:
        amount = float(loan_amount or 0)
    except (TypeError, ValueError):
        return False  # an amount we cannot even read is not one we can use

    if amount <= 0:
        return False

    # These two are the yardstick, not the subject. If either is unreadable we
    # simply have no test, which is not a verdict against the amount.
    try:
        payment = float(monthly_payment or 0)
    except (TypeError, ValueError):
        payment = 0.0
    try:
        rate = float(annual_rate_pct or 0)
    except (TypeError, ValueError):
        rate = 0.0

    if payment <= 0 or rate <= 0:
        return True  # nothing to test it against

    try:
        periods = int(term_months)
    except (TypeError, ValueError):
        periods = DEFAULT_LOAN_TERM
    if periods <= 0:
        periods = DEFAULT_LOAN_TERM

    monthly_rate = rate / 100 / 12
    try:
        implied = amount * monthly_rate / (1 - (1 + monthly_rate) ** -periods)
    except (ZeroDivisionError, OverflowError, ValueError):
        return True

    return implied <= payment * LOAN_AMOUNT_PAYMENT_MULTIPLE


def resolve_unknown_mortgage_rate(rate, original_loan_date):
    """Substitute an era-appropriate rate for any rate we cannot believe.

    A rate is unbelievable when it is NULL, the -1 "not available" sentinel, or
    anything below ``MIN_PLAUSIBLE_MORTGAGE_RATE``. All three mean the same
    thing -- we do not know what this client pays -- and all three do the same
    damage downstream, because a 0 does not read as "unknown" to the
    calculations: it reads as "this client pays no mortgage interest", which
    wipes out their *current* interest deduction and inflates the savings we
    quote them.

    Returns 2.25 for loans originated April 2020 - February 2022 inclusive and
    5.75 otherwise, which includes loans whose origination date is missing or
    unreadable (3,653 of the 8,043 -1 rows as of 2026-08-13).

    A rate too *high* to believe is deliberately still returned untouched:
    there are none in the book today, and erring high understates savings
    rather than overstating them. Non-numeric input is also passed through, as
    it always was.
    """
    if rate is not None:
        try:
            if float(rate) >= MIN_PLAUSIBLE_MORTGAGE_RATE:
                return rate
        except (TypeError, ValueError):
            return rate

    month = _loan_origination_month(original_loan_date)
    if month is not None and LOW_RATE_ERA_FIRST_MONTH <= month <= LOW_RATE_ERA_LAST_MONTH:
        return UNKNOWN_RATE_FALLBACK_LOW_ERA
    return UNKNOWN_RATE_FALLBACK_DEFAULT


def _to_float_or_none(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def estimated_annual_income(debt_to_income, current_total_payment):
    """Annual income backed out of the bureau's debt-to-income ratio.

    The bureau's DTI (a percent, e.g. 35) is today's debt payments over
    income, and its debt payments are ALL the client's debts. So the payment
    it is divided into must be the all-debts total -- ticked accounts and
    unticked ones alike (Salvador, 2026-10-21: "the unticked is left over debt
    to be included in the DTI"). None when either input is missing or zero.
    """
    dti = _to_float_or_none(debt_to_income)
    total_pmt = _to_float_or_none(current_total_payment)
    if dti is None or dti == 0 or total_pmt is None or total_pmt == 0:
        return None
    return total_pmt * 100.0 / dti * 12.0


def new_debt_to_income(annual_income, new_total_payment):
    """DTI after the GoodLoan, as a percent.

    new_total_payment is everything still paid monthly after closing: the new
    loan's payment plus every debt it does not pay off -- what it was too
    small to absorb and the accounts the rep left unticked. None when the
    income or the payment is unknown.
    """
    income = _to_float_or_none(annual_income)
    total_new_pmt = _to_float_or_none(new_total_payment)
    if income is None or income == 0 or total_new_pmt is None:
        return None
    monthly_income = income / 12.0
    if monthly_income == 0:
        return None
    return total_new_pmt / monthly_income * 100.0


def _safe_div(num, denom):
    """Return num / denom or None if denom is 0/None or inputs invalid."""
    num_f = _to_float_or_none(num)
    denom_f = _to_float_or_none(denom)

    if num_f is None or denom_f in (None, 0.0):
        return None

    return num_f / denom_f


def get_base_rate(level: Union[int, None]) -> Optional[float]:
    """The product's base rate for a client level, or None when there is none.

    None for a level that is missing or unmapped, or a product with no
    base_rates row. This used to log and return DEFAULT_BASE_RATE (6.75%), so
    a whole product could be priced on a rate nobody set (HELOC, until 0053).
    Salvador, 2026-10-19: no rate is invented. The engine reports the quote
    unavailable with base_rate_missing_reason() instead, and a rep's
    per-client base rate or a quoted rate still prices the file.
    """
    if level is None:
        logging.warning("Client level is None: no base rate.")
        return None

    level_str = LEVEL_MAPPING.get(level)
    if not level_str:
        logging.error("Invalid client level %r: no base rate.", level)
        return None

    try:
        base_rate_entry = BaseRate.objects.get(client_type=level_str)
    except BaseRate.DoesNotExist:
        logging.error("No base_rates row for %r: quote unavailable.", level_str)
        return None
    rate = _to_float_or_none(base_rate_entry.base_rate)
    return rate if rate is not None and rate > 0 else None


# The product names on the client page's loan-type pill (user_action_buttons).
PRODUCT_LABELS = {
    "cashout": "VA Cash-Out",
    "irrrl": "IRRRL",
    "fha": "FHA",
    "heloc": "HELOC",
    "dscr": "DSCR",
    "conventional": "Conventional",
    "purchase": "Purchase",
    "cashout_general": "Cash-Out",
}


def base_rate_product_label(level: Union[int, None]) -> str:
    """The product name a rep reads for a level, e.g. "HELOC"."""
    level_str = LEVEL_MAPPING.get(level) if level is not None else None
    if not level_str:
        return ""
    return PRODUCT_LABELS.get(level_str, level_str)


def base_rate_missing_reason(level: Union[int, None]) -> str:
    """Why a client has no base rate, as the blocker list words it."""
    if level is None or not LEVEL_MAPPING.get(level):
        return "No product level on file"
    return f"No base rate for product {base_rate_product_label(level)}"


def get_base_rate_override(user_id) -> Optional[float]:
    """This client's own base rate as a fraction, or None to use the product's.

    See ClientBaseRateOverride. Read inside a savepoint and fails open: deploy
    never runs migrate, so this can ship before its table exists, and every
    client page prices through here. A missing table must cost the override,
    not the page -- and must not poison a surrounding transaction.
    """
    if user_id is None:
        return None
    try:
        with transaction.atomic(using=ClientBaseRateOverride.objects.db):
            rate = (
                ClientBaseRateOverride.objects.filter(user_id=user_id)
                .values_list("base_rate", flat=True)
                .first()
            )
    except DatabaseError:
        logging.exception("Could not read the base rate override for user %s", user_id)
        return None
    return None if rate is None else float(rate)


def get_client_base_rate(user_id, level: Union[int, None]) -> Optional[float]:
    """The base rate one client prices at: their own if a rep set one, else
    their product's. None when neither exists (see get_base_rate)."""
    override = get_base_rate_override(user_id)
    return override if override is not None else get_base_rate(level)


def find_credit_card_interest_30_years(
    current_balance: Union[float, Decimal],
    annual_rate: int = DEFAULT_CREDIT_CARD_RATE,
    monthly_percentage_of_payment: int = DEFAULT_CREDIT_CARD_PAYMENT_PERCENTAGE,
) -> float:
    """
    Calculate the total interest paid over 30 years for a credit card balance.

    Parameters
    ----------
    current_balance : Union[float, Decimal] - The current balance of the credit card.
    annual_rate : int, optional - The annual interest rate (default is 22%).
    monthly_percentage_of_payment : int, optional
        The monthly payment as a percentage of the balance (default is 3%).

    Returns
    -------
    float - The total interest paid over 30 years.
    """
    monthly_rate = convert_annual_to_monthly_rate(annual_rate)
    month = 0
    interest_to_be_paid_overall = 0
    principal_balance = float(current_balance)

    while principal_balance > 0:
        interest_part = principal_balance * monthly_rate
        interest_to_be_paid_overall += interest_part
        monthly_payment = max(
            principal_balance * monthly_percentage_of_payment / 100, DEFAULT_MIN_PAYMENT
        )
        principal_part = monthly_payment - interest_part
        principal_balance -= principal_part
        month += 1
        if (
            month == 36
        ):  # Assuming client's habits and balances remain the same for the next years
            break

    try:
        average_monthly_interest_payment = interest_to_be_paid_overall / month
    except ZeroDivisionError:
        average_monthly_interest_payment = 0

    interest_over_30_years = average_monthly_interest_payment * 360

    return interest_over_30_years


def find_mortgage_interest_over_the_term(
    balance: Union[float, Decimal], annual_rate: Union[float, Decimal], term_months: int
) -> float:
    """
    Calculate the total mortgage interest over the term of the loan.

    Parameters
    ----------
    balance : Union[float, Decimal] - The balance of the mortgage.
    annual_rate : Union[float, Decimal] - The annual mortgage interest rate.
    term_months : int - The term of the mortgage in months.

    Returns
    -------
    float - The total mortgage interest paid over the term.
    """
    balance = float(balance or 0)
    annual_rate = float(annual_rate or 0)
    # Coerce term to a safe int: a NULL/blank mortgage_term_length (the 285222
    # dataset has no MTG_TERM) must not crash the dashboard calc on `None <= 0`
    # or `** -None`. Falls through to the <= 0 guard below.
    try:
        term_months = int(term_months) if term_months not in (None, "") else 0
    except (TypeError, ValueError):
        term_months = 0

    if term_months <= 0 or balance <= 0:
        logger.warning(
            f"Invalid parameters: balance={balance}, term_months={term_months}"
        )
        return 0.0
    monthly_rate = convert_annual_to_monthly_rate(annual_rate)
    if monthly_rate <= 0:
        logger.warning(
            f"Non-positive monthly rate: monthly_rate={monthly_rate}, annual_rate={annual_rate}"
        )
        return 0.0

    interest_to_be_paid_overall = 0
    principal_balance = float(balance)
    monthly_payment = (
        principal_balance * monthly_rate / (1 - (1 + monthly_rate) ** -term_months)
    )

    for _ in range(term_months):
        interest_part = principal_balance * monthly_rate
        interest_to_be_paid_overall += interest_part
        principal_part = monthly_payment - interest_part
        principal_balance = max(principal_balance - principal_part, 0)

    return interest_to_be_paid_overall


def split_revolving(
    revolving: Union[float, Decimal, None],
    bankcard: Union[float, Decimal, None],
) -> Tuple[float, float]:
    """Split the revolving aggregate into (credit-card, HELOC) portions.

    The revolving aggregate includes bankcards + HELOC + other revolving. The
    bankcard trade balance is the real credit-card debt, so
    ``HELOC ~= revolving - bankcard``.

    Conservative / known-only rule: only treat part of revolving as HELOC when
    the bankcard balance is known (> 0). When bankcard is NULL/0/missing we
    cannot distinguish cards from HELOC, so the full revolving balance is
    treated as credit card (status quo, no rate change).

    Interest-only: the returned amounts are for pricing interest. Callers must
    NOT use them to modify balance fields.
    """
    revolving = max(float(revolving or 0), 0.0)
    bankcard = float(bankcard or 0)
    if bankcard > 0:
        card_balance = min(bankcard, revolving)
        heloc_balance = max(revolving - bankcard, 0.0)
    else:
        card_balance = revolving
        heloc_balance = 0.0
    return card_balance, heloc_balance


def peel_heloc_from_revolving(
    revolving: Union[float, Decimal, None],
    revolving_payment: Union[float, Decimal, None],
    bankcard: Union[float, Decimal, None],
    heloc_balance: Union[float, Decimal, None],
    heloc_payment: Union[float, Decimal, None],
) -> Tuple[float, float, float, float]:
    """Take a rep-stated HELOC back out of the bureau revolving aggregate.

    REV16 (revolving) and REV24 (its payment) already carry any HELOC line, so
    a HELOC a rep states -- Edit Profile or a soft-pull HELOC row -- is counted
    twice unless it leaves revolving. How much of revolving is NOT cards comes
    from split_revolving (revolving - bankcard), and no more than that is ever
    moved: card debt stays card debt, and with no bankcard figure nothing moves
    (split_revolving's known-only rule).

    The payment moves in step with the balance. With a stated HELOC payment,
    the share that sat in revolving is payment x moved / heloc_balance; with
    none, it is REV24's pro-rata share, payment x moved / revolving. Either way
    it is capped at REV24, which is all there is to take it from.

    Returns (revolving, revolving_payment, moved_balance, moved_payment).
    """
    revolving = max(float(revolving or 0), 0.0)
    revolving_payment = max(float(revolving_payment or 0), 0.0)
    heloc_balance = max(float(heloc_balance or 0), 0.0)
    _, heloc_in_revolving = split_revolving(revolving, bankcard)
    moved = min(heloc_balance, heloc_in_revolving)
    if moved <= 0:
        return revolving, revolving_payment, 0.0, 0.0
    if heloc_payment is None:
        moved_payment = revolving_payment * moved / revolving
    else:
        moved_payment = float(heloc_payment) * moved / heloc_balance
    moved_payment = min(max(moved_payment, 0.0), revolving_payment)
    return (
        revolving - moved,
        revolving_payment - moved_payment,
        moved,
        moved_payment,
    )


# Home equity recovered from all_balances (see recovered_home_equity). Below this
# the residual is rounding and stray trades, not a lien.
HELOC_RECOVERY_MIN = 10000.0
# Monthly payment as a share of balance. 0.88% is the modeled HELOC payment the
# vendor totals carry (prescreen validation P-03); soft-pulled HELOCs run a
# median 0.87%. 3% is the card payment ratio the prescreen backtest observed.
HELOC_PAYMENT_RATE = 0.0088
CARD_PAYMENT_RATE = 0.03


def recovered_home_equity(all_balances, mortgage_overall, revolving, installment, auto):
    """The bureau's home-equity balance (EQUITY08), recovered from all_balances.

    EQUITY08 is not stored by name, but the pipeline folds it into
    all_balances = MTG08 + REV16 + INSTAL16 + AUTO08 + EQUITY08. On the
    2026-02-04 prod snapshot the residual equals the vendor EQUITY08 exactly on
    all 19,708 overlapping rows where it is over $1k.

    Only meaningful for a bureau-loaded row: a soft-pull save rebuilds
    all_balances from rows that also hold student loans and second mortgages.
    Callers gate on that (bureau_home_equity).

    Returns None when all_balances is unknown, 0.0 when the residual is too small
    to be a lien.
    """
    if all_balances is None:
        return None
    residual = float(all_balances) - sum(
        float(x or 0) for x in (mortgage_overall, revolving, installment, auto)
    )
    return residual if residual > HELOC_RECOVERY_MIN else 0.0


def bureau_home_equity(user_id, all_balances, mortgage_overall, revolving, installment, auto):
    """recovered_home_equity, where it can be trusted; None everywhere else.

    Off with settings.HELOC_RECOVER_FROM_ALL_BALANCES = False. Skipped for any
    client with soft-pull rows, whose all_balances is no longer the bureau's.
    """
    if not getattr(settings, "HELOC_RECOVER_FROM_ALL_BALANCES", True):
        return None
    equity = recovered_home_equity(all_balances, mortgage_overall, revolving, installment, auto)
    if not equity:
        return None
    if SoftPullEntry.objects.filter(user_id=user_id).exists():
        return None
    return equity


def peel_heloc_by_payment(
    revolving: Union[float, Decimal, None],
    revolving_payment: Union[float, Decimal, None],
    heloc_balance: Union[float, Decimal, None],
) -> Tuple[float, float, float, float]:
    """Take a bureau HELOC out of revolving when no card balance is on file.

    The companion of peel_heloc_from_revolving for rows without bankcard_balance.
    A balance bigger than revolving cannot be inside it (a closed-end home-equity
    loan), so nothing moves. Otherwise the HELOC moves out, but revolving never
    drops below the card debt the remaining payment supports: REV24 less the
    HELOC's 0.88%, at 3% of balance. That floor is what keeps a card-heavy REV16
    from being emptied on the strength of an EQUITY08 that sits elsewhere.

    Returns (revolving, revolving_payment, moved_balance, moved_payment).
    """
    revolving = max(float(revolving or 0), 0.0)
    revolving_payment = max(float(revolving_payment or 0), 0.0)
    heloc_balance = max(float(heloc_balance or 0), 0.0)
    if heloc_balance <= 0 or heloc_balance > revolving:
        return revolving, revolving_payment, 0.0, 0.0
    payment_left = max(0.0, revolving_payment - HELOC_PAYMENT_RATE * heloc_balance)
    card_floor = min(revolving, payment_left / CARD_PAYMENT_RATE)
    remaining = max(revolving - heloc_balance, card_floor)
    moved = revolving - remaining
    if moved <= 0:
        return revolving, revolving_payment, 0.0, 0.0
    moved_payment = min(revolving_payment, HELOC_PAYMENT_RATE * moved)
    return remaining, revolving_payment - moved_payment, moved, moved_payment


def peel_bureau_heloc(
    revolving: Union[float, Decimal, None],
    revolving_payment: Union[float, Decimal, None],
    bankcard: Union[float, Decimal, None],
    heloc_balance: Union[float, Decimal, None],
    heloc_payment: Union[float, Decimal, None],
) -> Tuple[float, float, float, float]:
    """Take the bureau HELOC (recovered from all_balances) out of revolving.

    A balance bigger than revolving is a closed-end loan and cannot be inside
    it, so nothing moves. Otherwise, with the card balance on file (BC16), the
    HELOC leaves up to the non-card part of revolving, exactly as a rep-stated
    one does (peel_heloc_from_revolving): card debt is measured, so it is never
    touched. Without it, the payment bounds the move (peel_heloc_by_payment).

    On the 276020 bureau file, 4,872 rows carry a HELOC over $10k and a card
    balance. The payment peel left revolving below the measured card debt on
    23.2% of them; the card peel on 0.6%, the rows whose BC16 already exceeds
    REV16. Dropping the closed-end rule moved non-card revolving that is not a
    HELOC: the share of rows left paying like card debt fell 64.5% -> 53.8%.

    Returns (revolving, revolving_payment, moved_balance, moved_payment).
    """
    revolving_f = max(float(revolving or 0), 0.0)
    if max(float(heloc_balance or 0), 0.0) > revolving_f:
        return revolving_f, max(float(revolving_payment or 0), 0.0), 0.0, 0.0
    if float(bankcard or 0) > 0:
        return peel_heloc_from_revolving(
            revolving, revolving_payment, bankcard, heloc_balance, heloc_payment
        )
    return peel_heloc_by_payment(revolving, revolving_payment, heloc_balance)


# A title-recorded HELOC is only read into revolving when revolving is big
# enough to hold a line worth separating.
TITLE_HELOC_MIN = 10000.0
# A mortgage-total gap up to twice the title's line is that line (draws past it,
# line increases); beyond, another loan is in the total and nothing is split.
# Soft-pull backtest: real lines ran to 1.6x the line, false ones from 2.7x.
TITLE_HELOC_MAX_GAP_RATIO = 2.0


def heloc_in_revolving_by_payment(
    revolving: Union[float, Decimal, None],
    revolving_payment: Union[float, Decimal, None],
    heloc_line: Union[float, Decimal, None],
    bankcard: Union[float, Decimal, None] = None,
) -> float:
    """How much of revolving is a HELOC the title records but the bureau doesn't.

    A credit union or bank line often reports to the bureau as revolving, not as
    home equity, so REV16 carries it at card weight while the HELOC fields stay
    empty. The payment tells them apart: cards pay about 3% of balance a month,
    a HELOC line about 0.88%. Two equations, two unknowns:

        cards + heloc                  = REV16
        cards x 3% + heloc x 0.88%     = REV24

    so heloc = (3% x REV16 - REV24) / (3% - 0.88%). A revolving payment at or
    above the card rate leaves no room for a line, and the answer is 0.

    Capped at the line the title records (a draw can't exceed it), at revolving
    itself, and, when the card balance is on file, so revolving never drops
    below the measured cards. Returns the HELOC balance, 0.0 when none.
    """
    revolving = max(float(revolving or 0), 0.0)
    payment = max(float(revolving_payment or 0), 0.0)
    line = max(float(heloc_line or 0), 0.0)
    if line <= 0 or revolving < TITLE_HELOC_MIN or payment <= 0:
        return 0.0
    heloc = (CARD_PAYMENT_RATE * revolving - payment) / (CARD_PAYMENT_RATE - HELOC_PAYMENT_RATE)
    cap = min(line, revolving)
    if float(bankcard or 0) > 0:
        cap = min(cap, max(revolving - float(bankcard), 0.0))
    heloc = min(max(heloc, 0.0), cap)
    return heloc if heloc >= TITLE_HELOC_MIN else 0.0


def title_heloc_in_revolving(user_id, heloc_line, revolving, revolving_payment, bankcard=None):
    """heloc_in_revolving_by_payment, where it can be trusted; None everywhere else.

    Off with settings.HELOC_SPLIT_FROM_TITLE = False. Skipped for any client with
    soft-pull rows: their revolving is itemized, and Pre-Fi files home-equity
    lines as their own rows, so there is nothing hidden in it to find.
    """
    if not heloc_line or not getattr(settings, "HELOC_SPLIT_FROM_TITLE", True):
        return None
    heloc = heloc_in_revolving_by_payment(revolving, revolving_payment, heloc_line, bankcard)
    if not heloc:
        return None
    if SoftPullEntry.objects.filter(user_id=user_id).exists():
        return None
    return heloc


def heloc_in_mortgage_total(
    mortgage_overall,
    mortgage_highest,
    mortgage_payment,
    mortgage_highest_payment,
    heloc_line,
) -> Tuple[float, float]:
    """How much of the bureau's mortgage total is a HELOC the title records.

    Some bureaus fold a drawn credit line into the mortgage trades, so
    mortgageOverallBalance (the SUM) carries it while mortgageHighestBalance
    (the MAX) is the first alone. The gap between them, capped at the recorded
    line, is the HELOC, unless it is over TITLE_HELOC_MAX_GAP_RATIO times the
    line: then another loan is in the total too, and nothing is split. Its payment is the matching share of the payment gap
    when the highest payment is on file, else 0.88% of the balance.

    Returns (balance, payment), (0.0, 0.0) when none.
    """
    overall = float(mortgage_overall or 0)
    highest = float(mortgage_highest or 0)
    line = max(float(heloc_line or 0), 0.0)
    gap = overall - highest
    if line <= 0 or highest <= 0 or gap <= TITLE_HELOC_MIN or gap > line * TITLE_HELOC_MAX_GAP_RATIO:
        return 0.0, 0.0
    balance = min(gap, line)
    payment_total = max(float(mortgage_payment or 0), 0.0)
    highest_payment = float(mortgage_highest_payment or 0)
    payment_gap = payment_total - highest_payment
    if highest_payment > 0 and payment_gap > 0:
        payment = payment_gap * balance / gap
    else:
        payment = HELOC_PAYMENT_RATE * balance
    return balance, min(payment, payment_total)


def title_heloc_in_mortgage(heloc_line, financial_data):
    """heloc_in_mortgage_total, where it can be trusted; None everywhere else.

    `heloc_line` is what the title's open second liens were recorded for
    (views._title_inputs: title_junior_line): no second lien on the title,
    no split. Title first: the gap alone never makes a second lien.

    Off with settings.HELOC_SPLIT_FROM_TITLE = False. Skipped for DSCR, whose
    mortgage total is a portfolio (the gap is the doors), and when a second
    mortgage is on file: the gap is likely that lien, already counted.

    Soft-pull mortgage rows do not skip it. Legacy and portal pulls file every
    lien as a mortgage row, and on the soft-pull population 6 of 6 such rows
    with a title line carry it the same way (SUM over MAX = the old file's
    EQUITY08). A soft-pull HELOC row wins anyway (resolve_heloc_totals).
    """
    if not heloc_line or not getattr(settings, "HELOC_SPLIT_FROM_TITLE", True):
        return None
    if is_dscr_level(financial_data.get("level")):
        return None
    if float(financial_data.get("secondMortgageBalance") or 0) > 0:
        return None
    balance, payment = heloc_in_mortgage_total(
        financial_data.get("mortgageOverallBalance"),
        financial_data.get("mortgageHighestBalance"),
        financial_data.get("mortgageMonthlyPayment"),
        financial_data.get("mortgageHighestPayment"),
        heloc_line,
    )
    return (balance, payment) if balance else None


# A typed HELOC leaves the mortgage total only when the gap is within this share
# of it. Backtest: gaps of 0.25-2.05x the line were another property's mortgage.
TYPED_HELOC_GAP_MATCH = 0.15


def stated_lien_in_mortgage_total(
    mortgage_overall,
    mortgage_highest,
    mortgage_payment,
    balance,
    payment,
):
    """How much of a stated junior lien the bureau's mortgage total already holds.

    A second mortgage or HELOC typed on Edit Profile is often a mortgage trade
    on the credit file too: mortgageOverallBalance (the SUM) carries it while
    mortgageHighestBalance (the MAX) is the first alone. The gap between them,
    up to the stated balance, is that lien and leaves the total; adding both
    counts it twice. Its payment leaves in step: the stated payment's share,
    capped at the mortgage payment.

    Returns (balance moved, payment moved), (0.0, 0.0) when none.
    """
    highest = float(mortgage_highest or 0)
    gap = float(mortgage_overall or 0) - highest
    balance = max(float(balance or 0), 0.0)
    if highest <= 0 or gap <= 0 or balance <= 0:
        return 0.0, 0.0
    moved = min(gap, balance)
    moved_payment = max(float(payment or 0), 0.0) * moved / balance
    return moved, min(moved_payment, max(float(mortgage_payment or 0), 0.0))


def _less(financial_data, key, amount):
    """Take `amount` off a financial_data figure that is on file, never below 0."""
    if amount > 0 and financial_data.get(key) not in (None, ""):
        financial_data[key] = max(float(financial_data[key] or 0) - amount, 0.0)


def title_second_mortgage_replacing_debt(
    user_id,
    second,
    financial_data,
    bankcard=None,
    mortgage_secondary_number=None,
    heloc_source=None,
):
    """replace_modeled_debt for a title second mortgage, where it applies; else None.

    `second` is title_second_mortgage.title_second_mortgage() for the client's
    record (views._title_inputs). Skipped when:

    * settings.SECOND_MORTGAGE_FROM_TITLE is False;
    * the file already carries a second mortgage -- a balance, or a bureau
      count of second liens, whose balance then sits in the mortgage total;
    * the bureau's mortgage total already holds it (in_mortgage_total);
    * the client has soft-pull rows: Pre-Fi files a second mortgage as its own
      row, so the debt is already itemized and nothing is hidden in it.

    A HELOC balance the engine derived from the bureau's totals (heloc_source
    "all_balances" or "nmh") is replaced first: it is likely this very lien.
    A measured one (a rep's, a soft pull's) or one the title's own credit line
    explains ("title") is a different loan and stays.
    """
    if second is None or not getattr(settings, "SECOND_MORTGAGE_FROM_TITLE", True):
        return None
    if heloc_source == "title_mortgage":
        # The title's second lien was already found inside the mortgage total.
        return None
    if float(financial_data.get("secondMortgageBalance") or 0) > 0:
        return None
    try:
        if int(mortgage_secondary_number or 0) > 0:
            return None
    except (TypeError, ValueError):
        pass
    if in_mortgage_total(
        second.balance,
        financial_data.get("mortgageOverallBalance"),
        financial_data.get("mortgageHighestBalance"),
    ):
        return None
    if SoftPullEntry.objects.filter(user_id=user_id).exists():
        return None
    derived = heloc_source in ("all_balances", "nmh")
    return replace_modeled_debt(
        second.balance,
        second.payment,
        installment_debt_excluding_student(financial_data),
        max(
            float(financial_data.get("installmentTotalMonthlyPayment") or 0),
            float(financial_data.get("installmentEstimatedMonthlyPayment") or 0),
        ),
        financial_data.get("revolvingDebt"),
        financial_data.get("revolvingDebtMonthlyPayment"),
        bankcard,
        derived_heloc=derived and financial_data.get("helocBalance"),
        derived_heloc_payment=derived and financial_data.get("helocMonthlyPayment"),
    )


def find_heloc_interest_over_30_years(
    heloc_balance: Union[float, Decimal, None],
) -> float:
    """Total interest on a HELOC / home-equity balance over 30 years at 9%.

    Priced like a home-secured loan (DEFAULT_HELOC_RATE), not the 22% credit
    card rate. Returns 0.0 for a 0/None balance.
    """
    balance = float(heloc_balance or 0)
    if balance <= 0:
        return 0.0
    return find_mortgage_interest_over_the_term(
        balance, DEFAULT_HELOC_RATE, DEFAULT_LOAN_TERM
    )


def find_total_interest_paid(
    mortgage_balance: Union[float, Decimal, None],
    mortgage_rate: Union[float, Decimal, None],
    mortgage_term: Union[int, float, Decimal, None],
    car_balance: Union[float, Decimal, None],
    car_payment: Union[float, Decimal, None],
    other_debt_balance: Union[float, Decimal, None],
    other_debt_payment: Union[float, Decimal, None],
    credit_card_interest: Union[float, Decimal, None],
    heloc_interest: Union[float, Decimal, None] = 0,
    second_mortgage_balance: Union[float, Decimal, None] = 0,
    second_mortgage_rate: Union[float, Decimal, None] = 0,
    second_mortgage_term: Union[int, float, Decimal, None] = 0,
) -> float:
    """
    Calculate the total interest paid on all debts.

    Parameters
    ----------
    mortgage_balance : Union[float, Decimal, None] The balance of the mortgage.
    mortgage_rate : Union[float, Decimal, None] The mortgage interest rate.
    mortgage_term : Union[int, float, Decimal, None] The term of the mortgage in years.
    car_balance : Union[float, Decimal, None] The balance of the car loan.
    car_payment : Union[float, Decimal, None] The monthly payment for the car loan.
    other_debt_balance : Union[float, Decimal, None] The balance of other debts.
    other_debt_payment : Union[float, Decimal, None] The monthly payment for other debts.
    credit_card_interest : Union[float, Decimal, None] The interest on credit card debt.
    heloc_interest : Union[float, Decimal, None] The interest on the HELOC / home-equity portion of revolving debt (default 0).

    Returns
    -------
    float
        The total interest paid on all debts.
    """
    mortgage_balance = float(mortgage_balance or 0)
    mortgage_rate = float(mortgage_rate or 0)
    mortgage_term = int(mortgage_term or 0)
    car_balance = float(car_balance or 0)
    car_payment = float(car_payment or 0)
    other_debt_balance = float(other_debt_balance or 0)
    other_debt_payment = float(other_debt_payment or 0)
    credit_card_interest = float(credit_card_interest or 0)
    heloc_interest = float(heloc_interest or 0)
    second_mortgage_balance = float(second_mortgage_balance or 0)
    second_mortgage_rate = float(second_mortgage_rate or 0)
    second_mortgage_term = int(second_mortgage_term or 0)

    mortgage_interest = find_mortgage_interest_over_the_term(
        mortgage_balance, mortgage_rate, mortgage_term
    )

    second_mortgage_interest = find_mortgage_interest_over_the_term(
        second_mortgage_balance, second_mortgage_rate, second_mortgage_term
    )

    car_interest = calculate_remaining_interest(
        car_balance, car_payment, DEFAULT_ANNUAL_CAR_RATE
    )

    other_debt_interest = calculate_remaining_interest(
        other_debt_balance, other_debt_payment, DEFAULT_ANNUAL_OTHER_DEBT_RATE
    )

    return (
        mortgage_interest
        + second_mortgage_interest
        + car_interest
        + other_debt_interest
        + credit_card_interest
        + heloc_interest
    )


def months_ago(original_loan_date: Union[str, datetime]) -> int:
    """
    Calculate the number of months ago from the current date to the original loan date.

    Parameters
    ----------
    original_loan_date : Union[str, datetime]
        The original loan date in 'YYYYMMDD' format or a datetime object.

    Returns
    -------
    int -  The number of months ago from the current date to the original loan date.
    """
    # Handle empty or None original_loan_date
    if not original_loan_date or original_loan_date == '' or original_loan_date == 'None':
        logger.warning("Original loan date is empty or None, cannot calculate months ago")
        return None
        
    loan_date = parse_date(original_loan_date)
    if loan_date is None:
        logger.warning(f"Invalid original_loan_date: '{original_loan_date}'")
        return None
    loan_year, loan_month, loan_day = loan_date.year, loan_date.month, loan_date.day

    # Get the current date
    current_date = datetime.now()
    current_year = current_date.year
    current_month = current_date.month
    current_day = current_date.day

    # Calculate total months
    year_diff = current_year - loan_year
    month_diff = current_month - loan_month
    total_months = year_diff * 12 + month_diff

    # Adjust for day of the month
    if current_day < loan_day:
        total_months -= 1

    return total_months


def calculate_age_when_debt_paid(
    birth_month: str,
    original_loan_date: Union[str, datetime],
    mortgage_term: DEFAULT_LOAN_TERM,
) -> int:
    """
    Calculate the age when the debt is paid off.

    Parameters
    ----------
    birth_month : str - The birth month in 'YYYYMM' format.
    original_loan_date : Union[str, datetime]
        The original loan date in 'YYYYMMDD' format or a datetime object.
    mortgage_term : int - the original mortgage term (default to DEFAULT_LOAN_TERM)

    Returns
    -------
    int - The age when the debt is paid off.
    """
    # Handle empty or None birth_month
    if not birth_month or birth_month == '' or birth_month == 'None':
        logger.warning("Birth month is empty or None, cannot calculate age when debt is paid")
        return None

    parsed = parse_year_month(birth_month)
    if parsed is None:
        logger.warning(f"Invalid birth_month format '{birth_month}'")
        return None
    birth_year, birth_month_num = parsed

    # Get the current date
    current_date = datetime.now()

    # Calculate current age
    age = current_date.year - birth_year
    if current_date.month < birth_month_num:
        age -= 1

    months_passed = months_ago(original_loan_date)
    if months_passed is None:
        logger.info(
            f"Could not calculate months ago for original_loan_date: '{original_loan_date}'"
        )
        return None

    remaining_debt_term = (mortgage_term - months_passed) / 12

    # Calculate age when debt is paid off
    age_when_debt_paid = round(age + remaining_debt_term)

    return age_when_debt_paid


def total_non_mortgage(
    database_non_mortgage: Union[float, Decimal, None],
    credit_card_balance: Union[float, Decimal, None],
    installment_balance: Union[float, Decimal, None],
    auto_loan_balance: Union[float, Decimal, None],
    student_loan_balance: Union[float, Decimal, None],
) -> float:
    """
    Calculate the total non-mortgage balance.

    Parameters
    ----------
    database_non_mortgage : Union[float, Decimal, None] The non-mortgage balance from the database.
    credit_card_balance : Union[float, Decimal, None] The balance of credit card debt.
    installment_balance : Union[float, Decimal, None] The balance of installment without student debt loans.
    auto_loan_balance : Union[float, Decimal, None] The balance of auto loans.
    student_loan_balance : Union[float, Decimal, None] The balance of student loans.

    Returns
    -------
    float - The current total non-mortgage balance.
    """

    # Convert all inputs to float
    database_non_mortgage = float(database_non_mortgage if database_non_mortgage else 0)
    credit_card_balance = float(credit_card_balance if credit_card_balance else 0)
    installment_balance = float(installment_balance if installment_balance else 0)
    auto_loan_balance = float(auto_loan_balance if auto_loan_balance else 0)
    student_loan_balance = float(student_loan_balance if student_loan_balance else 0)

    # Calculate the current non-mortgage balance
    if database_non_mortgage == 0:
        current_non_mortgage = (
            credit_card_balance
            + installment_balance
            + auto_loan_balance
            # - student_loan_balance
        )

    else:
        current_non_mortgage = min(
            # database_non_mortgage - student_loan_balance,
            database_non_mortgage,
            credit_card_balance
            + installment_balance
            + auto_loan_balance
            # - student_loan_balance,
        )
    return current_non_mortgage


def installment_debt_excluding_student(financial_data: dict) -> float:
    """
    Installment balance net of student loans, in both data regimes.

    Legacy rows: installment_debt INCLUDES student loans, and
    installment_debt_wo_student_loan holds the net figure.
    Soft-pull rows: installment_debt is ALREADY net, and Save writes
    installment_debt_wo_student_loan = installment_debt (views.py:6107).

    So the wo_student column is the net figure in both regimes. It is preferred
    when positive; otherwise fall back to the subtraction, clamped at zero.

    The test is `> 0` rather than `is None` because get_user_financial_data
    normalizes None to 0 (views.py:1634-1636), so a NULL column and a genuine
    zero are indistinguishable here. Both cases yield the same answer: when
    wo_student is genuinely 0 the subtraction is also <= 0 and clamps to 0.

    The clamp is what fixes the negative subtraction (398 production rows);
    preferring wo_student is what stops the soft-pull regime clamping to zero.

    A negative wo_student (323 production rows: a legacy data-quality artifact)
    fails the `> 0` check and falls through to the subtraction, which
    recomputes the same figure the legacy formula would have produced rather
    than returning the stored negative value as-is; soft-pull rows can never
    hit this branch because their wo_student is set equal to installment_debt,
    a balance, which cannot be negative.
    """
    wo_student = float(financial_data.get("installmentDebtWoStudentDebt") or 0)
    if wo_student > 0:
        return wo_student
    return max(
        0.0,
        float(financial_data.get("installmentDebt") or 0)
        - float(financial_data.get("studentLoanBalance") or 0),
    )


def student_loan_consolidation(financial_data: dict, include: bool) -> tuple:
    """
    The student balance and payment that get rolled into the new loan.

    Returns (0.0, 0.0) when excluded, which is the default. The raw
    studentLoanBalance / studentLoanPayment in financial_data are left alone so
    the detail page keeps displaying the real figures (the Total Student Loans
    row of the finance-table in user_detail.html).
    """
    if not include:
        return 0.0, 0.0
    return (
        float(financial_data.get("studentLoanBalance") or 0),
        float(financial_data.get("studentLoanPayment") or 0),
    )


def soft_pull_heloc_totals_from_entries(
    user_id, exclude_ids=frozenset()
) -> Union[Tuple[float, float], None]:
    """
    HELOC balance/payment from SoftPullEntry rows (same source as the soft-pull page).

    exclude_ids: rows read as unticked (an other-property HELOC the plan
    leaves out, views.other_property_liens).

    Returns None when this user has no HELOC soft-pull rows so callers can fall back
    to residual derivation from FinancialStatus aggregates.
    """
    qs = SoftPullEntry.objects.filter(
        user_id=user_id, category=SoftPullEntry.Category.HELOC
    )
    if not qs.exists():
        return None
    balance = 0.0
    payment = 0.0
    for entry in qs.filter(flag_for_including=True).exclude(id__in=exclude_ids):
        balance += float(entry.balance_amount or 0)
        payment += float(entry.payment_amount or 0)
    return balance, payment


def _derive_heloc_payment_residual(financial_data: dict) -> float:
    """Payment residual after known mortgage / revolving / installment / auto buckets."""
    monthly = float(financial_data.get("monthlyPayment") or 0)
    mortgage_pmt = float(financial_data.get("mortgageMonthlyPayment") or 0)
    second_pmt = float(financial_data.get("secondMortgageMonthlyPayment") or 0)
    revolving_pmt = float(financial_data.get("revolvingDebtMonthlyPayment") or 0)
    installment_pmt = float(financial_data.get("installmentTotalMonthlyPayment") or 0)
    estimated_pmt = float(financial_data.get("installmentEstimatedMonthlyPayment") or 0)
    install_use = installment_pmt if installment_pmt > 0 else estimated_pmt
    auto_pmt = float(financial_data.get("autoLoanMaxPayment") or 0) + float(
        financial_data.get("autoLoanMaxPayment2") or 0
    )
    student_pmt = 0.0
    if financial_data.get("consolidateStudentLoans"):
        student_pmt = float(financial_data.get("studentLoanPayment") or 0)
    return max(
        0.0,
        monthly
        - mortgage_pmt
        - second_pmt
        - revolving_pmt
        - install_use
        - auto_pmt
        - student_pmt,
    )


def derive_soft_pull_heloc_totals(
    financial_data: dict,
    *,
    non_mortgage_heloc_balances_raw=None,
) -> tuple:
    """
    Recover soft-pull HELOC category totals from FinancialStatus aggregates.

    Soft-pull sync puts HELOC into non_mortgage_heloc_balances / monthly_payment
    without dedicated columns. Residual after revolving/installment/auto is HELOC.

    Prefer soft_pull_heloc_totals_from_entries() when SoftPullEntry HELOC rows exist;
    this residual path is only a fallback for clients without those rows.

    When non_mortgage_heloc_balances is NULL (unknown), returns (None, None) so
    callers can distinguish unknown from a genuine zero balance.
    """
    if non_mortgage_heloc_balances_raw is None:
        return None, None

    nmh = float(non_mortgage_heloc_balances_raw)
    revolving = float(financial_data.get("revolvingDebt") or 0)
    installment = float(financial_data.get("installmentDebt") or 0)
    auto = float(financial_data.get("autoLoanTotalBalance") or 0)
    heloc_balance = max(0.0, nmh - revolving - installment - auto)
    heloc_payment = _derive_heloc_payment_residual(financial_data)
    if heloc_balance > 0 and not heloc_payment:
        # EXSTNGIMPL-325 A11. A drawn HELOC with a $0 payment is not a free
        # HELOC, it is a payment we failed to recover: the residual ran out
        # because the known buckets already consumed monthly_payment. Say
        # unknown (None) so callers can show "payment unknown" instead of $0.
        # 25,493 live rows have a derived balance and a zero residual.
        return heloc_balance, None
    return heloc_balance, heloc_payment


def fha_loan_amount_is_derived_for(user_id) -> bool:
    """Whether this FHA client's loan amount is recomputed from current data.

    Deriving it for every FHA client at once would restate 3,638 of the 17,126
    loan amounts (3,418 down, 220 up) -- figures that already went out on those
    clients' books and mailers, for clients nobody has asked about. So the fix
    rolls out per client: 356150 (where it was reported, and the only FHA client
    in the book with a soft pull) first.

    Widen it in settings, not here. `"__all__"` enables every FHA client.
    """
    if user_id is None or user_id == "":
        return False
    allowed = getattr(
        settings, "FHA_DERIVE_LOAN_AMOUNT_USER_IDS", FHA_DERIVE_DEFAULT_USER_IDS
    )
    if allowed == FHA_DERIVE_FOR_ALL:
        return True
    try:
        return int(user_id) in {int(allowed_id) for allowed_id in allowed}
    except (TypeError, ValueError):
        return False


def property_estimated_value(user_id):
    """The vendor's estimated value for the client's primary property, or None.

    `financial_status.home_market_value` is hand-editable and, on the rows we
    can check, systematically higher than the vendor AVM -- all 19 clients with
    a Pre-Fi property record differ from it, median +$32,944. Client 356150
    carries an exact $1,000,000 (a round multiple of 100k, true of only 578 of
    229,064 rows) against a vendor value of $836,000 pulled the same week.

    Cash available is (max_ltv - ltv) x home value, so the placeholder feeds
    straight into a client-facing figure. Prefer the measured value when we
    have one. Fail-open: no value is better than a broken profile, and only the
    clients with a property record are affected at all.
    """
    if not user_id:
        return None
    try:
        value = (
            PropertyEntry.objects.filter(user_id=user_id, estimated_value__gt=0)
            .order_by("-is_primary", "-fetched_at")
            .values_list("estimated_value", flat=True)
            .first()
        )
    except Exception as exc:  # never break a profile over an AVM
        # Debug, not exception: falling back to the stored column IS the old
        # behaviour, so a lookup that cannot run is a no-op rather than an
        # incident. Logging a traceback here buried every SimpleTestCase run
        # (which forbids DB access) in stack traces for a benign fallback.
        logger.debug("property_estimated_value unavailable for %s: %s", user_id, exc)
        return None
    return float(value) if value is not None else None


def resolve_heloc_totals(financial_data: dict, user_id, **kwargs) -> tuple:
    """
    Resolve HELOC balance/payment and provenance for display and mortgage math.

    Returns (balance, payment, provenance) where provenance is one of:
    measured, derived, unknown. See resolve_heloc_totals_with_source.
    """
    return resolve_heloc_totals_with_source(financial_data, user_id, **kwargs)[:3]


def resolve_heloc_totals_with_source(
    financial_data: dict,
    user_id,
    *,
    heloc_balance_column=None,
    non_mortgage_heloc_balances_raw=None,
    heloc_payment_column=None,
    bureau_equity=None,
    title_heloc=None,
    title_heloc_mortgage=None,
    heloc_exclude_ids=frozenset(),
) -> tuple:
    """(balance, payment, provenance, source), in precedence order:

    soft_pull     a soft-pull HELOC row (measured)
    rep           the Edit Profile HELOC box (measured)
    all_balances  the bureau home-equity balance recovered from all_balances
                  (derived; bureau_equity, already gated by bureau_home_equity)
    title         a HELOC the title records, found inside revolving by its
                  payment (derived; title_heloc, gated by title_heloc_in_revolving)
    title_mortgage  a HELOC the title records, found inside the mortgage total
                  (derived; title_heloc_mortgage, the (balance, payment) of
                  title_heloc_in_mortgage), unless the nmh residual already
                  holds a HELOC outside it
    nmh           the non_mortgage_heloc_balances residual (derived)
    None          unknown

    The recovered balance beats the nmh residual: nmh is NULL on 85% of rows and,
    on 204 soft-pull-verified clients, found 2 of 61 junior liens to its 53.

    A rep-entered heloc_payment replaces the estimated payment on every path but
    a soft-pull row, which carries its own payment.
    """
    entry_heloc = soft_pull_heloc_totals_from_entries(user_id, heloc_exclude_ids)
    if entry_heloc is not None:
        return entry_heloc[0], entry_heloc[1], "measured", "soft_pull"

    if heloc_balance_column is not None:
        balance = float(heloc_balance_column)
        payment = (
            float(heloc_payment_column)
            if heloc_payment_column is not None
            else _derive_heloc_payment_residual(financial_data)
        )
        return balance, payment, "measured", "rep"

    if bureau_equity:
        payment = (
            float(heloc_payment_column)
            if heloc_payment_column is not None
            else HELOC_PAYMENT_RATE * float(bureau_equity)
        )
        return float(bureau_equity), payment, "derived", "all_balances"

    if title_heloc:
        payment = (
            float(heloc_payment_column)
            if heloc_payment_column is not None
            else HELOC_PAYMENT_RATE * float(title_heloc)
        )
        return float(title_heloc), payment, "derived", "title"

    nmh = None
    if non_mortgage_heloc_balances_raw is not None:
        nmh = derive_soft_pull_heloc_totals(
            financial_data,
            non_mortgage_heloc_balances_raw=non_mortgage_heloc_balances_raw,
        )

    # A HELOC already found outside the mortgage total accounts for the title's
    # line; moving one out of the total as well would drop that debt.
    if title_heloc_mortgage and not (nmh and nmh[0]):
        balance, payment = title_heloc_mortgage
        if heloc_payment_column is not None:
            payment = float(heloc_payment_column)
        return float(balance), float(payment), "derived", "title_mortgage"

    if nmh is None:
        return None, None, "unknown", None

    balance, payment = nmh
    if heloc_payment_column is not None:
        payment = float(heloc_payment_column)
    return balance, payment, "derived", "nmh"


def soft_pull_categories_present(user_id, categories) -> set:
    """Which of ``categories`` this client has any soft-pull row in."""
    return set(
        SoftPullEntry.objects.filter(user_id=user_id, category__in=categories)
        .values_list("category", flat=True)
        .distinct()
    )


def heloc_edit_estimate(financial_status) -> dict:
    """What the Edit Profile HELOC boxes replace, for their placeholders.

    The figures the profile would show with both boxes blank: a soft-pull HELOC
    row if there is one (it wins over the boxes), else the residual estimate.
    Also how much of revolving is not cards, which is what a typed HELOC is
    taken back out of (peel_heloc_from_revolving).
    """
    fs = financial_status
    financial_data = {
        "monthlyPayment": fs.monthly_payment,
        "mortgageMonthlyPayment": fs.mortgage_monthly_payment,
        "secondMortgageMonthlyPayment": fs.second_mortgage_monthly_payment,
        "revolvingDebt": fs.resolving_debt,
        "revolvingDebtMonthlyPayment": fs.resolving_debt_monthly_payment,
        "installmentDebt": fs.installment_debt,
        "installmentTotalMonthlyPayment": fs.installment_total_monthly_payment,
        "installmentEstimatedMonthlyPayment": fs.installment_estimated_monthly_payment,
        "autoLoanTotalBalance": fs.auto_loan_total_balance,
        "autoLoanMaxPayment": fs.auto_loan_max_payment,
        "autoLoanMaxPayment2": fs.auto_loan_max_payment_2,
        "studentLoanPayment": fs.student_loan_payment,
        "consolidateStudentLoans": fs.consolidate_student_loans,
    }
    balance, payment, provenance = resolve_heloc_totals(
        financial_data,
        fs.user_id,
        non_mortgage_heloc_balances_raw=fs.non_mortgage_heloc_balances,
        bureau_equity=bureau_home_equity(
            fs.user_id, fs.all_balances, fs.mortgage_overall_balance,
            fs.resolving_debt, fs.installment_debt, fs.auto_loan_total_balance,
        ),
    )
    if provenance == "measured":
        source = "soft_pull"
        not_cards = 0.0
    else:
        source = provenance
        itemized = SoftPullEntry.Category.REVOLVING in soft_pull_categories_present(
            fs.user_id, [SoftPullEntry.Category.REVOLVING]
        )
        not_cards = (
            0.0 if itemized
            else split_revolving(fs.resolving_debt, fs.bankcard_balance)[1]
        )
    return {
        "balance": balance,
        "payment": payment,
        "source": source,
        "revolving_not_cards": not_cards,
    }


def current_total_balance(
    non_mortgage_balance: float, mortgage_balance: Union[float, Decimal, None]
) -> float:
    """
    Calculate the current total balance by summing non-mortgage and mortgage balances.

    Parameters
    ----------
    non_mortgage_balance : float - The total non-mortgage balance.
    mortgage_balance : float - The total mortgage balance.

    Returns
    -------
    float - The current total balance.
    """
    mortgage_balance = float(mortgage_balance or 0)

    return non_mortgage_balance + mortgage_balance


def calculate_effective_monthly_rate(
    total_interest: float,
    principal: float,
    periods: int = 360,
    tolerance: float = 1e-6,
    max_iterations: int = 1000,
) -> float:
    """
    Compute the effective monthly mortgage rate of interest per period using a
    simple binary search method.

    Parameters:
    ----------
    total_interest : float - Total interest paid over the loan term.
    principal : float - Present value (loan amount).
    periods : int, optional
        Number of compounding periods (default is 360 months).
    tolerance : float, optional
        Required tolerance for the solution (default is 1e-6).
    max_iterations : int, optional
        Maximum iterations in finding the solution (default is 1000).

    Returns:
    -------
    float - The effective rate of interest per period based on a 360-month term.

    Raises:
    ------
    ValueError:
        If input values are not logically valid or if calculations would lead to division by zero.
    """

    if periods <= 0:
        return -1
    if principal <= 0:
        return -1
    if total_interest < 0:
        return -1

    if total_interest == 0:
        return 0.0

    # Calculate the payment per period
    payment_per_period = (principal + total_interest) / periods

    # Initial lower and upper bounds for the interest rate
    lower_bound = 0.0
    upper_bound = 1.0

    for _ in range(max_iterations):
        current_rate = (lower_bound + upper_bound) / 2
        if current_rate == 0:
            continue

        exp_rate_periods = (1 + current_rate) ** periods
        if abs(exp_rate_periods - 1) < tolerance:
            continue  # Avoid division by zero

        payment_guess = (
            principal * current_rate * exp_rate_periods / (exp_rate_periods - 1)
        )
        if abs(payment_guess - payment_per_period) < tolerance:
            return current_rate

        if payment_guess > payment_per_period:
            upper_bound = current_rate
        else:
            lower_bound = current_rate

    return current_rate


def total_non_mortgage_payment(
    credit_card_payment: float,
    install_payment: float,
    estimated_install_payment: float,
    car_payment_one: float,
    car_payment_two: float,
) -> float:
    """
    Calculate the total non-mortgage payment.

    Parameters:
    - credit_card_payment (float): Monthly credit card payment. Defaults 0 if None or non-positive.
    - install_payment (float): Actual installment payment. If None or less than or equal to 0,
                               the estimated installment payment will be used.
    - estimated_install_payment (float): Estimated installment payment to be used if the
                                         actual installment payment is not provided
                                         or is non-positive.
    - car_payment_one (float): Monthly payment for the first car.Defaults 0 if None or non-positive.
    - car_payment_two (float):Monthly payment for the second car.Defaults 0 if None or non-positive.

    Returns:
    - float: The total non-mortgage payment.
    """
    installment_payment = (
        install_payment
        if install_payment and install_payment > 0
        else estimated_install_payment
    )

    credit_card_payment = credit_card_payment if credit_card_payment else 0
    car_payment_one = car_payment_one if car_payment_one else 0
    car_payment_two = car_payment_two if car_payment_two else 0

    calculated_total_non_mortgage_payment = (
        credit_card_payment + installment_payment + car_payment_one + car_payment_two
    )

    return calculated_total_non_mortgage_payment


def total_monthly_payment(
    total_calc_non_mortgage_payment: float, total_mortgage_payment: float
) -> float:
    """
    Calculate the total monthly payment.

    Parameters:
    - total_calc_non_mortgage_payment (float): Total non-mortgage payment.
    - total_mortgage_payment (float): Total mortgage payment. Defaults to 0 if None or non-positive.

    Returns:
    - float: The total monthly payment.
    """
    total_mortgage_payment = (total_mortgage_payment) if total_mortgage_payment else 0
    calculated_total_monthly_payment = (
        total_calc_non_mortgage_payment + total_mortgage_payment
    )

    return calculated_total_monthly_payment


def va_funding_fee_rate(
    level, disability_exempt: bool = False, benefit_used_before=None
) -> float:
    """The VA funding fee rate for this product, as a decimal.

    EXSTNGIMPL-384 replaced 293's flat 3.4% for cash-out with the VA's chart:
    2.15% for a first use of the benefit, 3.3% for a later one. IRRRL stays
    0.5% whichever it is.

    ONLY the two VA products. Level names a product -- 1 VA cash-out,
    2 IRRRL, 3 FHA, 5 DSCR, 6 Conventional, 7 Purchase, 8 general cash-out --
    and charging a VA fee to a conventional borrower is the same mistake
    EXSTNGIMPL-339 was raised for, where an unrecognised type filed a client as
    VA cash-out and "labelled them a veteran in every printed document". A
    product that is not VA pays no VA fee, so this returns 0.0 for it.

    `disability_exempt` is the waiver -- see va_funding_fee_waived() for what
    now counts as one. `benefit_used_before` is True, False, or None for
    "nobody has recorded it", which charges the higher rate.
    """
    if disability_exempt:
        return 0.0
    if level == LEVEL_IRRRL:
        return VA_FUNDING_FEE_IRRRL
    if level == LEVEL_VA_CASHOUT:
        if benefit_used_before is False:
            return VA_FUNDING_FEE_CASHOUT_FIRST_USE
        return VA_FUNDING_FEE_CASHOUT_DEFAULT
    return 0.0


def _yes(value) -> bool:
    return str(value or "").strip().lower() == "yes"


def va_funding_fee_exempt_suggested(purchase_price, original_loan_amount) -> bool:
    """Does this purchase history look like a fee-exempt veteran?

    EXSTNGIMPL-384, Salvador: "compare the recorded mortgage to the sales
    price in the veteran's purchase history. If the mortgage is exactly the
    sales price, the veteran is very likely funding fee exempt."

    A SUGGESTION ONLY, and deliberately not wired to the fee -- his follow-up
    was explicit: "the mortgage-equals-sales-price check should suggest the
    flag for a rep to confirm, not set it automatically." A veteran who
    financed 100% because they were exempt and one who simply put nothing down
    look identical here, and waiving a fee on that guess is the same mistake
    the disability waiver already refuses to make.

    "Exactly", not the 2% window determine_possible_disability uses: this
    answers a different question and a looser rule would suggest the flag for
    anyone who rounded their down payment.
    """
    try:
        price = float(purchase_price or 0)
        loan = float(original_loan_amount or 0)
    except (TypeError, ValueError):
        return False
    return price > 0 and loan > 0 and abs(price - loan) < 0.01


def va_funding_fee_waived(disability_verified=None, funding_fee_exempt=None) -> bool:
    """Does this veteran owe no funding fee at all?

    EXSTNGIMPL-384 lists five grounds: VA disability compensation; eligible
    but drawing retirement or active-duty pay instead; a surviving spouse
    receiving DIC; a proposed or memorandum rating before closing; and active
    duty with a Purple Heart by closing.

    Only the first has a column of its own, because only it was ever recorded.
    The other four share va_funding_fee_exempt: the fee is the same in all
    five cases, so one flag answers the question the arithmetic actually asks.
    Splitting it into four is a reporting change, not a pricing one.

    Both are read as the strings a rep types, never as truthiness: a NULL and
    a 'no' are different answers and neither waives.
    """
    return _yes(disability_verified) or _yes(funding_fee_exempt)


def va_benefit_used_before(value):
    """'yes'/'no' -> True/False, anything else -> None (unknown)."""
    text = str(value or "").strip().lower()
    if text == "yes":
        return True
    if text == "no":
        return False
    return None


def va_funding_fee(
    base_loan: float, level, disability_exempt: bool = False, benefit_used_before=None
) -> float:
    """The fee in dollars, charged on the base loan.

    EXSTNGIMPL-384, George: the fee is "a percentage of the full loan amount,
    including financed closing costs, which matches how the VA describes it".
    The base loan is the mortgage balance plus the debts being paid off plus
    the financed closing costs -- i.e. the loan BEFORE this fee is added to
    it, which is what the caller passes.

    293 charged it on the payoff alone, reading "based on the total payoff
    amount" literally. That is the smaller of the two figures, so the fee came
    out low by the closing-cost uplift on every VA client.
    """
    base = float(base_loan or 0)
    if base <= 0:
        return 0.0
    rate = va_funding_fee_rate(level, disability_exempt, benefit_used_before)
    return round(base * rate, 2)


def va_fee_within_cap(base_loan: float, rate: float, ceiling: float) -> tuple:
    """Fit the base loan and its funding fee under the LTV ceiling.

    EXSTNGIMPL-384, Salvador confirming with George: "The funding fee counts
    inside the cap. It doesn't go on top. Base loan plus the fee together
    can't go over the program's LTV ceiling."

    293 charged the fee on the capped base and then added it, so base + fee
    sat ABOVE the ceiling by the fee. Here the base shrinks instead, so that

        base x (1 + rate) == ceiling

    and the debt that no longer fits comes back as a shortfall for the caller
    to put in leftover_debt, where the client can see it.

    FHA UFMIP is the opposite and deliberately so -- the same comment thread
    confirms it goes OUTSIDE the cap, financed on top of the capped base --
    so this is not shared with the FHA overlay.

    Returns (base_loan, fee, shortfall). Untouched when the fee fits.
    """
    base = float(base_loan or 0)
    rate = float(rate or 0)
    if base <= 0 or rate <= 0:
        return base, 0.0, 0.0

    fee = round(base * rate, 2)
    ceiling = float(ceiling or 0)
    if ceiling <= 0 or base + fee <= ceiling:
        return base, fee, 0.0

    fitted_base = ceiling / (1.0 + rate)
    fitted_fee = round(fitted_base * rate, 2)
    return fitted_base, fitted_fee, base - fitted_base


def fha_cashout_ltv_ceiling(client_level, home_value, user_id=None):
    """The largest FHA BASE loan the 80% cash-out cap allows, or None (ISA-08).

    None when the cap does not apply: FHA_CASHOUT_LTV_CAP_ENABLED is off; the
    borrower is on a VA product (levels 1-2 can carry an fha_calculations row,
    and the overlay already treats them as VA -- no MIP, so no FHA cap either);
    or there is no home value to measure against.

    The cap is on the base. UFMIP is financed on top and HUD excludes it from
    the LTV, exactly as the county-limit cap beside it does.
    """
    if not fha_cashout_ltv_cap_enabled():
        return None
    if client_level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL):
        return None
    home_value = float(home_value or 0)
    if home_value <= 0:
        # Uncapped, not 80% of nothing -- that would be a $0 loan. Logged so
        # the clients this leaves above 80% can be found until M11 shows the
        # loan as unavailable instead.
        logger.warning(
            "FHA 80%% LTV cap not applied for user %s: no home value", user_id
        )
        return None
    return FHA_CASHOUT_MAX_LTV * home_value


def new_loan_amount(
    total_current_debt: float, mortgage_balance: float, level: int, home_value: float
) -> tuple:
    """
    Calculate the new loan amount with a 4% increase on the current debt.
    And 2.5% increase on the IRRRL client.
    :param total_current_debt: The total current debt.
    :return: The new loan amount.
    """
    if mortgage_balance <= 0:
        logger.warning(f"Mortgage is below 0, {mortgage_balance}")
    if level == 2:
        closing_cost_adjustments = CLOSING_COST_ADJUSTMENT_IRRRL
        current_debt = mortgage_balance
    else:
        closing_cost_adjustments = CLOSING_COST_ADJUSTMENT_CASH_OUT
        current_debt = total_current_debt
    # EXSTNGIMPL-339 review: this is where a client's loan is actually sized,
    # so it is where an LTV cap has to bind. It read is_dscr_level, which meant
    # max_ltv_cap_for_level was honoured by the "cash available" headline and
    # the savings-scenario calculator but ignored by the figure that drives the
    # new payment, the monthly saving, the interest breakdown and the
    # amortisation -- a cap in the wording and not in the arithmetic, which is
    # the exact failure EXSTNGIMPL-339 set out to avoid for the general
    # cash-out.
    #
    # Now every capped level binds: DSCR and Conventional at 80% (they always
    # should have -- Conventional carried the same latent bug) and the new
    # general cash-out with them. Uncapped levels keep the old rule, which is
    # NOT "100% of home value": max(home_value, mortgage_balance) lets an
    # underwater VA borrower still refinance the mortgage they hold. A capped
    # product deliberately gets no such floor -- 80% means 80%, and the
    # shortfall lands in leftover_debt where the client can see it.
    cap = max_ltv_cap_for_level(level)
    if not is_known_positive(home_value):
        # Unknown collateral (NULL read as 0, or the pipeline's -1). The cap
        # cannot be evaluated, and evaluating it on 0 sized a $0 loan and
        # pushed the whole debt into leftover_debt. Size the loan on the debt;
        # the engine reports the quote as unavailable (CALC-09).
        if is_fha_level(level):
            # ISA-08: the 80% FHA cap cannot be measured without a home value.
            logger.warning("FHA 80% LTV cap not applied to loan sizing: no home value")
        max_ltv_value = float("inf")
    elif cap < DEFAULT_MAX_LTV:
        max_ltv_value = cap * home_value
    else:
        max_ltv_value = max(home_value, mortgage_balance)
    new_loan = current_debt * closing_cost_adjustments
    if new_loan > max_ltv_value and level != 2:
        # Salvador, 2026-10-26: unfunded debt carries no closing-cost uplift.
        # The capped loan pays its own costs and the rest goes to debt, as in
        # home_equity_loan_amount().
        new_loan = max_ltv_value
        funded_debt = new_loan / closing_cost_adjustments
        leftover_debt = current_debt - funded_debt
        estimated_closing_cost = new_loan - funded_debt
    else:
        estimated_closing_cost = new_loan - current_debt
        leftover_debt = 0

    if level == 2:
        leftover_debt += total_current_debt - mortgage_balance
        if leftover_debt < 0:
            logger.warning(f"Leftover debt is below 0, {leftover_debt}")

    return new_loan, estimated_closing_cost, leftover_debt


def home_equity_loan_amount(
    payoff: float,
    first_mortgage_balance: float,
    home_value: float,
    max_cltv: float,
) -> tuple:
    """Size the level-4 home-equity loan, which sits behind the first mortgage.

    The loan is the payoff plus 6% closing costs, capped so the first mortgage
    and the new loan together stay within max_cltv of the home value.

    When the cap binds, the leftover is the PAYOFF the loan could not fund, not
    the loan shortfall: closing costs are only charged on money actually lent.
    new_loan_amount() follows the same rule at its own uplift.

    Returns (new_loan, estimated_closing_cost, leftover_debt).
    """
    payoff = max(float(payoff or 0), 0.0)
    if not is_known_positive(home_value):
        # Unknown collateral: no CLTV room can be measured, and 0 room sized a
        # $0 loan with the whole payoff left over. See new_loan_amount().
        room = float("inf")
    else:
        room = max(
            float(max_cltv) * float(home_value) - float(first_mortgage_balance or 0),
            0.0,
        )
    new_loan = payoff * CLOSING_COST_ADJUSTMENT_HOME_EQUITY
    if new_loan <= room:
        return new_loan, new_loan - payoff, 0.0
    funded_payoff = room / CLOSING_COST_ADJUSTMENT_HOME_EQUITY
    return room, room - funded_payoff, payoff - funded_payoff


def senior_lien_balance(financial_data: dict) -> float:
    """The first mortgage a level-4 loan sits behind; 0 for every other level.

    Every other product pays the first mortgage off, so nothing ranks ahead of
    the new loan and the LTV cap applies to the loan alone. The home-equity
    loan leaves it in place, so cash-available and CLTV figures subtract it.
    """
    if not is_home_equity_level(financial_data.get("level")):
        return 0.0
    return subject_property_mortgage_balance(financial_data)


def proportional_leftover_payment(
    original_non_mortgage_balance: float,
    leftover_debt: float,
    total_non_mortgage_payment: float,
) -> float:
    """
    Estimate leftover monthly payment proportionally based on
    how much leftover debt remains relative to the original
    non-mortgage balance.

    Args:
        original_non_mortgage_balance (float):
            The total non-mortgage debt amount before any coverage.
        leftover_debt (float):
            The portion of that debt not covered by the new loan.
        total_non_mortgage_payment (float):
            The original monthly payment that covered the entire
            non-mortgage balance.

    Returns:
        float: The monthly payment needed for the leftover debt,
               proportionally scaled from the original payment.
    """
    if leftover_debt <= 0 or original_non_mortgage_balance <= 0:
        return 0.0

    proportion = leftover_debt / original_non_mortgage_balance

    leftover_payment = total_non_mortgage_payment * proportion

    return leftover_payment


def calculate_ltv(loan_amount: float, home_price: float) -> float:
    """
    Calculate the Loan-to-Value (LTV) ratio.

    A missing home value is not a rounding problem, it is unknown collateral.
    The builders normalise a NULL home_market_value to 0, so this used to raise
    ZeroDivisionError and 500 the page -- user 157268 in production has both
    home_market_value and mortgage_overall_balance NULL and could not be opened
    at all. Several test fixtures populate a home price purely to dodge it.

    On unknown collateral we return 1.0 (fully leveraged) rather than 0.0.
    The only consumer that reads the ratio is calculate_new_rate, whose rate-sheet
    LLPAs surcharge high LTVs, so 0.0 would quietly hand the borrower the best
    available rate on a property we cannot value. 1.0 prices it conservatively.

    (It used to say this also kept calculate_total_cash_available inside its
    0..1 domain. That function takes a loan amount now, not a ratio --
    EXSTNGIMPL-387 -- so calculate_new_rate is the only consumer left.)

    :param loan_amount: The amount of the loan.
    :param home_price: The price of the home.
    :return: The LTV ratio, or 1.0 when the home cannot be valued.
    """
    if not home_price or home_price < 0:
        logging.warning(
            "Cannot value the home (home_price=%r); treating LTV as 1.0 "
            "(fully leveraged) rather than dividing by zero.",
            home_price,
        )
        return 1.0

    ltv = loan_amount / home_price
    return ltv


def calculate_new_rate(
    ltv: float,
    loan_amount: float,
    fico_score: int,
    today_base_rate: float,
    state: Optional[str] = None,
    as_of: Optional[date] = None,
    *,
    family: Optional[str] = None,
    purpose: str = "cash_out",
) -> float:
    """The new interest rate: the movable base rate plus the average rate-sheet LLPA.

    ``today_base_rate`` comes from the base_rates table (get_base_rate), which an admin
    moves. There are no hardcoded LLPAs any more: for VA and FHA paper (``family`` "va"
    or "fha") the adjustment is the average of the lenders' loan-level price
    adjustments for this loan (sales_app/rate_sheets), rounded to 1/8 and, for VA,
    capped at +1.00%. Products without rate sheets (DSCR, conventional, general
    cash-out, ...) quote the base rate.

    High balance is the sheets' own high-balance ladder / adjusters, turned on above
    the conforming baseline in force on ``as_of`` for ``state`` (conforming_loan_limit,
    audit D11). It replaces the old flat +0.25% add-on; nothing is added on top.

    :param ltv: The Loan-to-Value ratio (0.85).
    :param loan_amount: The loan amount the LLPAs price (before a financed VA fee / UFMIP).
    :param fico_score: The borrower's FICO score. An unknown score (NULL read as 0) is
        priced at ASSUMED_FICO (620), the engine's stand-in, never the sheets' worst tier.
    :param today_base_rate: The base rate, as a decimal (0.0725).
    :param state: Two-letter state: the sheets' state adjusters and the AK/HI/GU/VI limit.
    :param as_of: The pricing date (default today), which picks the year's conforming limit.
    :param family: "va", "fha" or None.
    :param purpose: "cash_out", or "irrrl" for a VA IRRRL.
    :return: The new interest rate, as a decimal.
    """
    if family is None:
        return today_base_rate
    adjustment = rate_sheet_llpa(
        family,
        ltv=ltv,
        loan_amount=loan_amount,
        fico=fico_score if is_known_positive(fico_score) else ASSUMED_FICO,
        state=state,
        purpose=purpose,
        as_of=as_of,
    )
    if adjustment is None:
        logging.warning("No %s rate sheet priced this loan; quoting the base rate.", family)
        return today_base_rate
    return today_base_rate + adjustment.adjustment


def calculate_payment_without_escrow(
    annual_interest_rate: float,
    loan_amount: float,
    total_periods: int = DEFAULT_LOAN_TERM,
    periods_per_year: int = MONTHS_IN_YEAR,
    future_value: int = 0,
    payment_timing: int = 0,
) -> float:
    """
    Calculate the payment for a loan based on constant payments and a constant interest rate.

    Parameters
    ----------
    annual_interest_rate : float - Annual interest rate (decimal).
    loan_amount : float - Present value (loan amount).
    total_periods : int, optional Total number of periods (e.g., months) (default is DEFAULT_LOAN_TERM).
    periods_per_year : int, optional - Number of periods per year (12 for monthly payments).
    future_value : int, optional - Future value (default is 0).
    payment_timing : int, optional
        When payments are due (0 for end of period, 1 for beginning of period).

    Returns
    -------
    float - Payment amount per period.
    """
    if loan_amount <= 0:
        raise ValueError("Loan amount cannot be negative or zero.")
    
    if total_periods is None or total_periods <= 0:
        total_periods = DEFAULT_LOAN_TERM
    
    if periods_per_year is None or periods_per_year <= 0:
        periods_per_year = MONTHS_IN_YEAR

    period_interest_rate = annual_interest_rate / periods_per_year

    # Audit D13: at 0% the payment is the loan spread evenly over the term,
    # (loan + fv) / n, which is the limit of the formula below as the rate goes
    # to 0. It used to return -(loan + fv) / n, numpy-financial's sign
    # convention (money received is negative), while the formula below uses
    # the opposite one (positive loan, positive payment). So a $300k loan at 0%
    # came back as -$833.33 instead of $833.33.
    if abs(period_interest_rate) < 1e-10:
        return (loan_amount + future_value) / total_periods

    # Calculate the payment
    numerator = period_interest_rate * (
        loan_amount * (1 + period_interest_rate) ** total_periods + future_value
    )
    denominator = (1 + period_interest_rate * payment_timing) * (
        (1 + period_interest_rate) ** total_periods - 1
    )
    
    if abs(denominator) < 1e-10:
        return (loan_amount + future_value) / total_periods

    payment = numerator / denominator

    return payment


# Months of escrow refunded at closing: the soft-pull Cash Available block
# (build_cash_available_block) and the IRRRL sheet's escrow refund check
# (cash_benefit_deferred_payment_5escrows) both use this one figure.
#
# Salvador, 2026-10-19 (ISA-07): "Escrow refund months = 4.5 everywhere."
# It was 4 here (EXSTNGIMPL-311: "2 months of skipped mortgage payments +
# 4 months of taxes and insurance") and 5 on the IRRRL sheet, and the two
# disagreed on purpose until he settled it. One constant now, so they cannot
# drift apart again. A float: half a month is the point.
ESCROW_REFUND_MONTHS = 4.5


# ISA-07. The cash the IRRRL sheet (pdf_irrrl.html) shows the client: two
# skipped mortgage payments plus the escrow refund. Salvador's ruling on the
# ticket: that cash is what the client uses to pay off their other debts, and
# the IRRRL's payment reduction rests on it.
#
# The escrow months are ESCROW_REFUND_MONTHS (4.5); the name is kept so the
# IRRRL code reads as the sheet does.
IRRRL_SKIPPED_PAYMENTS = 2
IRRRL_ESCROW_REFUND_MONTHS = ESCROW_REFUND_MONTHS


def irrrl_payoff_accounts(
    financial_data: dict,
    installment_balance: float,
    student_loans_included: bool = False,
) -> list:
    """The non-mortgage debts an IRRRL client could pay off, one row per kind.

    Payments follow total_non_mortgage_payment() exactly -- the installment
    payment on file, else the estimate; both auto payments; student loans only
    when the rep opted them in -- so the rows add up to the figure on the
    "before" side of the comparison.

    The bureau totals each kind, not each account, so a row is a kind of debt.
    Both auto loans share one balance, so they are one row: we cannot tell how
    much would clear one of them.
    """

    def _f(key):
        try:
            return max(float(financial_data.get(key) or 0), 0.0)
        except (TypeError, ValueError):
            return 0.0

    installment_payment = _f("installmentTotalMonthlyPayment") or _f(
        "installmentEstimatedMonthlyPayment"
    )
    accounts = [
        {
            "key": "revolving",
            "label": "Credit cards",
            "balance": _f("revolvingDebt"),
            "payment": _f("revolvingDebtMonthlyPayment"),
            "revolving": True,
        },
        {
            "key": "installment",
            "label": "Installment loans",
            "balance": max(float(installment_balance or 0), 0.0),
            "payment": installment_payment,
            "revolving": False,
        },
        {
            "key": "auto",
            "label": "Auto loans",
            "balance": _f("autoLoanTotalBalance"),
            "payment": _f("autoLoanMaxPayment") + _f("autoLoanMaxPayment2"),
            "revolving": False,
        },
    ]
    if student_loans_included:
        accounts.append(
            {
                "key": "student",
                "label": "Student loans",
                "balance": _f("studentLoanBalance"),
                "payment": _f("studentLoanPayment"),
                "revolving": False,
            }
        )
    return accounts


def irrrl_skipped_payment_payoff(
    cash: float, accounts: list, total_non_mortgage_payment: float = None
) -> dict:
    """Pay off as much monthly payment as `cash` can, and say what is left.

    ISA-07. An IRRRL refinances the mortgage alone. Its payment reduction
    counts another debt's payment as gone only if the client's skipped-payment
    cash actually pays that debt off.

    The rules, chosen to be honest rather than generous:

    - A loan (installment, auto, student) counts only when paid IN FULL. Paying
      part of one shortens it but does not lower its monthly payment.
    - Credit cards count pro rata: a card's minimum payment follows its
      balance, so paying off part of the card balance removes that share of
      the card payment.
    - A debt with a payment but no balance on file cannot be paid off, since
      we do not know what it would cost; its payment stays owed.

    Within those rules this picks the payoff that removes the most monthly
    payment -- every combination is tried, there are at most four rows -- and,
    between equal results, the one that uses less cash.

    Returns a dict with cash, cash_used, cash_left, payment_eliminated,
    payment_still_owed, balance_still_owed and two lists, paid_off and
    still_owed, of {key, label, balance, payment, ...} rows.
    """
    cash = max(float(cash or 0), 0.0)
    rows = []
    for a in accounts or []:
        rows.append(
            {
                "key": a["key"],
                "label": a["label"],
                "balance": max(float(a.get("balance") or 0), 0.0),
                "payment": max(float(a.get("payment") or 0), 0.0),
                "revolving": bool(a.get("revolving")),
            }
        )
    payable = [i for i, r in enumerate(rows) if r["balance"] > 0 and r["payment"] > 0]

    def _ratio(i):
        return rows[i]["payment"] / rows[i]["balance"]

    best = None
    for n in range(len(payable) + 1):
        for subset in itertools.combinations(payable, n):
            used = sum(rows[i]["balance"] for i in subset)
            if used > cash + 1e-9:
                continue
            applied = {i: rows[i]["balance"] for i in subset}
            eliminated = sum(rows[i]["payment"] for i in subset)
            left = cash - used
            for i in sorted(
                (i for i in payable if i not in applied and rows[i]["revolving"]),
                key=_ratio,
                reverse=True,
            ):
                if left <= 0:
                    break
                take = min(left, rows[i]["balance"])
                applied[i] = take
                eliminated += rows[i]["payment"] * take / rows[i]["balance"]
                left -= take
            spent = cash - left
            better = best is None or eliminated > best[0] + 1e-9 or (
                abs(eliminated - best[0]) <= 1e-9 and spent < best[1] - 1e-9
            )
            if better:
                best = (eliminated, spent, applied)

    eliminated, spent, applied = best
    paid_off, still_owed = [], []
    for i in sorted(applied, key=_ratio, reverse=True):
        r = rows[i]
        share = applied[i] / r["balance"]
        paid_off.append(
            {
                "key": r["key"],
                "label": r["label"],
                "balance": round(r["balance"], 2),
                "payment": round(r["payment"], 2),
                "amount_applied": round(applied[i], 2),
                "payment_eliminated": round(r["payment"] * share, 2),
                "in_full": applied[i] >= r["balance"] - 0.005,
            }
        )
    for i, r in enumerate(rows):
        bal_left = r["balance"] - applied.get(i, 0.0)
        pay_left = r["payment"] * (bal_left / r["balance"]) if r["balance"] > 0 else r["payment"]
        if bal_left > 0.005 or pay_left > 0.005:
            still_owed.append(
                {
                    "key": r["key"],
                    "label": r["label"],
                    "balance": round(max(bal_left, 0.0), 2),
                    "payment": round(max(pay_left, 0.0), 2),
                }
            )
    total_payment = (
        sum(r["payment"] for r in rows)
        if total_non_mortgage_payment is None
        else float(total_non_mortgage_payment or 0)
    )
    return {
        "cash": round(cash, 2),
        "cash_used": round(spent, 2),
        "cash_left": round(cash - spent, 2),
        "payment_eliminated": round(eliminated, 2),
        "payment_still_owed": round(max(total_payment - eliminated, 0.0), 2),
        "balance_still_owed": round(
            max(sum(r["balance"] for r in rows) - spent, 0.0), 2
        ),
        "paid_off": paid_off,
        "still_owed": still_owed,
    }


# ---------------------------------------------------------------------------
# VA IRRRL net tangible benefit (ISA-07). Salvador, 2026-10-19: "Gate per VA
# Guideline" -- the IRRRL is offered only when it passes VA's test.
#
# Where the rules live, checked 2026-10-19:
#
#   38 U.S.C. 3709 (Pub. L. 115-174 s.309, amended by Pub. L. 116-33). The
#   statute itself: (a) fee recoupment within 36 months, (b) net tangible
#   benefit by rate, (c) seasoning.
#
#   38 CFR 36.4307 has NOT been amended to carry 3709. eCFR's current text
#   (last substantive amendment 2016) still has only the older rule in
#   (a)(3): the new P&I is lower, or the term shorter, or an ARM goes fixed.
#   VA proposed the amendment (87 FR 65700, 2022-11-01; supplemental
#   89 FR 16488, 2024-03-07, RIN 2900-AR58) and the Federal Register has no
#   final rule as of this date.
#
#   VA Circular 26-19-22 (2019-08-08) is therefore VA's operative guidance:
#   "until VA publishes a final rule updating its IRRRL regulations ... this
#   Circular constitutes VA's interpretation of current policy" (para 2.b).
#   It sets HOW recoupment is computed (para 3.a(3)): every fee, expense
#   and closing cost, financed or paid outside closing, divided by the drop
#   in the monthly principal-and-interest payment; the VA funding fee,
#   escrow and prepaid expenses (insurance, taxes, special assessments, HOA
#   dues) are left out. And (para 3.a(1)(b)) an IRRRL whose P&I does not go
#   down may carry no such costs at all.
# ---------------------------------------------------------------------------

# 38 U.S.C. 3709(b)(2): fixed rate refinanced into a fixed rate, at least 50
# basis points lower.
IRRRL_NTB_MIN_RATE_DROP_FIXED = 0.50
# 38 U.S.C. 3709(b)(3): fixed rate refinanced into an adjustable rate, at least
# 200 basis points lower. GoodLoan's IRRRL is fixed, so this never applies
# today; it is here so the rule is written down where the other one is.
IRRRL_NTB_MIN_RATE_DROP_TO_ARM = 2.00
# 38 U.S.C. 3709(a)(2): fees and costs recouped "on or before the date that is
# 36 months after the date of loan issuance".
IRRRL_RECOUPMENT_MAX_MONTHS = 36
# 38 U.S.C. 3709(c): the later of six consecutive monthly payments made and
# 210 days after the first payment due date of the loan being refinanced.
IRRRL_SEASONING_DAYS = 210
IRRRL_SEASONING_PAYMENTS = 6


def _flag_is_true(value):
    """True for True and for "true"/"t"/"1"/"yes"; False for everything else,
    NULL included (NULL means the pipeline never evaluated it)."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "t", "1", "yes")


def irrrl_first_payment_due(loan_date):
    """The first payment due date of a mortgage that closed on `loan_date`.

    A mortgage is paid in arrears, so the first payment falls due on the 1st
    of the second month after closing: VA's own example closes March 8 and
    is first due May 1 (Circular 26-19-22 para 3.c(2)). We hold the closing
    date, not the note's due date, so this is an estimate of the usual case.
    """
    d = parse_date(loan_date)
    if d is None:
        return None
    month = d.month + 2
    return date(d.year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


def first_year_financial_impact_irrrl(
    monthly_savings: float, cash_benefit_at_closing: float
) -> float:
    """EXSTNGIMPL-290. A year of the IRRRL's payment reduction plus the cash
    it returns at closing (two deferred payments and the escrow refund).

    A module-level function rather than a line inside UserFinancialStatus so
    the letter's figure has one definition that a test can call. Its test used
    to re-type the arithmetic, which passes whatever this does.

    Not floored. A negative reduction genuinely makes the year smaller, and
    flooring here would hand the letter a confident number for a client it
    does not hold for. The letter is what decides whether to print it, and it
    gates on the REDUCTION as well as on this total -- the closing cash is
    big enough to keep this positive while the payment rises.

    :param monthly_savings: the monthly payment reduction; may be negative.
    :param cash_benefit_at_closing: deferred payments plus the escrow refund.
    """
    return float(monthly_savings or 0) * 12 + cash_benefit_at_closing


def irrrl_net_tangible_benefit(
    *,
    current_rate_pct,
    new_rate_pct,
    current_pi,
    new_pi,
    recoupable_costs,
    loan_date=None,
    as_of=None,
    new_loan_is_arm=False,
    current_rate_estimated=False,
    current_pi_estimated=False,
    loan_date_estimated=False,
):
    """Does this IRRRL pass VA's tests? Which ones fail, and by how much?

    ISA-07, "Gate per VA Guideline". Three tests, from 38 U.S.C. 3709 as VA
    Circular 26-19-22 applies it (see the block comment above):

    rate        the new note rate is at least 0.50 points under the current
                one (fixed to fixed; 2.00 into an ARM). 3709(b)(2)-(3).
    recoupment  recoupable costs / monthly P&I drop <= 36 months
                (3709(a); Circular para 3.a(3)). When P&I does not drop at
                all, VA allows no such costs (para 3.a(1)(b)) -- and the
                regulation in force wants a lower P&I or a shorter term
                (38 CFR 36.4307(a)(3)) -- so that is a failure of its own.
    seasoning   210 days have passed since the first payment due date of the
                loan being refinanced (3709(c)(2)), estimated from its
                closing date by irrrl_first_payment_due.

    What the data cannot check is listed in `unchecked` rather than guessed:
    whether six consecutive payments were actually made (3709(c)(1)),
    whether the current loan is fixed or adjustable, and the discount-point
    conditions of 3709(b)(4) (the quote carries no discount points).

    Rates are in percent (6.25, not 0.0625); money in dollars a month.
    `recoupable_costs` must already leave out the funding fee, taxes, escrow
    and prepaids. `as_of` is the quote date (today when None).

    Returns a dict: passes, failures [{code, text}], unchecked [text], and the
    figures behind them (rateDrop, recoupmentMonths, seasonedOn, ...).
    """
    as_of = as_of or date.today()
    failures = []

    def _day(d):
        return f"{d:%b} {d.day}, {d.year}"
    unchecked = []

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    cur_rate = _f(current_rate_pct)
    new_rate = _f(new_rate_pct)
    cur_pi = _f(current_pi)
    new_pi = _f(new_pi)
    costs = max(_f(recoupable_costs) or 0.0, 0.0)

    # -- rate ------------------------------------------------------------
    required_drop = (
        IRRRL_NTB_MIN_RATE_DROP_TO_ARM if new_loan_is_arm else IRRRL_NTB_MIN_RATE_DROP_FIXED
    )
    rate_drop = None
    if cur_rate is None or new_rate is None:
        failures.append(
            {
                "code": "rate_unknown",
                "text": "No current or new rate to compare, so the 0.50-point "
                "rate test cannot be passed (38 U.S.C. 3709(b)).",
            }
        )
    else:
        # Rounded to a hundredth of a basis point so 7.00 - 6.50 is 0.50,
        # not 0.4999999.
        rate_drop = round(cur_rate - new_rate, 4)
        if rate_drop < required_drop - 1e-9:
            failures.append(
                {
                    "code": "rate",
                    "text": (
                        (
                            f"Rate drops {figures.rate_from_percent(rate_drop)} points "
                            if rate_drop >= 0
                            else f"Rate goes up {figures.rate_from_percent(-rate_drop)} points "
                        )
                        + f"({figures.rate_from_percent(cur_rate)}% to {figures.rate_from_percent(new_rate)}%); VA requires a "
                        f"drop of at least {figures.rate_from_percent(required_drop)} "
                        + (
                            "(fixed to adjustable, 38 U.S.C. 3709(b)(3))."
                            if new_loan_is_arm
                            else "(fixed to fixed, 38 U.S.C. 3709(b)(2))."
                        )
                    ),
                }
            )
    if current_rate_estimated:
        unchecked.append(
            "The current rate is an estimate, not the rate on the note; the "
            "rate and recoupment tests used it. Confirm the rate before quoting."
        )
    unchecked.append(
        "The file does not say whether the current loan is fixed or "
        "adjustable; it was tested as fixed to fixed (0.50 points). An "
        "adjustable loan refinanced into a fixed rate has no statutory "
        "rate minimum."
    )

    # -- recoupment ------------------------------------------------------
    pi_reduction = None
    recoupment_months = None
    if cur_pi is None or new_pi is None:
        failures.append(
            {
                "code": "recoupment_unknown",
                "text": "No current or new principal-and-interest payment to "
                "compare, so recoupment cannot be shown (38 U.S.C. 3709(a)).",
            }
        )
    else:
        pi_reduction = round(cur_pi - new_pi, 2)
        if pi_reduction <= 0:
            if costs > 0:
                failures.append(
                    {
                        "code": "pi_not_lower",
                        "text": (
                            f"Principal and interest does not go down "
                            f"(${figures.money(cur_pi):,} to ${figures.money(new_pi):,} a month), so VA "
                            f"allows no closing costs beyond taxes, escrow and "
                            f"the funding fee; this quote carries "
                            f"${figures.money(costs):,} (VA Circular 26-19-22 3.a(1)(b); "
                            f"38 CFR 36.4307(a)(3))."
                        ),
                    }
                )
        else:
            recoupment_months = round(costs / pi_reduction, 1)
            if costs / pi_reduction > IRRRL_RECOUPMENT_MAX_MONTHS + 1e-9:
                # Whole months (figures.whole); "over 36" when rounding would
                # print the limit itself as the reason it fails.
                _months = figures.whole(recoupment_months)
                _months = (
                    f"over {IRRRL_RECOUPMENT_MAX_MONTHS}"
                    if _months <= IRRRL_RECOUPMENT_MAX_MONTHS
                    else _months
                )
                failures.append(
                    {
                        "code": "recoupment",
                        "text": (
                            f"Closing costs of ${figures.money(costs):,} take "
                            f"{_months} months to recoup at "
                            f"${figures.money(pi_reduction):,} a month lower principal and "
                            f"interest; VA allows {IRRRL_RECOUPMENT_MAX_MONTHS} "
                            f"(38 U.S.C. 3709(a))."
                        ),
                    }
                )
    if current_pi_estimated:
        unchecked.append(
            "Today's principal and interest is the payment on file less our "
            "escrow estimate, not the servicer's figure."
        )
    unchecked.append(
        "Closing costs are the quote's estimate (2.5% of the balance), "
        "treated as recoupable in full; the funding fee is left out. Discount "
        "points: the quote carries none, so 38 U.S.C. 3709(b)(4) is not "
        "tested -- re-check if the rate is bought down."
    )

    # -- seasoning -------------------------------------------------------
    first_due = None
    seasoned_on = None
    if loan_date_estimated:
        unchecked.append(
            "The loan date is an estimate, so seasoning (210 days from the "
            "first payment due date) was not tested."
        )
    else:
        first_due = irrrl_first_payment_due(loan_date)
        if first_due is None:
            unchecked.append(
                "No loan date on file, so seasoning (210 days from the first "
                "payment due date) was not tested."
            )
        else:
            seasoned_on = first_due + timedelta(days=IRRRL_SEASONING_DAYS)
            if seasoned_on > as_of:
                failures.append(
                    {
                        "code": "seasoning",
                        "text": (
                            f"The current loan is not seasoned: its first "
                            f"payment was due about {_day(first_due)}, so "
                            f"VA allows the IRRRL from {_day(seasoned_on)} "
                            f"({IRRRL_SEASONING_DAYS} days, 38 U.S.C. 3709(c))."
                        ),
                    }
                )
    unchecked.append(
        f"Six consecutive payments made on the current loan "
        f"(38 U.S.C. 3709(c)(1)) cannot be verified: there is no payment "
        f"history on file."
    )

    return {
        "passes": not failures,
        "failures": failures,
        "failureCodes": [f["code"] for f in failures],
        "reasons": [f["text"] for f in failures],
        "unchecked": unchecked,
        "currentRate": cur_rate,
        "newRate": new_rate,
        "rateDrop": rate_drop,
        "rateDropRequired": required_drop,
        "currentPI": None if cur_pi is None else round(cur_pi, 2),
        "newPI": None if new_pi is None else round(new_pi, 2),
        "piReduction": pi_reduction,
        "recoupableCosts": round(costs, 2),
        "recoupmentMonths": recoupment_months,
        "recoupmentMaxMonths": IRRRL_RECOUPMENT_MAX_MONTHS,
        "firstPaymentDue": first_due.isoformat() if first_due else None,
        "seasonedOn": seasoned_on.isoformat() if seasoned_on else None,
        "asOf": as_of.isoformat(),
    }


class IrrrlNotOffered(Exception):
    """An IRRRL client whose quote fails VA's net tangible benefit test.

    ISA-07. Raised by the document builders (the IRRRL sheet, books, letters,
    one-pagers, rebuttals, emails) so nothing presents the IRRRL as an offer;
    sales_app.middleware.IrrrlNotOfferedMiddleware renders it as a 409 page
    that gives the reasons. Same shape as the blank-inputs branch's
    QuoteUnavailable, deliberately: a client file problem, not a crash.
    """

    def __init__(self, user_id, ntb):
        self.user_id = user_id
        self.ntb = ntb or {}
        self.reasons = list(self.ntb.get("reasons") or [])
        super().__init__(
            f"IRRRL not offered for user {user_id}: " + "; ".join(self.reasons)
        )


def irrrl_ntb_failure(calculated_data):
    """The failing NTB result for an IRRRL quote, or None.

    None for every non-IRRRL client (the engine sets irrrlNtb on level 2
    only) and for an IRRRL that passes. Takes the whole calculated_data
    ({"calculatedData": ...}) or the calculatedData dict itself.
    """
    if not calculated_data:
        return None
    cd = calculated_data.get("calculatedData", calculated_data)
    ntb = (cd or {}).get("irrrlNtb")
    if isinstance(ntb, dict) and ntb.get("passes") is False:
        return ntb
    return None


def raise_if_irrrl_not_offered(calculated_data, user_id):
    """Raise IrrrlNotOffered when this client's IRRRL fails VA's test."""
    ntb = irrrl_ntb_failure(calculated_data)
    if ntb is not None:
        raise IrrrlNotOffered(user_id, ntb)


def additional_monthly_payment_from_cash(
    cash_amount: float,
    annual_interest_rate: float,
    total_periods: int = DEFAULT_LOAN_TERM,
) -> float:
    """Monthly P&I that a cash amount supports at the given rate and term.

    Inverse of cash_supported_by_additional_payment. Soft pull Cash available
    (EXSTNGIMPL-334) uses this when the rep types a cash amount.
    """
    try:
        cash = float(cash_amount or 0)
    except (TypeError, ValueError):
        return 0.0
    if cash <= 0:
        return 0.0
    try:
        rate = float(annual_interest_rate or 0)
    except (TypeError, ValueError):
        rate = 0.0
    try:
        periods = int(total_periods or DEFAULT_LOAN_TERM)
    except (TypeError, ValueError):
        periods = DEFAULT_LOAN_TERM
    if periods <= 0:
        periods = DEFAULT_LOAN_TERM
    try:
        payment = calculate_payment_without_escrow(
            annual_interest_rate=rate,
            loan_amount=cash,
            total_periods=periods,
        )
    except (ValueError, ZeroDivisionError):
        return 0.0
    return round(abs(float(payment)), 2)


def cash_supported_by_additional_payment(
    monthly_payment: float,
    annual_interest_rate: float,
    total_periods: int = DEFAULT_LOAN_TERM,
) -> float:
    """How much cash a monthly payment supports at the given rate and term.

    Inverse of additional_monthly_payment_from_cash (EXSTNGIMPL-334).
    """
    try:
        payment = float(monthly_payment or 0)
    except (TypeError, ValueError):
        return 0.0
    if payment <= 0:
        return 0.0
    try:
        rate = float(annual_interest_rate or 0)
    except (TypeError, ValueError):
        rate = 0.0
    try:
        periods = int(total_periods or DEFAULT_LOAN_TERM)
    except (TypeError, ValueError):
        periods = DEFAULT_LOAN_TERM
    if periods <= 0:
        periods = DEFAULT_LOAN_TERM

    monthly_rate = rate / MONTHS_IN_YEAR
    if abs(monthly_rate) < 1e-10:
        return round(payment * periods, 2)

    factor = (1 + monthly_rate) ** periods
    cash = payment * (factor - 1) / (monthly_rate * factor)
    return round(cash, 2)


def build_cash_available_block(calculated_data, requested_cash_out=None) -> dict:
    """Prefill values for the Soft pull Cash available accordion.

    Row 1 is estimated home value. Row 2 is additional cash -- a saved request
    if the rep made one, else scenario-2 extra cash-out, else the equity left
    under the PROGRAM'S LTV ceiling (EXSTNGIMPL-360) -- plus the monthly
    payment that cash supports. Row 3 is two deferred payments plus the
    escrow refund, ESCROW_REFUND_MONTHS (4.5) months of escrow.
    """
    empty = {
        "home_value": 0.0,
        "additional_cash_is_requested": False,
        "additional_cash": 0.0,
        "additional_payment": 0.0,
        "deferred_payments": 0.0,
        "escrow_refund": 0.0,
        "deferred_and_escrow": 0.0,
        "total": 0.0,
        "rate": None,
        "term": DEFAULT_LOAN_TERM,
        "payment_per_dollar": None,
    }
    if not calculated_data:
        return _with_cash_display(empty)

    fd = calculated_data.get("financialData") or {}
    cd = calculated_data.get("calculatedData") or {}

    def _f(value, default=0.0):
        try:
            if value is None or value == "":
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    home_value = _f(fd.get("homeMarketValue"))
    two_deferred = _f(cd.get("twoDeferredPayments"))
    monthly_escrow = _f(cd.get("estimatedMonthlyEscrow"))
    escrow_refund = monthly_escrow * ESCROW_REFUND_MONTHS
    # EXSTNGIMPL-311: the sum of the two rows above it, and nothing else.
    # This used to prefer cashBenefitDeferredPayment5Escrows, which carries
    # FIVE escrows -- so the row displayed four months and the total counted
    # five, and the block did not add up on screen. (Both are 4.5 months
    # since ISA-07, but the rule stands: the total is its two rows.)
    deferred_and_escrow = two_deferred + escrow_refund

    # A saved request wins: once the rep has asked for cash it is already inside
    # newLoanAmountGoodLoan, so the remaining-equity figure below would show what
    # is LEFT rather than what they asked for, and the row would appear to shrink
    # every time the page reloaded.
    requested = _f(requested_cash_out)
    # EXSTNGIMPL-359. Whether a REP ACTUALLY ASKED for this money, as opposed
    # to the block offering a default for them to work from. The portal wants
    # the default -- it is a prefill, and the rep edits it. A document a client
    # reads must not: "Additional Cash in This Offer" over a figure nobody
    # requested promises money that is not in the offer. Only 2 of 229,072
    # clients have a saved request today, so without this the row would print
    # on nearly every client in the book.
    requested_by_a_rep = requested > 0
    if requested > 0:
        extra_cash = requested
    else:
        extra_cash = _f(cd.get("extraCashWithScenario2"))
        if extra_cash <= 0:
            # EXSTNGIMPL-360 R1. Salvador on the ticket, resolving what "80% /
            # 100% of Estimated Home Value" meant:
            #
            #     additional = (LTVCAP x home value) - new loan
            #
            # i.e. the home value is measured against the PROGRAM'S ceiling,
            # not the whole house. Without the cap this offered a Conventional
            # borrower the equity between their 80% loan and 100% of their
            # home -- cash the product cannot lend them. Client 322445 was
            # shown $114,667.40 of "additional cash" on a loan already written
            # to the 80% maximum.
            #
            # No change for VA, whose cap is 1.0, so the 113,257 level-1
            # clients are untouched. It bites for the 80% products -- FHA among
            # them since ISA-08 (HUD's 80% cash-out cap).
            #
            # NOT a hardcoded 80/100 table: the cap comes from
            # max_ltv_cap_for_level(), so the field follows the ceiling the
            # loan is actually sized against and the two cannot drift. Zaur's
            # point on the ticket -- that FHA's cap is wrong and must be fixed
            # where FHA is really decided (the fha_calculations row) -- is
            # ISA-08: the overlay caps that row's base at 80% as well.
            #
            # EXSTNGIMPL-387 moved this arithmetic into
            # additional_cash_available() and pointed the books at it too, so
            # the portal block and the printed "estimated additional cash
            # available" row are the same number by construction rather than
            # by two copies of the same expression agreeing.
            extra_cash = additional_cash_available(
                home_value,
                cd.get("newLoanAmountGoodLoan"),
                max_ltv_cap=max_ltv_cap_for_level(fd.get("level")),
                senior_lien_balance=senior_lien_balance(fd),
            )

    # No offer rate (an unavailable quote): no payment is invented for the
    # cash either. This used to fall back to DEFAULT_BASE_RATE.
    rate = _f(cd.get("personalizedGoodloanRate") or cd.get("newRateGoodLoan"), 0.0)
    if rate > 1:
        rate = rate / 100.0
    if rate <= 0:
        rate = None
    term = int(_f(fd.get("newTermWithGoodloan"), DEFAULT_LOAN_TERM) or DEFAULT_LOAN_TERM)

    additional_payment = (
        additional_monthly_payment_from_cash(extra_cash, rate, term)
        if rate is not None
        else None
    )

    return _with_cash_display({
        "home_value": round(home_value, 2),
        # True only when a rep saved a request; see requested_by_a_rep.
        "additional_cash_is_requested": requested_by_a_rep,
        "additional_cash": round(extra_cash, 2),
        "additional_payment": additional_payment,
        "deferred_payments": round(two_deferred, 2),
        "escrow_refund": round(escrow_refund, 2),
        "deferred_and_escrow": round(deferred_and_escrow, 2),
        # Cash rows only. The estimated home value is the basis the cash is
        # measured against, not cash the client receives, and summing it made
        # the button read "Add $1,072,617 Cash" for a client whose home is
        # worth $836,000. It stays on screen as context.
        "total": round(extra_cash + deferred_and_escrow, 2),
        "rate": rate,
        "term": term,
        # The engine's payment for one dollar at this rate and term (P&I is
        # linear in the amount), so the page converts a typed amount without
        # an amortization formula of its own. None without a rate.
        "payment_per_dollar": (
            additional_monthly_payment_from_cash(1_000_000, rate, term) / 1_000_000
            if rate is not None
            else None
        ),
    })


def _with_cash_display(block):
    """The block plus ``display``: its dollar rows rounded once (figures.py),
    the total the sum of the rounded rows the accordion prints above it."""
    shown = {
        key: figures.money(block.get(key))
        for key in (
            "home_value",
            "additional_cash",
            "additional_payment",
            "deferred_payments",
            "escrow_refund",
        )
    }
    rows = [shown[key] for key in ("deferred_payments", "escrow_refund")]
    shown["deferred_and_escrow"] = sum(rows)
    shown["total"] = shown["deferred_and_escrow"] + (shown["additional_cash"] or 0)
    block["display"] = {k: "" if v is None else v for k, v in shown.items()}
    return block


# FHA annual MIP, from HUD Mortgagee Letter 2023-05 (effective 20 March 2023,
# still in force in 2026) -- supplied by jane on EXSTNGIMPL-293.


def fha_mip_loan_threshold(as_of: Optional[date] = None) -> float:
    """The base loan amount that splits the FHA annual MIP tables.

    ML 2023-05 "amends the Base Loan amount threshold used to establish MIP
    rates to the national conforming loan limit". Its table prints $726,200
    only because that was the 2023 limit; this used to hardcode that figure,
    so 2026 loans with a base between $726,200 and $832,750 (the 2026 limit)
    were charged the large-loan premium -- 70/75 bps instead of 50/55 on terms
    over 15 years.

    Read from the dated table in sales_app/loan_limits.py, the one the
    high-balance adjustment uses, so each year's change is one row there. The
    NATIONAL limit, as the letter says: no AK/HI/GU/VI baseline here.
    """
    return float(conforming_loan_limit(as_of=as_of))


# An original LTV at or below this gets 11 years of annual MIP; above it, the
# premium runs for the life of the loan (FHA case numbers from 3 June 2013).
FHA_MIP_ELEVEN_YEAR_LTV = 0.90

MIP_ELEVEN_YEARS = "11 years"
MIP_LIFE_OF_LOAN = "life of loan"


def fha_annual_mip_rate(
    base_loan_amount, ltv, term_months, as_of: Optional[date] = None
) -> tuple:
    """(annual MIP rate, how long it is charged) for one FHA loan.

    jane's chart on EXSTNGIMPL-293, transcribed row for row. Two axes decide
    the rate -- the base loan amount against the conforming limit, and the
    LTV -- and a third, the term, selects which of the two tables applies.
    ``as_of`` (default today) picks the year's conforming limit.

    THE BASE LOAN AMOUNT, NOT THE FINANCED ONE. jane: "Choose the MIP tier
    using the base loan amount, before the UFMIP is added. HUD doesn't count a
    financed UFMIP against FHA loan limits or LTV caps." The same rule already
    governs _ltv_basis_loan_amount a few hundred lines below, for the same
    reason: a financed premium must not push a borrower into a worse tier.

    Returns (None, None) when the inputs cannot decide a tier, rather than
    guessing a rate -- a wrong MIP is a wrong monthly payment on a quote.
    """
    try:
        base = float(base_loan_amount or 0)
        ratio = float(ltv or 0)
        term = int(term_months or 0)
    except (TypeError, ValueError):
        return None, None
    if base <= 0 or ratio <= 0 or term <= 0:
        return None, None

    big = base > fha_mip_loan_threshold(as_of)
    long_term = term > 180  # "longer than 15 years"

    if long_term:
        if not big:
            rate = 0.0050 if ratio <= 0.95 else 0.0055
        else:
            rate = 0.0070 if ratio <= 0.95 else 0.0075
        # Above 95% LTV the premium runs for the life of the loan whatever the
        # loan size; at or below, the 11-year rule turns on 90%.
        if ratio > 0.95:
            duration = MIP_LIFE_OF_LOAN
        else:
            duration = (
                MIP_ELEVEN_YEARS
                if ratio <= FHA_MIP_ELEVEN_YEAR_LTV
                else MIP_LIFE_OF_LOAN
            )
        return rate, duration

    # 15 years or less. The small-loan table has two bands, the large-loan
    # table three -- they are not the same shape, so they are written out
    # separately rather than folded together.
    if not big:
        if ratio <= 0.90:
            return 0.0015, MIP_ELEVEN_YEARS
        return 0.0040, MIP_LIFE_OF_LOAN
    if ratio <= 0.78:
        return 0.0015, MIP_ELEVEN_YEARS
    if ratio <= 0.90:
        return 0.0040, MIP_ELEVEN_YEARS
    return 0.0065, MIP_LIFE_OF_LOAN


def fha_upfront_mip(base_loan_amount) -> float:
    """The FHA UFMIP in dollars: a flat 1.75% of the base loan.

    jane: "The UFMIP is flat. It's 1.75% of the base loan amount for every FHA
    loan, regardless of credit, LTV or term. It's usually financed into the
    loan, like the VA funding fee, so it can be shown the same way."
    """
    base = _to_float_or_zero(base_loan_amount)
    if base <= 0:
        return 0.0
    return round(base * FHA_UFMIP_RATE, 2)


def fha_monthly_mip(base_loan_amount, annual_rate) -> float:
    """Monthly mortgage insurance in dollars.

    jane: "Multiply the base loan amount by the annual rate, then divide by 12.
    ... HUD technically calculates it on the average scheduled balance for each
    year, so the figure drops slightly over time, but this is a fine estimate
    for a Soft Pull page." Stated here so nobody later reports the drift as a
    defect.
    """
    base = _to_float_or_zero(base_loan_amount)
    rate = _to_float_or_zero(annual_rate)
    if base <= 0 or rate <= 0:
        return 0.0
    return round(base * rate / MONTHS_IN_YEAR, 2)


def _to_float_or_zero(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def fha_new_monthly_payment(amortized_payment: float, monthly_mip: float) -> float:
    """FHA new monthly payment = amortized P&I + monthly MIP.

    The amortized P&I is computed by calculate_payment_without_escrow on the
    UFMIP-financed FHA loan at the FHA rate. Monthly (annual) MIP is added on top
    and is NOT amortized, matching the back-end pipeline's FHA overlay.
    """
    return float(amortized_payment) + float(monthly_mip)


# Prepaid finance charges assumed for the APR: 4% of the base loan.
APR_CLOSING_COST_RATE = 0.04

# FHA monthly MIP charged for 11 years runs for this many payments.
MIP_ELEVEN_YEAR_PAYMENTS = 132


def annual_percentage_rate(
    amount_financed: float,
    monthly_payment: float,
    term_months: int,
    monthly_mip: float = 0.0,
    mip_months: int = 0,
):
    """APR (decimal) for a loan: the yearly rate, 12 x the monthly rate, at
    which the payments are worth exactly the amount financed (Reg Z appendix J,
    actuarial method).

    The payments are monthly_payment for term_months, plus monthly_mip for the
    first mip_months of them. None when the inputs cannot describe a loan.
    """
    try:
        financed = float(amount_financed)
        payment = float(monthly_payment)
        mip = float(monthly_mip or 0)
        n = int(term_months)
        k = max(0, min(int(mip_months or 0), n))
    except (TypeError, ValueError):
        return None
    if financed <= 0 or payment <= 0 or n <= 0:
        return None

    def present_value(rate):
        if rate < 1e-12:
            return payment * n + mip * k
        return payment * (1 - (1 + rate) ** -n) / rate + mip * (
            1 - (1 + rate) ** -k
        ) / rate

    if present_value(0.0) < financed:
        return None
    low, high = 0.0, 1.0
    for _ in range(200):
        mid = (low + high) / 2
        if present_value(mid) > financed:
            low = mid
        else:
            high = mid
    return (low + high) / 2 * 12


def total_payment_with_escrow(
    yearly_property_taxes: float,
    total_calculated_monthly_payment: float,
    yearly_insurance: float | None = None,
) -> tuple[float, float]:
    """
    Calculate the total monthly payment including escrow.

    :param yearly_property_taxes: Yearly property taxes to calculate the monthly escrow payment.
    :param total_calculated_monthly_payment: The total monthly payment without escrow.
    :param yearly_insurance: Yearly homeowners insurance amount (optional).
    :return: The total monthly payment including escrow.
    """
    escrow = escrow_calculation(
        yearly_property_taxes=yearly_property_taxes,
        yearly_insurance=yearly_insurance,
    )
    total_payment = float(total_calculated_monthly_payment) + float(escrow)
    return total_payment, escrow


def monthly_savings_without_taxes(
    previous_monthly_payment: float, new_monthly_payment: float
) -> float:
    """
    Calculate the monthly savings between the previous and new monthly payments.

    :param previous_monthly_payment: The previous monthly payment.
    :param new_monthly_payment: The new monthly payment.
    :return: The monthly savings.
    """
    monthly_savings = float(new_monthly_payment) - float(previous_monthly_payment)
    return -monthly_savings


def monthly_tax_savings(
    current_mortgage_balance: float,
    new_rate_with_goodloan: float,
    property_taxes: float,
) -> float:
    """
    Calculate the monthly tax savings.

    :param current_mortgage_balance: The current mortgage balance
    :param new_rate_with_goodloan: The new interest rate with good loan terms
    :param property_taxes: The property taxes
    :return: Monthly tax savings
    """
    current_mortgage_balance = float(current_mortgage_balance)
    new_rate_with_goodloan = float(new_rate_with_goodloan)
    property_taxes = float(property_taxes)

    tax_savings = (
        (
            min(current_mortgage_balance, MAX_MORTGAGE_DEDUCTION)
            * new_rate_with_goodloan
            + property_taxes
        )
        * TAX_SAVINGS_RATE
        / MONTHS_IN_YEAR
    )
    return tax_savings


def total_monthly_savings_with_tax(monthly_savings: float, tax_savings: float) -> float:
    """
    Calculate the total monthly savings including tax savings.

    :param monthly_savings: The monthly savings from refinancing
    :param tax_savings: The monthly tax savings
    :return: Overall monthly savings
    """
    overall_monthly_savings = monthly_savings + tax_savings
    return overall_monthly_savings


def calculate_total_interest_and_months_with_extra_payments(
    annual_interest_rate: float,
    loan_amount: float,
    total_periods: int,
    extra_payment: float,
    periods_per_year: int = 12,
) -> (float, int):
    """
    Calculate the total interest paid and the number of months to pay off the loan
    with extra payments each month.
    :param annual_interest_rate: Annual interest rate (decimal)
    :param loan_amount: The loan amount
    :param total_periods: Total number of periods (e.g., months)
    :param extra_payment: Extra payment made each month
    :param periods_per_year: Number of periods per year (12 for monthly payments)
    :return: Total interest paid and number of months to pay off the loan
    """

    if loan_amount == 0:
        return 0, 0
    if any(
        [
            loan_amount < 0,
            annual_interest_rate < 0,
            total_periods < 0,
            extra_payment < 0,
            periods_per_year < 0,
        ]
    ):
        return -1, -1

    period_interest_rate = annual_interest_rate / periods_per_year
    monthly_payment = calculate_payment_without_escrow(
        annual_interest_rate, loan_amount, total_periods, periods_per_year
    )
    # calculate_payment_without_escrow sizes a zero term as DEFAULT_LOAN_TERM,
    # so the cap must follow it: the scheduled payment alone retires the loan in
    # exactly this many periods, and extra payments only shorten that.
    max_periods = total_periods if total_periods > 0 else DEFAULT_LOAN_TERM

    if annual_interest_rate == 0:
        # ceil, not round(x + 0.5): round is banker's rounding, so $36,100
        # over 361 months gave 362. The tolerance absorbs float noise --
        # 100000 / (100000 / 360) is 360.00000000000006, which would otherwise
        # ceil to 361.
        return 0, math.ceil(
            loan_amount / (monthly_payment + extra_payment) - 1e-9
        )

    # ISA-05: interest accrues on the balance actually owed. The old loop
    # charged it on the *scheduled* balance -- the one with no extra payments
    # -- so every month after the first overstated interest, and the payoff
    # date, interest total, years saved and effective rate were all wrong
    # against the client. It also had no bound, which is why test_database hung.
    total_interest_paid = 0.0
    remaining_balance = float(loan_amount)
    months = 0
    while months < max_periods:
        interest_payment = remaining_balance * period_interest_rate
        principal_payment = min(
            monthly_payment + extra_payment - interest_payment, remaining_balance
        )
        remaining_balance -= principal_payment
        total_interest_paid += interest_payment
        months += 1
        if remaining_balance <= AMORTIZATION_BALANCE_EPSILON:
            return total_interest_paid, months

    # Not paid off within the term the payment was sized for: impossible with
    # extra_payment >= 0 unless the inputs are degenerate. Same sentinel as
    # bad input; months_as_years renders it as a dash.
    return -1, -1


def calculate_home_equity_created_monthly(
    loan_amount: float, remaining_term: int, savings_applied: float = 0
) -> float:
    """
    Calculate the average home equity created each month.

    This function computes the amount of home equity created on a monthly basis given the
    loan amount, the loan term, and any additional savings applied each month.

    Parameters:
    loan_amount (float): The total amount of the loan.
    remaining_term (int): The loan term in months.
    savings_applied (float): Additional savings applied each month (default is 0).

    Returns:
    float: The total amount of home equity created each month on average.
    """
    if loan_amount <= 0:
        return -1
    if remaining_term < 0:
        return -1

    if savings_applied < 0:
        return -1

    average_monthly_equity_created = loan_amount / remaining_term
    monthly_equity_created_with_savings = (
        average_monthly_equity_created - savings_applied
    )

    return monthly_equity_created_with_savings


def subject_property_mortgage_balance(financial_data: dict) -> float:
    """The lien on the home this deal is about, not the client's whole portfolio.

    calculate_soft_pull_totals (views.py:7088-7094) writes two consistent pairs:

      mortgageOverallBalance  = SUM over every mortgage tradeline  |  portfolio
      mortgageMonthlyPayment  = SUM over every mortgage tradeline  |
      ------------------------------------------------------------+-----------
      mortgageHighestBalance  = MAX over that same set             |  one loan
      mortgageHighestPayment  = MAX over that same set             |

    Use this wherever the result describes a single property -- equity in the
    home, principal built each month -- because the figures it is combined with
    (mortgageCurrentRate, mortgageTermLength, originalLoanDate) all describe one
    loan. Mixing the pairs computes a per-property number from a multi-property
    sum. 16,423 prod clients carry mortgage debt on more than one property.

    Use mortgageOverallBalance directly where the result really is about total
    debt (see _mortgage_balance, which sums mortgage + second + HELOC).

    EXSTNGIMPL-313 established the same rule for new-loan sizing; see
    client_types.py:153-166.

    Falls back to the portfolio total when the MAX is missing or zero. 4 prod
    rows have highest = 0 alongside a non-zero overall, and a further 138 have
    overall < highest, which a SUM can never be. Without the fallback those
    rows report the entire home value as equity -- a client who owes $300,000
    shown as owning the place outright.
    """
    highest = float(financial_data.get("mortgageHighestBalance") or 0)
    if highest > 0:
        return highest
    return float(financial_data.get("mortgageOverallBalance") or 0)


def date_difference_in_months(date_str: str) -> int:
    """
    Calculate the number of months between a given date and today's date.

    Parameters: date_str (str): The date in 'YYYYMMDD' format (or float string
        like '20200226.0' from DB, which is normalized to 8 digits).

    Returns:  int: The number of months between the given date and today's date.

    Raises:
    ValueError: If the given date is in the future.
    """
    if not date_str:
        logger.warning("Invalid date string received: empty or None")
        return None
    parsed = parse_date(date_str)
    if parsed is None:
        logger.warning(f"Invalid date string received: '{date_str}'")
        return None
    today = datetime.today()
    if parsed > today.date():
        return None
    return (today.year - parsed.year) * 12 + today.month - parsed.month


def calculate_the_remaining_term(
    difference_in_months: int, original_term: int = DEFAULT_LOAN_TERM
) -> int:
    """
    Calculate the remaining term of a loan.

    This function calculates the remaining term of a loan given the difference
    in months and the original term of the loan.

    Parameters:
    difference_in_months (int): The difference in months from the start date to the current date.
    original_term (int): The original term of the loan in months. (DEFAULT_LOAN_TERM is the default)

    Returns:
    int: The remaining term of the loan in months; 0 once the loan is past
    its term; None when the elapsed months are unknown or negative (a loan
    date in the future).

    ISA-06: this raised ValueError for anything past 360 elapsed months,
    whatever the loan's real term. UserFinancialStatus calls it unguarded, so
    every client whose loan date was over 30 years old got a 500 on their
    profile, book and letters -- and a 40-year loan was refused at year 31.
    """
    if original_term is None:
        original_term = DEFAULT_LOAN_TERM

    if difference_in_months is None or difference_in_months < 0:
        return None

    return max(original_term - difference_in_months, 0)


def future_value_monthly_investment(
    monthly_contribution: float,
    annual_return_decimal: float,
    years: int,
    pay_at_beginning: bool = False,
    periods_per_year: int = 12,
) -> float:
    """
    Future value from contributing a fixed amount every month.

    Returns 0 if contribution or years are non-positive.
    """
    P = float(monthly_contribution or 0)
    if P <= 0 or years <= 0:
        return 0.0

    r = float(annual_return_decimal or 0.0) / periods_per_year
    n = int(years) * periods_per_year
    if r == 0:
        fv = P * n
    else:
        growth = (1 + r) ** n
        fv = P * (growth - 1) / r
        if pay_at_beginning:
            fv *= (1 + r)
    return round(fv, 2)



def calculate_loan_term_for_specific_savings(
    mortgage_rate: float,
    loan_amount: float,
    yearly_property_taxes: float,
    current_total_payment: float,
    desired_savings: int = 0,
    yearly_insurance: float | None = None,
    include_escrow: bool = True,
) -> int:
    """
    Calculates the loan term required to achieve a desired monthly savings
    after factoring in escrow for yearly property taxes and insurance.

    Args:
        mortgage_rate (float): The annual mortgage interest rate.
        loan_amount (float): The total loan amount.
        yearly_property_taxes (float): The annual property tax amount.
        current_total_payment (float): The desired total monthly payment.
        desired_savings (int): The desired savings over the term
        yearly_insurance (float): The annual homeowners insurance amount (optional).
        include_escrow (bool): False for a loan that carries no escrow -- the
            level-4 home-equity loan, whose taxes and insurance stay with the
            first mortgage. escrow_calculation cannot express "none" itself:
            a zero insurance figure falls back to the $125/month default.

    Returns:
        Int: The number of months for the loan term if achievable, otherwise returns -1.
    """
    if loan_amount is None or loan_amount <= 0:
        return -1

    if current_total_payment <= 0:
        return -1

    for term in range(1, 600):
        # Calculate monthly payment without escrow
        payment_without_escrow = calculate_payment_without_escrow(
            annual_interest_rate=mortgage_rate,
            loan_amount=loan_amount,
            total_periods=term,
        )

        # Calculate monthly escrow payment (taxes + insurance)
        monthly_escrow = (
            escrow_calculation(yearly_property_taxes, yearly_insurance=yearly_insurance)
            if include_escrow
            else 0.0
        )

        total_calc_payment_with_escrow = float(payment_without_escrow) + float(
            monthly_escrow
        )

        if (
            float(current_total_payment) - float(total_calc_payment_with_escrow)
            > desired_savings
        ):
            return term

    return -1


def calculate_cash_and_term_for_specific_savings(
    mortgage_rate: float,
    current_loan_amount: float,
    yearly_property_taxes: float,
    current_total_payment: float,
    current_savings: float,
    home_value: float,
    max_ltv: float = 1,
    term_months: int = DEFAULT_LOAN_TERM,
    yearly_insurance: float | None = None,
    senior_lien_balance: float = 0.0,
    include_escrow: bool = True,
) -> Tuple[float, int, bool, float]:
    """
    Determine a cash-out amount and term reduction while preserving at least half of the existing savings.

    For the level-4 home-equity loan, pass the first mortgage as
    senior_lien_balance (max_ltv is then a combined LTV), include_escrow=False,
    and current_total_payment as the payments on the debts the loan pays off.

      1) Compute max cash available from LTV.
      2) If < $50k available -> (0, 0, False).
      3) Test candidate cash-out amounts at $50k, $75k, $100k, then every $25k up to the max, plus the exact max.
      4) For each candidate, compute new monthly total (P&I + escrow) and the resulting savings.
         Candidate is valid only if savings >= half of current_savings.
      5) Choose the valid candidate whose savings is closest to half (preferring larger cash if tied).
      6) Use that candidate's savings as the extra monthly payment to compute term reduction.

    Returns:
        (extra_cash, term_with_extra_savings, True, chosen_savings) if a valid candidate found, else (0, 0, False, 0).
        (-1, -1, False, -1) for invalid inputs.
    """
    # --- Validate & coerce ---
    try:
        mortgage_rate = float(mortgage_rate)
        current_loan_amount = float(current_loan_amount)
        yearly_property_taxes = float(yearly_property_taxes)
        current_total_payment = float(current_total_payment)
        current_savings = float(current_savings)
        home_value = float(home_value)
        max_ltv = float(max_ltv)
        term_months = int(term_months)
    except (TypeError, ValueError):
        return -1, -1, False, -1

    if any(
        x < 0
        for x in [
            mortgage_rate,
            current_loan_amount,
            yearly_property_taxes,
            current_total_payment,
            current_savings,
            home_value,
            max_ltv,
            term_months,
        ]
    ) or max_ltv > 1:
        return -1, -1, False, -1

    # --- Basic thresholds ---
    HALF_SAVINGS = current_savings / 2.0
    if HALF_SAVINGS >= current_total_payment:
        # Can't preserve half the savings if it's already >= current payment
        return -1, -1, False, -1

    # --- Escrow & LTV window ---
    monthly_escrow = (
        escrow_calculation(yearly_property_taxes, yearly_insurance=yearly_insurance)
        if include_escrow
        else 0.0
    )
    allowed_new_loan = max_ltv * home_value - float(senior_lien_balance or 0)
    if allowed_new_loan <= current_loan_amount:
        return 0, 0, False, 0

    max_cash_available = max(0.0, allowed_new_loan - current_loan_amount)
    MIN_CASH_OUT = 50_000.0
    if max_cash_available < MIN_CASH_OUT:
        return 0, 0, False, 0

    # --- Build candidate cash-out set: 50k, 75k, 100k, then every 25k up to max, plus exact max ---
    candidates = {50_000.0, 75_000.0, 100_000.0, max_cash_available}
    # add 25k steps from 125k up to floor(max/25k)*25k
    step = 25_000.0
    ck = 125_000.0
    while ck <= max_cash_available - 1e-6:
        candidates.add(ck)
        ck += step
    # filter any tiny floating-point overshoot and sort
    cand_list = sorted([c for c in candidates if c <= max_cash_available + 1e-6])

    # --- Helper: payment without escrow; -1 for a loan or term that cannot be priced ---
    def _pmt_no_escrow(rate_annual: float, principal: float, nper: int) -> float:
        if principal <= 0 or nper <= 0:
            return -1.0
        if abs(rate_annual) < 1e-12:
            return principal / nper
        return calculate_payment_without_escrow(
            annual_interest_rate=rate_annual,
            loan_amount=principal,
            total_periods=nper,
        )

    # --- Evaluate candidates ---
    best_choice = None  # tuple: (abs_diff_from_half, -cash_out, cash_out, savings, new_loan)
    for cash_out in cand_list:
        new_loan = current_loan_amount + cash_out
        # Monthly principal & interest
        pmt_no_esc = _pmt_no_escrow(mortgage_rate, new_loan, term_months)
        if pmt_no_esc <= 0:
            # If payment is non-positive here, skip as unrealistic
            continue
        new_total_payment = pmt_no_esc + monthly_escrow
        new_savings = current_total_payment - new_total_payment  # positive = actual savings

        # Must preserve at least half of the current savings
        if new_savings >= HALF_SAVINGS:
            # Ideal is to be as close as possible to half
            diff = abs(new_savings - HALF_SAVINGS)
            candidate_key = (diff, -cash_out, cash_out, new_savings, new_loan)
            if (best_choice is None) or (candidate_key < best_choice):
                best_choice = candidate_key

    if best_choice is None:
        # No candidate cash-out preserves >= half the savings
        return 0, 0, False, -1

    # --- Use the chosen candidate ---
    _, _, chosen_cash, chosen_savings, chosen_new_loan = best_choice
    # Compute term with extra payment = chosen_savings
    _, term_with_extra = calculate_total_interest_and_months_with_extra_payments(
        annual_interest_rate=mortgage_rate,
        loan_amount=chosen_new_loan,
        total_periods=term_months,
        extra_payment=chosen_savings,
    )

    return round(float(chosen_cash), 2), int(term_with_extra), True, chosen_savings


def how_many_days_one_dollar_saves(
    min_term: int, max_savings: float, max_term: int = DEFAULT_LOAN_TERM
) -> float:
    """
    Calculate how many days are saved from one dollar when put monthly into the loan.

    Args:
        min_term (int): The minimum term (in months).
        max_savings (float): The maximum savings amount.
        max_term (int, optional): The maximum term (in months). Defaults to DEFAULT_LOAN_TERM.

    Returns:
        float: The amount of days one dollar saves when put into paying off the loan.
    """
    if min_term < 0 or max_savings < 0:
        return -1

    min_term = int(min_term)

    one_dollar_saves = (max_term - min_term) * 30 / max_savings
    return one_dollar_saves


def each_day_reduction_saves_money(
    interest_over_30_years: float,
    interest_with_reinvestment: float,
    min_term: int,
    max_term: int = DEFAULT_LOAN_TERM,
) -> float:
    """
    Calculate the amount of money saved each day by reducing the term of a loan.

    Args:
        interest_over_30_years (float): The total interest paid over a 30-year term.
        interest_with_reinvestment (float): The total interest paid with reinvestment.
        min_term (int): The minimum term in months.
        max_term (int, optional): The maximum term in months. Defaults to DEFAULT_LOAN_TERM.

    Returns:
        float: The amount of money saved each day by reducing the loan term or -1 for invalid inputs.
    """
    # Check for None values
    if (
        interest_over_30_years is None
        or interest_with_reinvestment is None
        or min_term is None
        or max_term is None
    ):
        return -1

    # Validate numeric types
    try:
        interest_over_30_years = float(interest_over_30_years)
        interest_with_reinvestment = float(interest_with_reinvestment)
        min_term = int(min_term)
        max_term = int(max_term)
    except (TypeError, ValueError):
        return -1

    # Validate input ranges
    if min_term < 0 or max_term < 0:
        return -1
    if interest_over_30_years < 0 or interest_with_reinvestment < 0:
        return -1
    if min_term > max_term:
        return -1

    # Calculate the difference in interest between the 30-year term and the reinvestment scenario
    interest_difference = interest_over_30_years - interest_with_reinvestment

    # Calculate the difference in months between the maximum and minimum terms
    months_difference = max_term - min_term

    # Convert the months difference to years for precision
    years_difference = months_difference / 12.0

    # If there is no difference in years, return 0.0 because there's no term reduction
    if years_difference == 0:
        return 0.0

    # Calculate the money saved each day
    saved_money_per_day = interest_difference / (years_difference * 365)

    return saved_money_per_day


def potential_tax_benefit_starting_first_year(
    current_mortgage_balance: float,
    yearly_new_rate: float,
    yearly_property_taxes: float,
) -> float:
    """
    Calculate the potential tax benefit for the first year given the current mortgage balance,
    the new yearly interest rate, and yearly property taxes.

    Args:
        current_mortgage_balance (float): The outstanding balance of the current mortgage.
        yearly_new_rate (float): The new yearly interest rate as a decimal (e.g., 0.05 for 5%).
        yearly_property_taxes (float): The yearly property taxes.

    Returns:
        float: The potential tax benefit for the first year.
    """
    # Calculate the potential tax benefits
    potential_tax_benefits = float(current_mortgage_balance) * float(
        yearly_new_rate
    ) + float(yearly_property_taxes)

    return potential_tax_benefits


def interest_breakdown(balance: float,
                       annual_rate_percent: float,
                       days_in_month: int = 30) -> dict:
    """
    Interest portion for a given balance and APR.
    - monthly = balance * (APR/100) / 12
    - daily   = monthly / days_in_month   (simple 30-day month by your spec)
    - yearly  = monthly * 12

    Returns amounts rounded to 2 decimals (>=0).
    """
    B = max(float(balance or 0.0), 0.0)
    apr = max(float(annual_rate_percent or 0.0), 0.0)

    monthly = B * (apr / 100.0) / 12.0
    daily   = monthly / float(days_in_month)
    yearly  = monthly * 12.0

    return {
        "daily":   round(daily, 2),
        "monthly": round(monthly, 2),
        "yearly":  round(yearly, 2),
    }


def additional_monthly_contribution(
    monthly_savings: float,
    presentation_extra_payment: float,
    interest_rate: float,
    goodloan_amount: float,
    total_period_of_the_term: int,
) -> Tuple[int, float]:
    """
    Calculate the total interest and term duration with extra monthly contributions.

    Parameters
    ----------
    monthly_savings : float - The amount saved monthly.
    presentation_extra_payment : float - Additional monthly payment amount.
    interest_rate : float - Annual interest rate of the loan.
    goodloan_amount : float The - principal amount of the loan.
    total_period_of_the_term : int - Total term period of the loan in months.

    Returns
    -------
    Tuple[int, float]:
        - term_with_extra_payment (int): The term duration in months with extra payments.
        - interest_with_extra_payment (float): The total interest paid with extra payments.
    """
    extra_payment = monthly_savings + presentation_extra_payment

    (
        interest_with_extra_payment,
        term_with_extra_payment,
    ) = calculate_total_interest_and_months_with_extra_payments(
        annual_interest_rate=interest_rate,
        loan_amount=goodloan_amount,
        total_periods=total_period_of_the_term,
        extra_payment=extra_payment,
    )

    return term_with_extra_payment, interest_with_extra_payment


def additional_payment_shaves_off(
    term_with_reinvestment_of_savings: int,
    interest_with_reinvestment_of_savings: float,
    term_with_extra_payment: int,
    interest_with_extra_payment: float,
) -> Tuple[float, float]:
    """
    Calculate the reduction in loan term and interest with extra payments.

    Parameters
    ----------
    term_with_reinvestment_of_savings : int Term duration in months with reinvestment of savings.
    interest_with_reinvestment_of_savings : float Total interest paid with reinvestment of savings.
    term_with_extra_payment : int - Term duration in months with extra payments.
    interest_with_extra_payment : float - Total interest paid with extra payments.

    Returns
    -------
    Tuple[float, float]:
        - years_shaved_off (float): The number of years shaved off the loan term with extra
        payments.
        - interest_shaved_off (float): The amount of interest saved with extra payments.
    """
    years_shaved_off = round(
        (term_with_reinvestment_of_savings - term_with_extra_payment) / MONTHS_IN_YEAR,
        1,
    )
    interest_shaved_off = round(
        interest_with_reinvestment_of_savings - interest_with_extra_payment, 2
    )

    return years_shaved_off, interest_shaved_off


def convert_annual_to_monthly_rate(annual_rate: float) -> float:
    """
    Convert an annual interest rate to a monthly rate.

    Parameters
    ----------
    annual_rate : float
        Annual interest rate as a percentage.

    Returns
    -------
    float
        Monthly interest rate as a decimal.
    """
    return annual_rate / MONTHS_IN_YEAR / 100


def escrow_calculation(
    yearly_property_taxes: float,
    yearly_insurance: float | None = None,
    monthly_insurance: float = DEFAULT_MONTHLY_PROPERTY_INSURANCE,
) -> float:
    """
    Calculate the monthly escrow payment for property taxes and insurance.

    Parameters
    ----------
    yearly_property_taxes : float
        The yearly property taxes.
    yearly_insurance : float, optional
        The yearly homeowners insurance amount. If provided and positive,
        it will be converted to a monthly insurance amount and used instead
        of the default.
    monthly_insurance : float, optional
        The fallback monthly insurance payment (default is 125) used when
        yearly_insurance is not provided.

    Returns
    -------
    float
        The monthly escrow payment.
    """
    yearly_property_taxes = float(yearly_property_taxes or 0)
    monthly_from_taxes = yearly_property_taxes / MONTHS_IN_YEAR

    override_yearly = _to_float_or_none(yearly_insurance)
    if override_yearly is not None and override_yearly > 0:
        monthly_ins = override_yearly / MONTHS_IN_YEAR
    else:
        monthly_ins = float(monthly_insurance or 0)

    return monthly_from_taxes + monthly_ins


def calculate_remaining_interest(
    balance: Union[float, Decimal, None],
    monthly_payment: Union[float, Decimal, None],
    annual_rate: float = DEFAULT_ANNUAL_CAR_RATE,
) -> float:
    """
    Calculate the remaining interest on a loan.

    Parameters
    ----------
    balance : Union[float, Decimal, None]
        The balance of the loan.
    monthly_payment : Union[float, Decimal, None]
        The monthly payment.
    annual_rate : float, optional
        The annual interest rate (default is 6%).

    Returns
    -------
    float
        The remaining interest on the loan.
    """
    monthly_rate = convert_annual_to_monthly_rate(annual_rate)
    remaining_balance = float(balance or 0)
    monthly_payment = float(monthly_payment or 0)
    total_interest_to_be_paid = 0

    while remaining_balance > 0:
        interest_part = remaining_balance * monthly_rate
        principal_part = monthly_payment - interest_part
        total_interest_to_be_paid += interest_part

        if principal_part <= 0:
            return -1

        remaining_balance -= principal_part

        if remaining_balance < 0.001:
            remaining_balance = 0

    return total_interest_to_be_paid


def additional_cash_available(
    home_price,
    new_loan_amount,
    *,
    max_ltv_cap: float = 1.0,
    senior_lien_balance: float = 0.0,
) -> float:
    """Equity the program can still lend against once the new loan is written.

    EXSTNGIMPL-387. Salvador: "VA is inside the CAP, FHA is ON TOP."

        max(0, cap x home price - senior lien - new loan)

    The senior lien is the first mortgage a level-4 home-equity loan sits
    behind (see senior_lien_balance()); it is 0 for every product that pays
    the first mortgage off.

    Two things that were wrong before this existed:

    MEASURED ON THE LOAN, NOT ON new_ltv. The books used
    `max(0, cap - new_ltv) x home price`, and new_ltv is deliberately measured
    on the base loan BEFORE a financed fee (EXSTNGIMPL-384). So the figure
    counted the financed VA funding fee as equity still available to borrow --
    the total came out exactly one funding fee above the rows printed beside
    it, on every VA client sampled.

    FLOORED AT ZERO. FHA's UFMIP is financed ON TOP of the capped base, so an
    FHA loan legitimately exceeds the home value and the subtraction goes
    negative -- around 4% of FHA files, as far as -$51,587. A client has no
    negative amount of cash available; they have none, which is $0.

    The floor is on the DISPLAY only. Nothing here resizes a loan: FHA's base
    is still capped with the UFMIP above it, per Salvador's rule.
    """
    try:
        home_price = float(home_price or 0)
        new_loan_amount = float(new_loan_amount or 0)
    except (TypeError, ValueError):
        return 0.0
    if home_price <= 0:
        return 0.0
    try:
        max_ltv_cap = float(max_ltv_cap)
    except (TypeError, ValueError):
        max_ltv_cap = 1.0
    if not (0 < max_ltv_cap <= 1):
        max_ltv_cap = 1.0
    senior = float(senior_lien_balance or 0)
    return round(max(0.0, max_ltv_cap * home_price - senior - new_loan_amount), 2)


def calculate_total_cash_available(
    total_non_mortgage_debt,
    *,
    new_loan_amount,
    home_price,
    max_ltv_cap: float = 1.0,
    senior_lien_balance: float = 0.0,
) -> float:
    """The debt a GoodLoan clears, plus the equity still available on top.

    EXSTNGIMPL-387: derived from additional_cash_available rather than
    recomputed, so the two cannot drift. The old version took an `ltv` and
    reached the same answer a different way, which is how they came to differ
    by a funding fee.

    KEYWORD-ONLY on purpose. The second positional parameter used to be an LTV
    ratio and is now a dollar amount, same arity. A stale caller passing 0.75
    would have got back roughly the whole home value in silence; now it raises.

    NOT the sum of the rows as the BOOK prints them. views.py lists
    nonMortgageBalance in BOOK_CURRENT_STATE_CALCULATED_KEYS, so the book
    substitutes the full checked-plus-unchecked debt for it while this total
    and additional_cash_available stay included-only. For a client with
    unchecked debt the book's total therefore does not equal the two rows
    above it. That predates 387 and is not fixed here.

    Returns:
        float: Total cash available, or -1 if the debt is negative.
    """
    try:
        if total_non_mortgage_debt < 0:
            logging.error("Total non-mortgage debt is negative.")
            return -1
        home_price = float(home_price or 0)
        if home_price <= 0:
            logging.error(f"Invalid home price: {home_price}. Must be positive.")
            return total_non_mortgage_debt

        additional = additional_cash_available(
            home_price,
            new_loan_amount,
            max_ltv_cap=max_ltv_cap,
            senior_lien_balance=senior_lien_balance,
        )
        return round(total_non_mortgage_debt + additional, 2)

    except (ValueError, TypeError) as e:
        logging.error(f"Error calculating total cash available: {e}")
        return -1


def _months_to_ym_str(months: int | None) -> str | None:
    if months is None:
        return None
    y, m = divmod(int(months), 12)
    return f"{y} years {m} months"

def amortization_milestones_by_principal(
    principal: float,
    annual_rate_decimal: float,
    monthly_payment: float,
    extra_payment: float = 0.0,
    max_months_cap: int = 1200,
) -> dict:
    """
    Milestones for 1/3 and 2/3 of principal paid, plus segment durations
    and remaining balances at those segment ends.
    """
    P0 = float(principal or 0.0)
    if P0 <= 0:
        return {
            "termUsed": 0,
            "milestones": {
                "oneThird":  {"month": None, "asYearsMonths": None, "remainingBalance": None},
                "twoThirds": {"month": None, "asYearsMonths": None, "remainingBalance": None},
                "paidOff":   {"month": 0,    "asYearsMonths": "0 years 0 months"},
            },
            "durations": {
                "firstThirdMonths": 0, "firstThirdAsYearsMonths": "0 years 0 months",
                "secondThirdMonths": 0, "secondThirdAsYearsMonths": "0 years 0 months",
                "finalThirdMonths": 0, "finalThirdAsYearsMonths": "0 years 0 months",
                "overallMonths": 0, "overallAsYearsMonths": "0 years 0 months",
            },
            "balancesAtSegments": {
                "afterFirstThird": None,
                "afterSecondThird": None,
                "afterFinalThird": 0.0,
            },
        }

    r_m = float(annual_rate_decimal or 0.0) / 12.0
    pay = float(monthly_payment or 0.0)
    extra = max(float(extra_payment or 0.0), 0.0)

    if r_m > 0 and pay <= P0 * r_m and extra <= 0:
        return {
            "termUsed": None,
            "milestones": {
                "oneThird":  {"month": None, "asYearsMonths": None, "remainingBalance": None},
                "twoThirds": {"month": None, "asYearsMonths": None, "remainingBalance": None},
                "paidOff":   {"month": None, "asYearsMonths": None},
            },
            "durations": {
                "firstThirdMonths": None, "firstThirdAsYearsMonths": None,
                "secondThirdMonths": None, "secondThirdAsYearsMonths": None,
                "finalThirdMonths": None, "finalThirdAsYearsMonths": None,
                "overallMonths": None, "overallAsYearsMonths": None,
            },
            "balancesAtSegments": {
                "afterFirstThird": None,
                "afterSecondThird": None,
                "afterFinalThird": None,
            },
        }

    target1, target2 = P0 / 3.0, 2.0 * P0 / 3.0

    remaining = P0
    m = 0

    one_m = two_m = payoff_m = None
    one_bal = two_bal = None

    while remaining > 0 and m < max_months_cap:
        m += 1
        # ISA-05: interest on the balance actually owed, not the scheduled one.
        interest = remaining * r_m
        principal_payment = min(pay + extra - interest, remaining)

        if principal_payment <= 0:
            break

        remaining -= principal_payment
        if remaining <= AMORTIZATION_BALANCE_EPSILON:
            remaining = 0.0

        cum_principal = P0 - remaining

        if one_m is None and cum_principal >= target1:
            one_m = m
            one_bal = round(remaining, 2)
        if two_m is None and cum_principal >= target2:
            two_m = m
            two_bal = round(remaining, 2)
        if remaining <= 0 and payoff_m is None:
            payoff_m = m
            break

    first_third = one_m
    second_third = (two_m - one_m) if (two_m and one_m) else None
    final_third = (payoff_m - two_m) if (payoff_m and two_m) else None

    return {
        "termUsed": payoff_m,
        "milestones": {
            "oneThird":  {"month": one_m, "asYearsMonths": _months_to_ym_str(one_m), "remainingBalance": one_bal},
            "twoThirds": {"month": two_m, "asYearsMonths": _months_to_ym_str(two_m), "remainingBalance": two_bal},
            "paidOff":   {"month": payoff_m, "asYearsMonths": _months_to_ym_str(payoff_m)},
        },
        "durations": {
            "firstThirdMonths": first_third,
            "firstThirdAsYearsMonths": _months_to_ym_str(first_third),
            "secondThirdMonths": second_third,
            "secondThirdAsYearsMonths": _months_to_ym_str(second_third),
            "finalThirdMonths": final_third,
            "finalThirdAsYearsMonths": _months_to_ym_str(final_third),
            "overallMonths": payoff_m,
            "overallAsYearsMonths": _months_to_ym_str(payoff_m),
        },
        "balancesAtSegments": {
            "afterFirstThird": one_bal,
            "afterSecondThird": two_bal,
            "afterFinalThird": 0.0 if payoff_m else None,
        },
    }

def fico_score_skyrocket(
    fico_score: int,
) -> int:
    """
    Calculate the potential future FICO score after consolidating all debts and refinancing.

    Parameters
    ----------
    fico_score : int
        The current FICO score.

    Returns
    -------
    int
        The potential future FICO score.
    """
    if fico_score < 660:
        return 720
    if fico_score < 700:
        return 740
    if fico_score < 730:
        return 760

    return fico_score + 10


def get_cpi_data_for_year(year):
    """
    Fetch CPI data for all categories for a specific year from the 'cpi_data' table.
    If data for the requested year is not available, fetches data for the closest available year.
    Args:
        year (int): The year for which to fetch the CPI values.
    Returns:
        dict: A dictionary containing CPI values for all categories.
    """
    try:
        year = int(year)
    except (ValueError, TypeError):
        logging.error(f"Invalid year '{year}'. Year must be an integer.")
        return None

    if len(str(year)) != 4:
        logging.error(f"Invalid year '{year}'. Year must be a 4-digit integer.")
        return None

    cpi_entry = CPIData.objects.filter(year=year).first()
    if not cpi_entry:
        # Find the closest available year
        cpi_entry = (
            CPIData.objects.all()
            .annotate(year_diff=Abs(F("year") - year))
            .order_by("year_diff")
            .first()
        )
        if cpi_entry:
            logging.info(
                f"No CPI data for year {year}. Using data from closest available year {cpi_entry.year}."
            )
        else:
            logging.warning("No CPI data found in the database.")
            return None

    return {
        "year": cpi_entry.year,
        "housing": cpi_entry.housing,
        "auto": cpi_entry.auto,
        "food": cpi_entry.food,
        "energy": cpi_entry.energy,
    }

def projected_balance(principal: float,
                     annual_rate_pct: float,
                     monthly_pmt: float,
                     months: int) -> float:
    """Remaining balance after `months` of level payments."""
    if principal <= 0:
        return 0.0
    monthly_rate = (annual_rate_pct/100) / 12
    balance = principal
    for _ in range(int(months)):
        balance = balance * (1 + monthly_rate) - monthly_pmt
        if balance <= 0:
            return 0.0
    return max(balance, 0.0)

def determine_possible_disability(purchase_price, original_loan_amount):
    """Determine if a disability claim is possible based on loan data.

    Compares the purchase price and original loan amount and returns "Possible"
    if both values are greater than zero and within 2% of each other. Otherwise,
    returns "Not Identified".

    Args:
        purchase_price (float or Decimal or None): The original purchase price of
            the home.
        original_loan_amount (float or Decimal or None): The original loan amount
            for the mortgage.

    Returns:
        str: "Possible" if the values are close, otherwise "Not Identified".
    """

    try:
        purchase_price = float(purchase_price or 0)
        original_loan_amount = float(original_loan_amount or 0)
    except (TypeError, ValueError):
        return "Not Identified"

    max_amount = max(purchase_price, original_loan_amount)
    if max_amount <= 0:
        return "Not Identified"

    difference_ratio = abs(purchase_price - original_loan_amount) / max_amount
    return "Possible" if difference_ratio <= 0.02 else "Not Identified"



def calculate_inflation(cpi_previous, cpi_current):
    """
    Calculates the inflation rate between two CPI values.

    Args:
        cpi_previous (float): The CPI value from the previous year.
        cpi_current (float): The CPI value from the current year.

    Returns:
        str: The inflation rate as a percentage string (e.g., '2.5%'), or -1 if calculation is not possible.
    """
    if cpi_previous is None or cpi_current is None or cpi_previous == 0:
        return -1
    try:
        cpi_previous = float(cpi_previous)
        cpi_current = float(cpi_current)
        inflation_rate = ((cpi_current - cpi_previous) / cpi_previous) * 100
        return f"{round(inflation_rate, 2)}%"
    except (ValueError, TypeError, ZeroDivisionError) as e:
        logging.error(f"Error calculating inflation: {e}")
        return -1


class UserFinancialStatus:
    """Represents the financial status of a user."""

    def __init__(
        self,
        data,
        bankcard_balance=None,
        second_mortgage_balance=None,
        second_mortgage_monthly_payment=None,
        second_mortgage_current_rate=None,
        second_mortgage_term_length=None,
        consolidate_student_loans=False,
        heloc_balance=None,
        non_mortgage_heloc_balances=None,
        heloc_payment=None,
        all_balances=None,
        title_heloc_line=None,
        title_junior_line=None,
        title_on_file=False,
        title_improvement_value=None,
        title_second_mortgage=None,
        mortgage_secondary_number=None,
        quoted_loan_amount=None,
        quoted_rate=None,
        base_rate_override=None,
        requested_cash_out=None,
        home_market_value_source=None,
        disability_verified=None,
        va_benefit_used_before_value=None,
        va_funding_fee_exempt=None,
        property_tax_exempt=None,
        insurance_escrowed=None,
        mortgage_current_rate_imputed=None,
        original_loan_date_imputed=None,
        heloc_exclude_ids=frozenset(),
    ):
        """Initialize user and financial data from the database.

        Args:
            data (list): Data fetched from the database.
            bankcard_balance: real dollar bankcard balance (Experian BC16), read
                by name from the new financial_status.bankcard_balance column and
                passed in explicitly (data[36] is the legacy trade COUNT, BC01).
                None when the column is NULL (row not yet re-enriched) -> the
                export field is None and split_revolving falls back to status-quo.
            second_mortgage_*: read by name from financial_status (EXSTNGIMPL-259).
                Positional data[56–59] is a fallback for hand-built test arrays only.
            consolidate_student_loans: whether the rep opted this client's
                student loans into the consolidation. Defaults False -- a
                recorded student loan is not one the client wants refinanced.
            heloc_balance: real dollar HELOC balance (EXSTNGIMPL-314), read by
                name from financial_status.heloc_balance; None when not backfilled.
            non_mortgage_heloc_balances: raw NULL-preserving value for
                financial_status.non_mortgage_heloc_balances. Positional data[22]
                is normalized to 0 in views and cannot distinguish NULL from zero.
            title_second_mortgage: the title's second mortgage, priced
                (title_second_mortgage.TitleSecondMortgage), or None. Replaces
                modeled debt up to its balance; see
                title_second_mortgage_replacing_debt.
            mortgage_secondary_number: the bureau's count of second liens, by
                name. A file that counts one already carries it.
            mortgage_current_rate_imputed, original_loan_date_imputed: the
                pipeline's Step 5.8 flags, by name. TRUE means the value was
                manufactured from a median. Only the IRRRL net tangible benefit
                test reads them (ISA-07), to say which of its inputs are
                estimates.
            heloc_exclude_ids: soft-pull HELOC rows on another property that
                the plan leaves out (views.other_property_liens), read as
                unticked.
        """
        def _to_float(v):
            return float(v) if v not in (None, "") else None

        def _named_or_positional(named_value, index, default=0):
            if named_value is not None:
                return float(named_value or 0)
            if len(data) > index:
                return data[index] if data[index] not in (None, "") else default
            return default

        # EXSTNGIMPL-293 follow-up: the VA funding fee waiver. Only the
        # financial_status column counts, because only it records that a rep
        # CONFIRMED the disability with the client. The calculated "Possible"
        # is a guess from purchase price against original loan and must never
        # waive a fee. Read by name for the same reason quoted_loan_amount is:
        # the value it used to read did not exist in financial_data at all.
        # EXSTNGIMPL-384 widened this from "has a disability been verified"
        # to "does this veteran owe a fee at all", because the VA lists five
        # grounds and we recorded one. Still read BY NAME, never positionally,
        # for the reason below.
        # A homestead tax exemption a rep confirmed (escrow check) is a 100%
        # P&T rating, which is disability compensation: the fee is waived too.
        self._property_tax_exempt = str(property_tax_exempt or "").strip().lower() == "yes"
        self._insurance_escrowed = str(insurance_escrowed or "").strip().lower() != "no"
        self._disability_verified = va_funding_fee_waived(
            "yes" if self._property_tax_exempt else disability_verified, va_funding_fee_exempt
        )
        # True, False, or None for "nobody has recorded it", which charges the
        # higher of the two cash-out rates.
        self._va_benefit_used_before = va_benefit_used_before(
            va_benefit_used_before_value
        )

        _bankcard_balance = _to_float(bankcard_balance)
        # Read by name, never positionally: a quote is entered per client and
        # must not depend on the fragile data[] index map. None => derive.
        self._quoted_loan_amount = _to_float(quoted_loan_amount)
        self._quoted_rate = _to_float(quoted_rate)
        # This client's own base rate (a fraction), from
        # ClientBaseRateOverride. None => price off the product's base rate.
        self._base_rate_override = _to_float(base_rate_override)
        # Cash the rep asked for on the Soft pull page. Financed on top of the
        # debt the loan consolidates. Clamped at 0: a stray minus sign must
        # never shrink the loan.
        self._requested_cash_out = max(0.0, _to_float(requested_cash_out) or 0.0)
        # 'manual' => a human typed home_market_value and it beats the vendor
        # AVM. Read by name; see the precedence note where it is applied.
        self._home_market_value_source = (
            str(home_market_value_source).strip().lower()
            if home_market_value_source
            else None
        )
        self.consolidate_student_loans = bool(consolidate_student_loans)
        # A BooleanField, but read defensively: an exported row carries the
        # strings "true"/"false", and bool("false") is True.
        self._mortgage_current_rate_imputed = _flag_is_true(mortgage_current_rate_imputed)
        self._original_loan_date_imputed = _flag_is_true(original_loan_date_imputed)

        # Assumed inputs (Salvador, 2026-10-19). Unlike a missing home value or
        # base rate, these do not make the quote unavailable: the quote is
        # priced on a stated stand-in and the input is flagged "assumed" on the
        # profile, in Data Validation and in calculatedData.quoteAssumedInputs.
        #   * FICO: no usable score (NULL read as 0, -1, out of range) prices at
        #     620. Never written back to users.fico; see sales_app/fico_sync.py.
        #   * mortgage term / GoodLoan term: NULL read as 0 is 360 months. A 0
        #     term zeroed the current mortgage's interest and made the
        #     remaining term negative.
        # Copied first: the caller's list is not ours to change.
        data = list(data)
        self.quote_assumed_inputs = {}
        if not (is_known_positive(data[11]) and FICO_MIN_SCORE <= float(data[11]) <= FICO_MAX_SCORE):
            data[11] = ASSUMED_FICO
            self.quote_assumed_inputs["fico"] = ASSUMED_FICO
        for _idx, _key in ((32, "mortgageTermLength"), (48, "newTermWithGoodloan")):
            if len(data) > _idx and not is_known_positive(data[_idx]):
                data[_idx] = DEFAULT_LOAN_TERM
                self.quote_assumed_inputs[_key] = DEFAULT_LOAN_TERM

        self.user_data = {
            "userId": data[0],
            "firstName": data[1],
            "lastName": data[2],
            "email": data[4],
            "phoneNumber": data[5],
            "birthYearMonth": data[6],
            "address": data[7],
            "state": data[8],
            "zip": data[9],
            "city": data[10],
            "fico": data[11],
        }

        fm_rows = list(
            FinancialMetrics.objects
            .filter(user_id=self.user_data["userId"])
            .values_list(
                "metrics_id",
                "open_accounts_count",
                "credit_card_utilization",
                "debt_to_income",
                "public_records_collections",
                "refinance_count",
            )
            .order_by("metrics_id")
        )
        self.financial_metrics_rows = [
            {"metricsId": mid, "openAccountsCount": open_accts}
            for (mid, open_accts, cc_util, dti, pub_rec, refi) in fm_rows
        ]

        self.open_accounts_counts = [
            open_accts for (_, open_accts, _, _, _, _) in fm_rows
        ]

        self.financial_metrics_dupes = len(fm_rows) > 1

        self.open_accounts_count = next(
            (row[1] for row in reversed(fm_rows) if row[1] is not None),
            None,
        )

        self.credit_card_utilization = next(
            (row[2] for row in reversed(fm_rows) if row[2] is not None),
            None,
        )

        self.debt_to_income = next(
            (row[3] for row in reversed(fm_rows) if row[3] is not None),
            None,
        )

        self.public_records_collections = next(
            (row[4] for row in reversed(fm_rows) if row[4] is not None),
            None,
        )

        self.refinance_count = next(
            (row[5] for row in reversed(fm_rows) if row[5] is not None),
            None,
        )

        # EXSTNGIMPL-160 part A: we hold two start dates for one mortgage --
        # data[29] is title (when it was recorded), data[30] is credit (when it
        # was originated). Where they are irreconcilable the credit date wins,
        # but only where the client's own balance backs it. Resolved once here
        # so display, term and age cannot drift apart.
        #
        # The rate passed in is deliberately the RAW column rather than the
        # era-resolved one: an imputed rate would be adjudicating a date with a
        # number we invented. A client with no usable rate simply gets "review".
        self.effective_loan_date, self.loan_date_verdict = resolve_effective_loan_date(
            title_loan_date=data[29],
            credit_loan_date=data[30] if len(data) > 30 else None,
            loan_amount=data[24],
            annual_rate_pct=data[31],
            term_months=data[32],
            current_balance=data[23],
        )
        if self.loan_date_verdict == "corrected":
            logger.warning(
                "loan date %s is not supported by the balance; using the "
                "originated date %s instead",
                data[29],
                self.effective_loan_date,
            )

        # ISA-07: whether the current rate the IRRRL test compares against is
        # one we made up -- the pipeline's median (Step 5.8) or the era
        # fallback resolve_unknown_mortgage_rate substitutes for a missing one.
        self._current_rate_estimated = self._mortgage_current_rate_imputed or (
            resolve_unknown_mortgage_rate(data[31], data[29]) is not data[31]
        )

        # Format originalLoanDate from YYYYMMDD to YYYY-MM-DD. views.py restores
        # this field by name afterwards (the positional list turns a NULL one
        # into the integer 0); both go through the same formatter so the two
        # paths cannot drift.
        original_loan_date = format_loan_date(self.effective_loan_date)

        # Precedence: rep entry > vendor AVM > stored pipeline value.
        #
        # The vendor AVM is a better DEFAULT than a pipeline placeholder (356150
        # carried an exact $1,000,000 against a measured $836,000), which is why
        # it is preferred -- but it is only a default. This used to be
        # `property_estimated_value(...) or data[15]`, i.e. the vendor always
        # won, so a rep could edit the field, watch it save, and have every
        # figure keep ignoring it. Typing 1,250,000 or 700,000 both rendered
        # 836,000 and left cash available unmoved.
        #
        # A human entry cannot be inferred from the column -- a placeholder and
        # a considered value look identical there -- so it is recorded
        # explicitly in home_market_value_source. Everything downstream (LTV,
        # the new rate, cash available, the equity split) reads this one figure.
        if self._home_market_value_source == MANUAL_SOURCE:
            home_market_value = data[15]
        else:
            home_market_value = property_estimated_value(data[13]) or data[15]

        # CALC-09: what this quote is missing, decided on the raw inputs before
        # any arithmetic. A NULL arrives here as 0 and the pipeline's "could
        # not determine" as -1; both are unknown, and an unknown home value is
        # carried as 0.0 so no figure below is built on a negative value.
        self.quote_unavailable_inputs = quote_unavailable_reasons(
            home_market_value, data[11], self._quoted_rate
        )
        if not is_known_positive(home_market_value):
            home_market_value = 0.0

        self.financial_data = {
            "financialStatusId": data[12],
            "userId": data[13],
            "homeMarketValue": home_market_value,
            "purchasePrice": data[16],
            "propertyTaxes": data[17],
            "homeownersInsuranceAnnual": data[51] if len(data) > 51 else 0,
            "purchaseDate": data[18],
            "monthlyPayment": data[20],
            "currentBalances": data[21],
            "nonMortgageHelocBalances": data[22],
            "mortgageOverallBalance": data[23],
            "originalLoanAmount": data[24],
            "lender": data[25],
            "mortgageHighestBalance": data[26],
            "mortgageMonthlyPayment": data[27],
            "mortgageHighestPayment": data[28],
            "originalLoanDate": original_loan_date,
            # Internal marker, never rendered -- provenance.resolve reads it to
            # dot a substituted or contradicted date. Same shape as
            # lenderSource. See EXSTNGIMPL-160 part A.
            "loanDateVerdict": self.loan_date_verdict,
            # EXSTNGIMPL-315: the column still fills with -1 on every ingest, so
            # the sentinel is resolved here rather than relying on the backfill.
            "mortgageCurrentRate": resolve_unknown_mortgage_rate(data[31], data[29]),
            "mortgageTermLength": data[32],
            "revolvingDebt": data[34],
            "revolvingDebtMonthlyPayment": data[35],
            "bankcardTradeBalance": _bankcard_balance,  # BC16 dollars (new col); None -> status-quo
            "installmentDebt": data[38],
            "installmentDebtWoStudentDebt": data[39],
            "installmentTotalMonthlyPayment": data[40],
            "installmentEstimatedMonthlyPayment": data[41],
            "autoLoanTotalBalance": data[43],
            "autoLoanMaxPayment": data[44],
            "autoLoanMaxPayment2": data[45],
            "studentLoanBalance": data[46],
            "studentLoanPayment": data[47],
            "consolidateStudentLoans": self.consolidate_student_loans,
            "newTermWithGoodloan": data[48],
            "spouseName": data[49],
            "level": data[50],
            "campaignDate": data[52] if len(data) > 52 else None,
            "secondMortgageBalance": _named_or_positional(second_mortgage_balance, 56),
            "secondMortgageMonthlyPayment": _named_or_positional(second_mortgage_monthly_payment, 57),
            "secondMortgageCurrentRate": _named_or_positional(second_mortgage_current_rate, 58),
            "secondMortgageTermLength": _named_or_positional(second_mortgage_term_length, 59),
        }

        # logging.info("Fin dataset:  %s", self.financial_data)

        if not self.financial_data.get("studentLoanBalance"):
            self.financial_data["studentLoanBalance"] = 0
        if not self.financial_data.get("studentLoanPayment"):
            self.financial_data["studentLoanPayment"] = 0

        # EXSTNGIMPL-325 A11 for every file, not just soft-pull saves: refuse a
        # payment against a zero balance before any total reads it. A possible
        # pair is left exactly as it is, so a sound file is untouched. Runs
        # before the HELOC residual, which reads monthlyPayment.
        payment_gate = gate_financial_data_payments(self.financial_data)
        if payment_gate:
            logger.info(
                "payment gate for user %s: %s", self.user_data["userId"], payment_gate
            )

        # A confirmed homestead exemption: no property tax in the new escrow or
        # the write-offs. The billed figure is kept for the page to show.
        self.financial_data["propertyTaxExempt"] = self._property_tax_exempt
        self.financial_data["propertyTaxesBilled"] = self.financial_data.get("propertyTaxes")
        if self._property_tax_exempt:
            self.financial_data["propertyTaxes"] = 0

        # Homeowners insurance. A premium on file wins. A blank one -- NULL
        # reads as 0 positionally, and nobody insures a house for $0 -- is
        # modeled from the state and the dwelling (insurance_model); only when
        # that can't be done does escrow fall back to the flat default. The
        # pages show which, instead of a $0.00 the quote never used.
        try:
            _on_file = float(self.financial_data.get("homeownersInsuranceAnnual") or 0)
        except (TypeError, ValueError):
            _on_file = 0.0
        self.insurance_model = None
        if _on_file <= 0 and getattr(settings, "INSURANCE_MODEL_ENABLED", True):
            self.insurance_model = modeled_insurance(
                self.user_data.get("state"),
                self.financial_data.get("homeMarketValue"),
                title_improvement_value,
            )
        if _on_file > 0:
            self.insurance_annual, _source = _on_file, "file"
        elif self.insurance_model is not None:
            self.insurance_annual, _source = self.insurance_model.annual, "modeled"
        else:
            self.insurance_annual, _source = DEFAULT_MONTHLY_PROPERTY_INSURANCE * 12, "default"
        self.financial_data["homeownersInsuranceAnnual"] = _on_file if _on_file > 0 else None
        self.financial_data["homeownersInsuranceUsed"] = self.insurance_annual
        self.financial_data["homeownersInsuranceSource"] = _source
        self.financial_data["homeownersInsuranceModel"] = (
            None if self.insurance_model is None else {
                "state": self.insurance_model.state,
                "coverage": self.insurance_model.coverage,
                "coverageBasis": self.insurance_model.coverage_basis,
                "naicPremium": self.insurance_model.naic_premium,
                "factor": self.insurance_model.factor,
                "factorBasis": self.insurance_model.factor_basis,
                "naicYear": 2023,
            }
        )

        (
            soft_pull_heloc_balance,
            soft_pull_heloc_payment,
            heloc_provenance,
            heloc_source,
        ) = resolve_heloc_totals_with_source(
            self.financial_data,
            self.user_data["userId"],
            heloc_balance_column=heloc_balance,
            non_mortgage_heloc_balances_raw=non_mortgage_heloc_balances,
            heloc_payment_column=heloc_payment,
            heloc_exclude_ids=heloc_exclude_ids,
            # all_balances by NAME: the positional list turns NULL into 0.
            bureau_equity=bureau_home_equity(
                self.user_data["userId"],
                all_balances,
                self.financial_data.get("mortgageOverallBalance"),
                self.financial_data.get("revolvingDebt"),
                self.financial_data.get("installmentDebt"),
                self.financial_data.get("autoLoanTotalBalance"),
            ),
            # The title's line (PropertyRecord.heloc_amount), by name.
            title_heloc=title_heloc_in_revolving(
                self.user_data["userId"],
                title_heloc_line,
                self.financial_data.get("revolvingDebt"),
                self.financial_data.get("revolvingDebtMonthlyPayment"),
                _bankcard_balance,
            ),
            # Every open second lien the title records, not only the credit line.
            title_heloc_mortgage=title_heloc_in_mortgage(title_junior_line, self.financial_data),
        )
        self.financial_data["helocSource"] = heloc_source

        # A HELOC a rep stated is added to the mortgage side below, but the
        # bureau revolving aggregate (REV16, and REV24 for its payment) already
        # carries it. Left there, it counts twice in total debt, the payoff, the
        # new loan and cash available. Take it back out of revolving here, once,
        # so every figure read off revolvingDebt below agrees.
        #
        # For a stated HELOC ("measured") with the card balance, and below for
        # the bureau HELOC recovered from all_balances with the payment. Not for
        # the nmh residual: it is by construction the part of
        # non_mortgage_heloc_balances revolving does NOT cover. And only while revolving is the bureau aggregate: itemized
        # soft-pull revolving rows are cards, because Pre-Fi files home-equity
        # lines as their own heloc rows (utils/prefi/mapping.py).
        self.financial_data["revolvingDebtReported"] = self.financial_data["revolvingDebt"]
        self.financial_data["revolvingDebtMonthlyPaymentReported"] = (
            self.financial_data["revolvingDebtMonthlyPayment"]
        )
        self.financial_data["helocMovedFromRevolving"] = 0.0
        if heloc_provenance == "measured":
            present = soft_pull_categories_present(
                self.user_data["userId"],
                [
                    SoftPullEntry.Category.HELOC,
                    SoftPullEntry.Category.REVOLVING,
                    SoftPullEntry.Category.MORTGAGE,
                ],
            )
            heloc_left, heloc_gap_pmt = soft_pull_heloc_balance, 0.0
            gap = float(self.financial_data.get("mortgageOverallBalance") or 0) - float(
                self.financial_data.get("mortgageHighestBalance") or 0
            )
            if (
                heloc_source == "rep"
                and not is_dscr_level(self.financial_data.get("level"))
                and SoftPullEntry.Category.MORTGAGE not in present
                and abs(gap - soft_pull_heloc_balance)
                <= TYPED_HELOC_GAP_MATCH * soft_pull_heloc_balance
            ):
                # A typed HELOC the bureau files as a mortgage trade sits in the
                # mortgage total already; it leaves the first, not added twice.
                # Only when the gap is that line: a gap of another size is
                # another property's mortgage (soft-pull backtest, 2026-10-26).
                moved, moved_pmt = stated_lien_in_mortgage_total(
                    self.financial_data.get("mortgageOverallBalance"),
                    self.financial_data.get("mortgageHighestBalance"),
                    self.financial_data.get("mortgageMonthlyPayment"),
                    soft_pull_heloc_balance,
                    heloc_payment
                    if heloc_payment is not None
                    else HELOC_PAYMENT_RATE * soft_pull_heloc_balance,
                )
                if moved > 0:
                    self.financial_data["mortgageOverallBalance"] = (
                        float(self.financial_data["mortgageOverallBalance"]) - moved
                    )
                    self.financial_data["mortgageMonthlyPayment"] = (
                        float(self.financial_data.get("mortgageMonthlyPayment") or 0)
                        - moved_pmt
                    )
                    self.financial_data["helocMovedFromMortgage"] = moved
                    if heloc_payment is None:
                        # The residual left REV24 and the rest; the mortgage
                        # payment held this share of the line's payment.
                        soft_pull_heloc_payment = moved_pmt + float(
                            soft_pull_heloc_payment or 0
                        ) * (soft_pull_heloc_balance - moved) / soft_pull_heloc_balance
                    heloc_left, heloc_gap_pmt = soft_pull_heloc_balance - moved, moved_pmt
            if SoftPullEntry.Category.REVOLVING not in present and heloc_left > 0:
                # A soft-pull row's payment is stated; so is a typed one. None
                # lets the peel take REV24's pro-rata share instead.
                stated_payment = (
                    soft_pull_heloc_payment
                    if SoftPullEntry.Category.HELOC in present
                    or heloc_payment is not None
                    else None
                )
                if stated_payment is not None:
                    # The share of it that is still to find.
                    stated_payment = (
                        float(stated_payment) * heloc_left / soft_pull_heloc_balance
                    )
                revolving, revolving_pmt, moved, moved_pmt = peel_heloc_from_revolving(
                    self.financial_data["revolvingDebt"],
                    self.financial_data["revolvingDebtMonthlyPayment"],
                    _bankcard_balance,
                    heloc_left,
                    stated_payment,
                )
                if moved > 0:
                    self.financial_data["revolvingDebt"] = revolving
                    self.financial_data["revolvingDebtMonthlyPayment"] = revolving_pmt
                    self.financial_data["helocMovedFromRevolving"] = moved
                    if stated_payment is None:
                        # The residual is what REV24 did NOT explain, so it was
                        # never this HELOC's payment; the share REV24 carried is.
                        soft_pull_heloc_payment = heloc_gap_pmt + moved_pmt
        elif heloc_source == "all_balances":
            # The bureau's own HELOC. REV16 carries it too when it is a line
            # rather than a closed-end loan. The card balance bounds what moves
            # when it is on file; older loads have none, and there the
            # remaining payment does (peel_bureau_heloc). Its payment moves
            # with it.
            revolving, revolving_pmt, moved, moved_pmt = peel_bureau_heloc(
                self.financial_data["revolvingDebt"],
                self.financial_data["revolvingDebtMonthlyPayment"],
                _bankcard_balance,
                soft_pull_heloc_balance,
                soft_pull_heloc_payment,
            )
            if moved > 0:
                self.financial_data["revolvingDebt"] = revolving
                self.financial_data["revolvingDebtMonthlyPayment"] = revolving_pmt
                self.financial_data["helocMovedFromRevolving"] = moved
        elif heloc_source == "title":
            # Found inside revolving by its payment, so all of it moves, and
            # its payment with it (heloc_in_revolving_by_payment already kept
            # the card balance and the card-rate payment behind).
            revolving = float(self.financial_data["revolvingDebt"] or 0)
            revolving_pmt = float(self.financial_data["revolvingDebtMonthlyPayment"] or 0)
            moved_pmt = min(revolving_pmt, float(soft_pull_heloc_payment or 0))
            self.financial_data["revolvingDebt"] = revolving - soft_pull_heloc_balance
            self.financial_data["revolvingDebtMonthlyPayment"] = revolving_pmt - moved_pmt
            self.financial_data["helocMovedFromRevolving"] = soft_pull_heloc_balance
        elif heloc_source == "title_mortgage":
            # Found inside the bureau's mortgage total: it leaves the first
            # mortgage with its payment, so the total mortgage is unchanged.
            mortgage_pmt = float(self.financial_data.get("mortgageMonthlyPayment") or 0)
            soft_pull_heloc_payment = min(mortgage_pmt, float(soft_pull_heloc_payment or 0))
            self.financial_data["mortgageOverallBalance"] = (
                float(self.financial_data.get("mortgageOverallBalance") or 0)
                - soft_pull_heloc_balance
            )
            self.financial_data["mortgageMonthlyPayment"] = mortgage_pmt - soft_pull_heloc_payment
            self.financial_data["helocMovedFromMortgage"] = soft_pull_heloc_balance
        self.financial_data["helocBalance"] = soft_pull_heloc_balance
        self.financial_data["helocMonthlyPayment"] = soft_pull_heloc_payment
        self.financial_data["helocProvenance"] = heloc_provenance

        # A second mortgage on the title that the file doesn't carry. The
        # bureau reported it as consumer debt, so the debt the file models is
        # replaced by, and up to, its balance, and the second mortgage is
        # priced from the deed (title_second_mortgage.py). Everything below --
        # mortgage totals, the payoff, the new loan, the savings -- reads the
        # rebuilt figures.
        replacement = title_second_mortgage_replacing_debt(
            self.user_data["userId"],
            title_second_mortgage,
            self.financial_data,
            _bankcard_balance,
            mortgage_secondary_number,
            heloc_source,
        )
        self.financial_data["secondMortgageSource"] = (
            "file" if float(self.financial_data.get("secondMortgageBalance") or 0) > 0 else None
        )
        self.financial_data["secondMortgageFromInstallment"] = 0.0
        self.financial_data["secondMortgageFromRevolving"] = 0.0
        self.financial_data["secondMortgageFromHeloc"] = 0.0
        self.financial_data["secondMortgageFromMortgage"] = 0.0
        from_heloc = 0.0
        if replacement is not None:
            self._apply_title_second_mortgage(title_second_mortgage, replacement)
            from_heloc = replacement.from_heloc
        elif self.financial_data["secondMortgageSource"] == "file":
            from_heloc = self._absorb_stated_second(heloc_source, _bankcard_balance)
        if from_heloc > 0:
            soft_pull_heloc_balance = self.financial_data["helocBalance"]
            soft_pull_heloc_payment = self.financial_data["helocMonthlyPayment"]
        second_bal = float(self.financial_data.get("secondMortgageBalance") or 0)
        second_pmt = float(self.financial_data.get("secondMortgageMonthlyPayment") or 0)
        if soft_pull_heloc_balance is None:
            self.financial_data["helocSecondMortgageBalance"] = (
                second_bal if second_bal else None
            )
            self.financial_data["helocSecondMortgageMonthlyPayment"] = (
                second_pmt if second_pmt else None
            )
        else:
            self.financial_data["helocSecondMortgageBalance"] = (
                soft_pull_heloc_balance + second_bal
            )
            # EXSTNGIMPL-325 A11: a HELOC payment of None means unknown, not
            # zero, so `or 0` here would quietly re-assert the $0 that makes a
            # drawn HELOC look free. An unknown part makes the combined total
            # unknown; None sends the row's provenance dot grey ("Not
            # available"), which is how this row carries unknown -- see the
            # comment above the cell in user_detail.html and
            # test_heloc_row_display for why the figure itself stays $0.
            self.financial_data["helocSecondMortgageMonthlyPayment"] = (
                None if soft_pull_heloc_payment is None
                else soft_pull_heloc_payment + second_pmt
            )
        # Title first (Salvador, 2026-10-26): a HELOC the engine DERIVES from the
        # bureau totals is shown as a second lien only when the title records an
        # open one. Without, it stays in every figure (totals, payoff, priced at
        # the HELOC rate) but is shown as unverified home-equity debt for a rep.
        # Soft-pull backtest: this takes 94 wrong HELOC rows down to 39, and
        # dropping the debt instead would cost total-debt accuracy (77 -> 58 of 135).
        unverified = (
            title_on_file
            and not title_junior_line
            and heloc_source in ("all_balances", "nmh")
            and float(soft_pull_heloc_balance or 0) > 0
        )
        self.financial_data["helocUnverified"] = unverified
        unverified_bal = float(soft_pull_heloc_balance or 0) if unverified else 0.0
        unverified_pmt = float(soft_pull_heloc_payment or 0) if unverified else 0.0
        self.financial_data["unverifiedHomeEquityBalance"] = unverified_bal
        self.financial_data["unverifiedHomeEquityMonthlyPayment"] = unverified_pmt
        # The HELOC / Second Mortgage row: what the title confirms.
        combined_bal = self.financial_data["helocSecondMortgageBalance"]
        combined_pmt = self.financial_data["helocSecondMortgageMonthlyPayment"]
        self.financial_data["confirmedSecondLienBalance"] = (
            None if combined_bal is None else combined_bal - unverified_bal
        )
        self.financial_data["confirmedSecondLienMonthlyPayment"] = (
            None if combined_pmt is None else combined_pmt - unverified_pmt
        )
        self.client_level = self.financial_data.get("level")

        try:
            self.client_level = int(self.client_level)
        except (ValueError, TypeError):
            logging.warning(
                f"Invalid level '{self.client_level}'. Using default base rate."
            )
            self.client_level = None

        # Fetch the dynamic base rate based on client level
        self.base_rate = get_base_rate(self.client_level)

        # FHA overlay. Borrowers the pipeline flagged as FHA have exactly one row in
        # fha_calculations; presence of that row is the FHA flag (NOT client_level,
        # which is the marketing cash-out/IRRRL segment and is never 3 in this data).
        # FHA borrowers price off the FHA base rate regardless of their level.
        self.fha_details = FhaCalculation.objects.filter(
            user_id=self.user_data["userId"]
        ).first()
        # The home-equity loan is a second lien, never an FHA loan, whatever
        # the first mortgage behind it is. Without this an fha_calculations row
        # would reprice it at the FHA rate and resize it with UFMIP.
        self.is_home_equity_loan = is_home_equity_level(self.client_level)
        if self.is_home_equity_loan:
            self.fha_details = None
        if self.fha_details is not None:
            self.base_rate = get_base_rate(LEVEL_FHA)
        # A rate a rep set on this file wins over the product's, FHA included.
        if self._base_rate_override is not None:
            self.base_rate = self._base_rate_override
        # No base rate at all (no product level, or no base_rates row for the
        # product, FHA included): the quote is unavailable rather than priced
        # on a rate nobody set (Salvador, 2026-10-19). The arithmetic below
        # still runs, on a stand-in that to_dict blanks with every offer
        # figure. A quoted rate replaces the priced rate, so it prices the file.
        self.base_rate_missing_reason = None
        if self.base_rate is None:
            self.base_rate_missing_reason = base_rate_missing_reason(
                LEVEL_FHA if self.fha_details is not None else self.client_level
            )
            self.base_rate = BASE_RATE_STAND_IN
            if not is_known_positive(self._quoted_rate):
                self.quote_unavailable_inputs.append("baseRate")

        self.financial_data = enrich_financial_data_for_dscr(self.financial_data)

        # Aggregate mortgage balance/payment. Both branches are now first
        # mortgage + second mortgage; DSCR only differs in that it reads the
        # pair through client_types (EXSTNGIMPL-313).
        self._mortgage_balance = dscr_combined_mortgage_balance(self.financial_data)
        self._mortgage_payment = dscr_combined_mortgage_payment(self.financial_data)
        heloc_bal_for_mortgage = (
            float(self.financial_data.get("helocBalance") or 0)
            if heloc_provenance != "unknown"
            else 0.0
        )
        heloc_pmt_for_mortgage = (
            float(self.financial_data.get("helocMonthlyPayment") or 0)
            if heloc_provenance != "unknown"
            else 0.0
        )
        if not is_dscr_level(self.client_level):
            self._mortgage_balance = float(
                self.financial_data.get("mortgageOverallBalance") or 0
            ) + float(self.financial_data.get("secondMortgageBalance") or 0) + heloc_bal_for_mortgage
            self._mortgage_payment = float(
                self.financial_data.get("mortgageMonthlyPayment") or 0
            ) + float(self.financial_data.get("secondMortgageMonthlyPayment") or 0) + heloc_pmt_for_mortgage
        else:
            # dscr_combined_* ALREADY includes the second mortgage. This branch
            # used to add it a second time on top -- the old comment here said
            # the combined value excluded it, and it never did (EXSTNGIMPL-313).
            # Only the HELOC is still owed.
            self._mortgage_balance = (
                float(self._mortgage_balance or 0) + heloc_bal_for_mortgage
            )
            self._mortgage_payment = (
                float(self._mortgage_payment or 0) + heloc_pmt_for_mortgage
            )

        # Split revolving into credit-card vs HELOC portions and price each at
        # its real rate (cards 22%, HELOC 9%). Conservative: HELOC is only
        # peeled out when bankcard is known. Interest-only.
        #
        # Priced on the REPORTED revolving, before any stated HELOC was taken
        # out of it: split_revolving already prices that HELOC at the HELOC
        # rate, and nothing else prices it once it has moved to the mortgage
        # side. Interest is therefore unchanged by stating a HELOC.
        #
        # A title second mortgage that came out of revolving is priced as the
        # second mortgage it is (find_total_interest_paid), so not here too.
        self._revolving_priced = max(
            float(self.financial_data.get("revolvingDebtReported") or 0)
            - float(self.financial_data.get("secondMortgageFromRevolving") or 0),
            0.0,
        )
        card_balance, heloc_balance = split_revolving(
            self._revolving_priced,
            self.financial_data.get("bankcardTradeBalance"),
        )
        if heloc_source == "title":
            # split_revolving needs the card balance to see a HELOC; the title
            # and the payment found this one, so price it as one.
            moved = float(self.financial_data.get("helocMovedFromRevolving") or 0)
            heloc_balance = max(heloc_balance, moved)
            card_balance = max(self._revolving_priced - heloc_balance, 0.0)
        # Left the first mortgage, so price it as the HELOC it is.
        heloc_balance += float(self.financial_data.get("helocMovedFromMortgage") or 0)
        self.credit_card_interest_to_pay = find_credit_card_interest_30_years(
            card_balance
        )
        self.heloc_interest_to_pay = find_heloc_interest_over_30_years(heloc_balance)
        self.credit_card_interest_quick_repay = round(self._revolving_priced * 1.5, 2)

        self.enough_to_buy_car_from_interest = round(
            self.credit_card_interest_quick_repay / 30000
        )

        # Payments from financial_data, not data[]: the payment gate above may
        # have zeroed a phantom one.
        self.car_payment_in_total = float(
            self.financial_data.get("autoLoanMaxPayment2") or 0
        ) + float(self.financial_data.get("autoLoanMaxPayment") or 0)

        self.install_balance_without_edu = installment_debt_excluding_student(
            self.financial_data
        )
        self.install_payment = max(
            float(self.financial_data.get("installmentTotalMonthlyPayment") or 0),
            float(self.financial_data.get("installmentEstimatedMonthlyPayment") or 0),
        )
        self.edu_payment = float(data[47] if data[47] else 0)

        self.total_interest_to_pay = find_total_interest_paid(
            float(self.financial_data.get("mortgageOverallBalance")),
            float(self.financial_data.get("mortgageCurrentRate")),
            int(self.financial_data.get("mortgageTermLength")),
            float(data[43] if data[43] else 0),  # autoLoanBalance
            float(self.car_payment_in_total),
            float(self.install_balance_without_edu),
            float(self.install_payment),
            float(self.credit_card_interest_to_pay),
            heloc_interest=float(self.heloc_interest_to_pay),
            second_mortgage_balance=float(
                self.financial_data.get("secondMortgageBalance") or 0
            ),
            second_mortgage_rate=float(
                self.financial_data.get("secondMortgageCurrentRate") or 0
            ),
            second_mortgage_term=int(
                self.financial_data.get("secondMortgageTermLength")
                or DEFAULT_LOAN_TERM
            ),
        )

        # The bureau's non-mortgage total carries a title second mortgage too,
        # and it caps the sum below, so it gives the replaced debt back as well.
        _database_non_mortgage = float(data[22] or 0)
        if _database_non_mortgage > 0:
            _database_non_mortgage = max(
                _database_non_mortgage
                - float(self.financial_data.get("secondMortgageFromInstallment") or 0)
                - float(self.financial_data.get("secondMortgageFromRevolving") or 0),
                0.0,
            )
        self.non_mortgage_balance = total_non_mortgage(
            _database_non_mortgage,  # Database Non Mortgage Balance
            # Revolving net of a stated HELOC; data[34] for everyone else.
            self.financial_data["revolvingDebt"],
            self.install_balance_without_edu,  # Installment balance without student debt
            data[43],  # Auto loan
            data[46],  # Student Loan balance
        )
        # Student loans join the payoff only when the rep opted in. Rolling a
        # large student balance into the mortgage can push the loan past the
        # home value, which both strands debt as leftover and prices the loan
        # at the worst LTV tier. Task 6 brings _sort_nmb_subquery into step
        # with this.
        _student_balance, _student_payment = student_loan_consolidation(
            self.financial_data, self.consolidate_student_loans
        )
        self.non_mortgage_balance = (
            float(self.non_mortgage_balance or 0) + _student_balance
        )

        self.total_current_balance = current_total_balance(
            non_mortgage_balance=self.non_mortgage_balance,
            mortgage_balance=self._mortgage_balance,
        )

        # Handle birth date conversion safely
        birth_date_str = str(data[6]) if data[6] is not None else ""
        original_loan_date_str = (
            str(self.effective_loan_date)
            if self.effective_loan_date is not None
            else ""
        )
        
        self.age_when_debt_is_paid = calculate_age_when_debt_paid(
            birth_date_str,
            original_loan_date_str,
            int(data[32]) if data[32] is not None else DEFAULT_LOAN_TERM,  # birth_date(year and month)
        )  # original_loan_date

        self.total_non_mortgage_payment = total_non_mortgage_payment(
            credit_card_payment=self.financial_data["revolvingDebtMonthlyPayment"],
            install_payment=self.financial_data["installmentTotalMonthlyPayment"],
            estimated_install_payment=self.financial_data["installmentEstimatedMonthlyPayment"],
            car_payment_one=self.financial_data["autoLoanMaxPayment"],
            car_payment_two=self.financial_data["autoLoanMaxPayment2"],
        )
        self.total_non_mortgage_payment = (
            float(self.total_non_mortgage_payment or 0) + _student_payment
        )

        self.current_mortgage_payment = None  # default for Level 1; set below for Level 2
        # ISA-07, IRRRL only: today's whole mortgage payment (escrow included)
        # and the skipped-payment payoff. None for every other product.
        self.current_housing_payment = None
        self.irrrl_payoff = None
        # ISA-07, IRRRL only: VA's net tangible benefit test (None otherwise).
        self.irrrl_ntb = None
        # EXSTNGIMPL-290, IRRRL only (None otherwise).
        self.irrrl_mortgage_payment_change = None
        self.first_year_financial_impact_irrrl = None
        if self.client_level == 2:
            # Fall back to level-1 path (sum of actual payments) when they are missing/zero
            orig_amt = self.financial_data.get("originalLoanAmount")
            term_len = self.financial_data.get("mortgageTermLength")
            try:
                has_loan = orig_amt is not None and float(orig_amt) > 0
                has_term = term_len is not None and int(term_len) > 0
            except (TypeError, ValueError):
                has_loan, has_term = False, False
            # EXSTNGIMPL-160 follow-up: an amount the client's own payment
            # cannot service is not a loan amount, whatever the feed says.
            # Synthesising a payment from it invents the very figure the quote
            # is measured against; the payment on file is real, so prefer it.
            if has_loan and not loan_amount_supported_by_payment(
                orig_amt,
                self._mortgage_payment,
                self.financial_data.get("mortgageCurrentRate"),
                term_len,
            ):
                logger.warning(
                    "original_loan_amount %s is not supported by a %s payment; "
                    "using the payment on file instead",
                    orig_amt,
                    self._mortgage_payment,
                )
                has_loan = False
            if has_loan and has_term:
                self.current_mortgage_payment = calculate_payment_without_escrow(
                    annual_interest_rate=float(
                        self.financial_data.get("mortgageCurrentRate")
                    )
                    / 100,
                    loan_amount=float(orig_amt),
                    total_periods=int(term_len),
                )
                # ISA-07. That is principal and interest alone, but the
                # client's mortgage payment today carries taxes and insurance,
                # and the new payment it is compared with does too
                # (total_new_payment_with_escrow). Leaving escrow off this side
                # understated "before" by exactly the escrow, which the
                # non-mortgage payments then hid. The same escrow goes on both
                # sides, so the mortgage leg is like for like.
                self._irrrl_pi_synthesized = True
                self.current_housing_payment = (
                    self.current_mortgage_payment
                    + escrow_calculation(
                        yearly_property_taxes=self.financial_data.get("propertyTaxes"),
                        yearly_insurance=self.insurance_annual,
                    )
                )
            else:
                self.current_mortgage_payment = (
                    float(self._mortgage_payment) if self._mortgage_payment else 0
                )
                # The payment on file is the whole mortgage payment, escrow
                # included, as every other level reads it.
                self._irrrl_pi_synthesized = False
                self.current_housing_payment = self.current_mortgage_payment
            # Everything the client pays a month today. ISA-07, Salvador: the
            # IRRRL assumes the client uses the payments skipped at closing to
            # pay off other debt, so the debts sit on this side, and whatever
            # the skipped payments do NOT pay off goes on the "after" side
            # too -- see irrrl_skipped_payment_payoff below.
            self.total_monthly_payment = (
                self.current_housing_payment + self.total_non_mortgage_payment
            )
        else:
            computed_total = total_monthly_payment(
                total_calc_non_mortgage_payment=self.total_non_mortgage_payment,
                total_mortgage_payment=self._mortgage_payment,
            )
            # When HELOC is unknown the categorized sum omits the unclassified
            # remainder; monthly_payment from the DB is the authoritative outlay.
            if heloc_provenance == "unknown":
                db_monthly = float(self.financial_data.get("monthlyPayment") or 0)
                self.total_monthly_payment = (
                    max(computed_total, db_monthly) if db_monthly > 0 else computed_total
                )
            else:
                self.total_monthly_payment = computed_total

        # Insurance a rep confirmed is paid outside escrow: the reported
        # payment leaves it out, the new one escrows it, so add it to the
        # current outlay and compare like with like.
        self.financial_data["insuranceAddedToCurrentPayment"] = 0.0
        # Not for an IRRRL whose payment was rebuilt from the loan: its escrow,
        # insurance included, is already on that side (ISA-07).
        _insurance_outside_escrow = bool(
            not self._insurance_escrowed and self.insurance_annual
        )
        if _insurance_outside_escrow and not getattr(self, "_irrrl_pi_synthesized", False):
            self.financial_data["insuranceAddedToCurrentPayment"] = self.insurance_annual / 12
            self.total_monthly_payment = float(self.total_monthly_payment or 0) + self.insurance_annual / 12
            if self.client_level == LEVEL_IRRRL:
                self.current_housing_payment += self.insurance_annual / 12
        if self.client_level == LEVEL_IRRRL:
            # What one skipped mortgage payment actually is: the payment the
            # servicer collects, so not insurance the client pays on their own.
            self._irrrl_one_skipped_payment = self.current_housing_payment - (
                self.insurance_annual / 12 if _insurance_outside_escrow else 0.0
            )

        # Set by the FHA overlay below when the loan carries financed UFMIP that
        # must not count toward LTV. None means "LTV is measured on the loan".
        self._ltv_basis_loan_amount = None

        # EXSTNGIMPL-293. Filled by the FHA overlay; zero for every other
        # product, so the Liabilities rows that read them stay hidden rather
        # than printing "$0.00" at a borrower who owes no FHA premium.
        self.fha_ufmip = 0.0
        self.fha_monthly_mip = 0.0
        self.fha_annual_mip_rate = None
        self.fha_mip_duration = None

        mortgage_balance_for_new_loan = float(
            self.financial_data.get("mortgageHighestBalance", 0) or 0
        )
        if is_dscr_level(self.client_level):
            mortgage_balance_for_new_loan = self._mortgage_balance

        # Requested cash-out is covered by the new loan exactly like the debt it
        # consolidates -- it is financed, and it carries the same 4% closing-cost
        # adjustment. It is deliberately NOT folded into total_current_balance:
        # that figure is what the client owes TODAY, and inflating it would
        # overstate the payment they are compared against and the savings shown.
        debt_for_new_loan = float(self.total_current_balance) + self._requested_cash_out

        # Level 4, the home-equity loan, keeps every first mortgage and pays
        # off everything else: an existing HELOC or second mortgage and the
        # consumer debt. mortgageOverallBalance / mortgageMonthlyPayment are the
        # first mortgages (see subject_property_mortgage_balance); the HELOC and
        # second mortgage sit in _mortgage_balance on top of them. Only the
        # subject property's first mortgage ranks ahead of the new loan.
        if self.is_home_equity_loan:
            self.kept_mortgage_balance = float(
                self.financial_data.get("mortgageOverallBalance") or 0
            )
            self.kept_mortgage_payment = float(
                self.financial_data.get("mortgageMonthlyPayment") or 0
            )
            self.senior_lien_balance = senior_lien_balance(self.financial_data)
        else:
            self.kept_mortgage_balance = 0.0
            self.kept_mortgage_payment = 0.0
            self.senior_lien_balance = 0.0
        self.payoff_balance = max(
            float(self.total_current_balance) - self.kept_mortgage_balance, 0.0
        )
        self.payoff_payment = max(
            float(self.total_monthly_payment or 0) - self.kept_mortgage_payment, 0.0
        )

        if self.is_home_equity_loan:
            debt_for_new_loan = self.payoff_balance + self._requested_cash_out
            (
                self.new_loan_amount,
                self.estimated_closing_cost,
                self.leftover_debt,
            ) = home_equity_loan_amount(
                payoff=debt_for_new_loan,
                first_mortgage_balance=self.senior_lien_balance,
                home_value=self.financial_data.get("homeMarketValue", 0),
                max_cltv=max_ltv_cap_for_level(self.client_level),
            )
        else:
            (
                self.new_loan_amount,
                self.estimated_closing_cost,
                self.leftover_debt,
            ) = new_loan_amount(
                total_current_debt=debt_for_new_loan,
                mortgage_balance=mortgage_balance_for_new_loan,
                level=self.client_level,
                home_value=self.financial_data.get("homeMarketValue", 0),
            )

        # EXSTNGIMPL-293. The VA funding fee, financed on top.
        #
        # ON TOP, and after the LTV cap, for the reason the FHA overlay gives
        # for UFMIP a few lines down: "UFMIP is allowed on top of the max base
        # loan, so the cap is on the base, not on the financed amount." The VA
        # fee behaves the same way, so folding it in before the cap would push
        # real debt into leftover_debt to make room for a fee.
        #
        # Charged on the PAYOFF, not on the loan the payoff becomes -- the
        # ticket is explicit, and the two differ by the closing-cost uplift.
        #
        # OPEN QUESTION, raised in review and deliberately left as it is:
        # debt_for_new_loan is total_current_balance PLUS requested_cash_out,
        # so a rep who asks for $60,000 of cash raises the fee base by $60,000.
        # The ticket says "the total payoff amount", which read narrowly is the
        # balance alone. It is left including the cash-out because that is what
        # VA actually charges on -- the fee is a percentage of the loan the
        # veteran takes, and cash-out is part of that loan; excluding it would
        # under-collect and the lender would absorb the difference. Narrow to
        # `self.total_current_balance` here if the ticket author means the
        # literal reading. Affects only clients with a saved cash request.
        #
        # CAPPED AT THE LOAN ACTUALLY MADE. debt_for_new_loan is a PRE-cap
        # figure: new_loan_amount() above may refuse to lend all of it and push
        # the remainder into leftover_debt. Charging the fee on the pre-cap
        # total bills the veteran for debt that is not being refinanced.
        # User 322445 as VA: $598,834.00 of debt, a loan capped at $573,337.00
        # by the 100% LTV ceiling, $25,497.00 never refinanced -- and a fee
        # $866.90 larger than the loan can justify.
        #
        # min(), not the loan outright: when the cap does NOT bite the loan is
        # the payoff grossed up by closing costs, and charging on that would
        # bill the fee on the costs as well. So the base is the payoff when the
        # whole payoff is funded, and the loan when it is not.
        #
        # This also fixes IRRRL, where the mismatch is structural rather than
        # occasional: an IRRRL refinances the mortgage alone, so the pre-cap
        # figure -- every debt the client has -- was never the right base.
        #
        # THE WAIVER: a veteran receiving VA disability compensation pays no
        # funding fee. Quoting one 3.4% of their payoff overstates their loan,
        # their payment and their APR. The books' VA Funding Fee disclosure
        # follows the same waiver test (EXSTNGIMPL-390): it says the fee is
        # included unless the exemption is recorded, and waived when it is.
        #
        # It reads financial_status.disability_verified, passed in BY NAME.
        # The first version read financial_data["possibleDisability"], which is
        # never present: merge_disability_into_calculated_data writes that key
        # into calculated_data["calculatedData"], and runs AFTER this class has
        # finished computing. The waiver was dead code -- every exempt veteran
        # was quoted the full fee.
        #
        # Only the column counts, never the calculated "Possible": that is a
        # guess from purchase price against original loan, and a guess must not
        # waive a fee in either direction.
        # EXSTNGIMPL-384, George: the fee is a percentage of the full loan
        # amount INCLUDING financed closing costs, not of the payoff alone.
        # self.new_loan_amount is still the pre-fee figure here -- payoffs
        # plus the closing-cost uplift, capped where the product caps it --
        # which is exactly that base loan. 293 used min(payoff, loan), the
        # smaller of the two, and under-charged every VA client by the uplift.
        fee_base = float(self.new_loan_amount)
        fee_rate = va_funding_fee_rate(
            self.client_level, self._disability_verified, self._va_benefit_used_before
        )
        # EXSTNGIMPL-384 follow-up, George via Salvador: the VA fee counts
        # INSIDE the ceiling. The base shrinks to make room for it rather than
        # the total rising above the cap; what no longer fits is debt the loan
        # is not refinancing, so it joins leftover_debt.
        _cap = max_ltv_cap_for_level(self.client_level)
        _home_value = _to_float(self.financial_data.get("homeMarketValue")) or 0.0
        if self.client_level == LEVEL_IRRRL:
            # ISA-07 / audit D10. A VA IRRRL has no LTV limit -- no appraisal,
            # and new_loan_amount() already exempts level 2 from the cap. Fitting
            # the fee under max(home value, balance) shrank an underwater
            # veteran's loan below the VA lien it has to pay off, and filed the
            # difference as consumer debt. 0 means "no ceiling".
            _ceiling = 0.0
        elif not is_known_positive(_home_value):
            # Unknown collateral: no ceiling to fit the fee inside (CALC-09).
            _ceiling = float("inf")
        elif _cap < DEFAULT_MAX_LTV:
            _ceiling = _cap * _home_value
        else:
            _ceiling = max(_home_value, float(mortgage_balance_for_new_loan or 0))
        # The uplift this loan was sized with. A cap's excess is in loan
        # dollars; ÷ uplift turns it into the debt it no longer funds.
        _uplift = (
            CLOSING_COST_ADJUSTMENT_HOME_EQUITY
            if self.is_home_equity_loan
            else CLOSING_COST_ADJUSTMENT_IRRRL
            if self.client_level == LEVEL_IRRRL
            else CLOSING_COST_ADJUSTMENT_CASH_OUT
        )
        fee_base, self.va_funding_fee, _fee_shortfall = va_fee_within_cap(
            fee_base, fee_rate, _ceiling
        )
        if _fee_shortfall > 0:
            self.new_loan_amount = fee_base
            self.leftover_debt = (
                float(self.leftover_debt or 0) + _fee_shortfall / _uplift
            )
            self.estimated_closing_cost = fee_base - fee_base / _uplift
        if self.va_funding_fee:
            # LTV is measured on the loan BEFORE the financed fee, exactly as
            # the FHA overlay below does for UFMIP and for the same reason:
            # the rate sheets' LLPAs step at LTV and loan-amount lines, so counting a
            # financed fee hands a surcharge to any borrower whose real
            # loan sits just under a line. A VA cash-out at 3.4% moves
            # a 0.88 LTV to 0.91 and silently repriced the loan. It also
            # produced financed amounts over 100% LTV, which is not a number
            # to show a borrower.
            self._ltv_basis_loan_amount = float(self.new_loan_amount)
        self.new_loan_amount = float(self.new_loan_amount) + self.va_funding_fee

        self.leftover_payment = proportional_leftover_payment(
            original_non_mortgage_balance=self.non_mortgage_balance,
            leftover_debt=self.leftover_debt,
            total_non_mortgage_payment=self.total_monthly_payment
            - float(self._mortgage_payment),
        )

        if self.fha_details is not None and not fha_loan_amount_is_derived_for(
            self.financial_data.get("userId")
        ):
            # Not yet rolled out to this client: keep the pipeline's figure,
            # which is also the number on their book and mailer.
            self.new_loan_amount = float(self.fha_details.new_offered_loan_amount or 0)
            self.leftover_debt = 0.0
            self.leftover_payment = 0.0

            # NOT FOR A VA BORROWER. Presence of an fha_calculations row is the
            # pipeline's FHA flag, but it disagrees with client_level: 17,126
            # clients carry a row against 6,339 at level 3, overlapping by only
            # 203 (Zaur, EXSTNGIMPL-360). Most row-holders are level 1 or 2 --
            # VA products, which the VA funding fee above already charges. User
            # 371121 would otherwise print a $17,213.52 VA funding fee AND a
            # $9,138.37 FHA upfront premium on one quote. A borrower is on one
            # product, so the VA levels keep their own fee and take no MIP.
            #
            # Which of the two flags is authoritative is a real open question
            # for the ticket -- this only guarantees a client is never shown
            # both answers at once.
            #
            # The premiums come from the same row, for the same reason: these
            # are the figures this borrower was actually quoted.
            #
            # Without this the Liabilities rows jane asked for would be
            # invisible to almost everybody. The branch below computes them,
            # but it only runs for clients in FHA_DERIVE_LOAN_AMOUNT_USER_IDS,
            # which defaults to ONE user -- while 17,126 clients carry an
            # fha_calculations row. The rollout gate governs which loan AMOUNT
            # we trust; it was never meant to decide whether a borrower is told
            # about their mortgage insurance.
            on_a_va_product = self.client_level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL)
            # THE PATH THAT OWNS THE LOAN OWNS THE PREMIUMS. This branch keeps
            # the pipeline's loan, so it keeps the pipeline's premiums: they
            # were computed against that same base and are the figures on the
            # borrower's book and mailer. The derived branch below recomputes
            # the loan from current data, so it recomputes the premiums too --
            # mixing the two showed a premium that was not the one financed.
            # EXSTNGIMPL-384 follow-up, Salvador: "calculate it live at 1.75%
            # of the base loan, not from the stored ufmip_amount". Set below,
            # once pipeline_base is read.
            self.fha_ufmip = 0.0
            self.fha_monthly_mip = 0.0
            # UNITS. The pipeline stores this as a PERCENT (0.5 meaning 0.5%)
            # while fha_annual_mip_rate() returns a decimal (0.0050). Reading
            # the pipeline value raw would price mortgage insurance at 50% of
            # the loan. Anything at or above 0.02 cannot be a decimal MIP rate
            # -- the highest HUD charges is 0.0075 -- so it is a percent.
            pipeline_rate = getattr(self.fha_details, "annual_mip_rate", None)
            pipeline_rate = float(pipeline_rate) if pipeline_rate else None
            if pipeline_rate is not None and pipeline_rate >= 0.02:
                pipeline_rate = pipeline_rate / 100.0

            pipeline_base = float(
                getattr(self.fha_details, "base_loan_amount", None) or 0
            )
            # ISA-08: the pipeline sizes FHA without the 80% cash-out cap, so
            # its frozen amount is capped here, on the base, like the derived
            # branch below. What the capped loan no longer pays off is debt
            # the client keeps, shown as leftover. UFMIP and monthly MIP below
            # are then computed on the capped base.
            fha_ceiling = fha_cashout_ltv_ceiling(
                self.client_level,
                self.financial_data.get("homeMarketValue"),
                user_id=self.financial_data.get("userId"),
            )
            frozen_base = (
                pipeline_base
                if pipeline_base > 0
                else self.new_loan_amount / (1 + FHA_UFMIP_RATE)
            )
            if fha_ceiling is not None and frozen_base > fha_ceiling:
                # The pipeline sizes the base at debt x 1.04.
                self.leftover_debt = (
                    frozen_base - fha_ceiling
                ) / CLOSING_COST_ADJUSTMENT_CASH_OUT
                pipeline_base = fha_ceiling
                self.new_loan_amount = fha_ceiling * (1 + FHA_UFMIP_RATE)
                self._ltv_basis_loan_amount = fha_ceiling
                self.leftover_payment = proportional_leftover_payment(
                    original_non_mortgage_balance=self.non_mortgage_balance,
                    leftover_debt=self.leftover_debt,
                    total_non_mortgage_payment=self.total_monthly_payment
                    - float(self._mortgage_payment),
                )
            if pipeline_base > 0 and not on_a_va_product:
                fha_home_value = float(self.financial_data.get("homeMarketValue") or 0)
                frozen_ltv = (
                    (pipeline_base / fha_home_value) if fha_home_value > 0 else 0.0
                )
                # data[48] is new_term_with_goodloan IN MONTHS -- 360 on all
                # 229,069 rows, and it is what amortisation passes as
                # total_periods. fha_annual_mip_rate() reads it as months to
                # pick the over/under 15-year table, so the two must agree.
                term_months = data[48]
                chart_rate, chart_duration = fha_annual_mip_rate(
                    pipeline_base, frozen_ltv, term_months
                )

                # RATE AND DURATION MUST COME FROM ONE TIER. The pipeline
                # carries a rate but no duration, and the chart carries both.
                # Taking the rate from one and the duration from the other
                # describes a loan that does not exist: 0.50% is an 11-year
                # premium at or below 90% LTV and a life-of-loan premium above
                # it. Where the two disagree the quoted rate wins -- it is what
                # the borrower was told -- and the duration is left unknown
                # rather than borrowed from a tier we did not use.
                # EXSTNGIMPL-364, Salvador: "the grid wins. Use the pipeline
                # value only when the grid can't compute."
                #
                # This replaces the earlier rule, which preferred the quoted
                # pipeline rate and then had to leave the duration unknown
                # wherever the two disagreed -- the rate came from one tier and
                # the duration from another, describing a loan that does not
                # exist. Taking both from the chart keeps them in one tier by
                # construction, so the 11-year rule below is always the rule
                # for the rate actually charged.
                if chart_rate is not None:
                    self.fha_annual_mip_rate = chart_rate
                    self.fha_mip_duration = chart_duration
                else:
                    self.fha_annual_mip_rate = pipeline_rate
                    self.fha_mip_duration = None

                if not on_a_va_product:
                    self.fha_monthly_mip = fha_monthly_mip(
                        pipeline_base, self.fha_annual_mip_rate
                    )
                    # Live, not the stored ufmip_amount (EXSTNGIMPL-384).
                    self.fha_ufmip = fha_upfront_mip(pipeline_base)
                    # Pipeline only where the chart could not answer.
                    if not self.fha_monthly_mip:
                        self.fha_monthly_mip = float(
                            getattr(self.fha_details, "monthly_mip", None) or 0
                        )
            elif on_a_va_product:
                # No premium means no rate and no duration. Reporting 0.005
                # beside a $0 premium describes mortgage insurance this
                # borrower does not carry.
                self.fha_annual_mip_rate = None
                self.fha_mip_duration = None
            else:
                self.fha_annual_mip_rate = pipeline_rate

        elif self.fha_details is not None:
            # Apply the pipeline's FHA rule to CURRENT data -- cap the base at the
            # county 1-unit limit, then finance the 1.75% UFMIP on top of it.
            #
            # This used to read fha_calculations.new_offered_loan_amount verbatim.
            # That column is written once, by a full pipeline run, and the sales
            # app has no writer for it, so an FHA client's loan amount was pinned
            # to whatever their debts looked like on the day the row was built --
            # and every figure derived from it (new payment, payment reduction,
            # cash available, LTV, rate) with it. Client 356150's row was built
            # 2026-06-24 and her soft pull ran 89 days later: adding a $195,000
            # second mortgage moved her new payment by $0.00.
            #
            # The rule is the pipeline's own, not a new model:
            # pipeline/step05_9_calculate/calc/financial_module.py caps the base
            # at fha_limit_1_unit and pipeline/common/fha/calculator.py adds
            # UFMIP above the cap (UFMIP is allowed on top of the max base loan,
            # so the cap is on the base, not on the financed amount). Verified
            # against production: base_loan_amount * 1.0175 ==
            # new_offered_loan_amount for all 17,126 rows. Modelling this rule
            # against current columns reproduces the stored amount for 13,488 of
            # them and moves 3,638 (3,418 down, 220 up) -- which is why it is
            # allow-listed rather than switched on for everyone at once.
            #
            # leftover_debt is no longer asserted to be zero. It was, which made
            # every FHA client's PDF print "Amount Going Towards Consumer Debt:
            # $0.00" while the same page showed its own shortfall.
            fha_base = float(self.new_loan_amount or 0)
            # getattr, not attribute access: fha_calculations is managed=False
            # and drifts from the model (see migrations 0020/0021). An unknown
            # county limit means "no FHA cap" -- the generic LTV cap in
            # new_loan_amount() still applies -- rather than a 500.
            county_limit = float(getattr(self.fha_details, "fha_limit", None) or 0)
            if county_limit > 0 and fha_base > county_limit:
                self.leftover_debt = float(self.leftover_debt or 0) + (
                    fha_base - county_limit
                ) / _uplift
                fha_base = county_limit
            # ISA-08: then HUD's 80% cash-out cap, the same way. Whichever of
            # the two is lower binds.
            fha_ceiling = fha_cashout_ltv_ceiling(
                self.client_level,
                self.financial_data.get("homeMarketValue"),
                user_id=self.financial_data.get("userId"),
            )
            if fha_ceiling is not None and fha_base > fha_ceiling:
                self.leftover_debt = float(self.leftover_debt or 0) + (
                    fha_base - fha_ceiling
                ) / _uplift
                fha_base = fha_ceiling
            self.new_loan_amount = fha_base * (1 + FHA_UFMIP_RATE)
            # FHA determines LTV on the BASE loan; the financed UFMIP is
            # excluded (pipeline/common/fha/calculator.py says so explicitly).
            # The rate sheets' LLPAs step at LTV lines (e.g. 90%), so counting UFMIP
            # hands a surcharge to anyone whose base sits in the ~1.75% band
            # just under a line. It does not move 356150 herself -- her
            # base is already 0.98 against her $836,000 vendor value -- but it
            # did put her financed amount over 100% LTV, which is not a number
            # to show a borrower.
            self._ltv_basis_loan_amount = fha_base
            # UFMIP is financed, not cash to the borrower: the base is what pays
            # debt and hands over the requested cash, so closing cost is what is
            # left over the two of them. Debt a cap left unfunded is not paid
            # from the base, so it does not count against it.
            self.estimated_closing_cost = fha_base - (
                debt_for_new_loan - float(self.leftover_debt or 0)
            )
            self.leftover_payment = proportional_leftover_payment(
                original_non_mortgage_balance=self.non_mortgage_balance,
                leftover_debt=self.leftover_debt,
                total_non_mortgage_payment=self.total_monthly_payment
                - float(self._mortgage_payment),
            )

            # EXSTNGIMPL-293, jane: "FHA pays a 1.75% FHA UFMIP and monthly MI.
            # MI is based on the loan terms." Both are now figures rather than
            # an invisible uplift: UFMIP was already financed into the loan
            # above but never named, so a rep could see the loan grow with
            # nothing on screen saying what grew it -- the same defect the VA
            # funding fee line was raised to fix.
            #
            # BOTH MEASURED ON fha_base, the loan BEFORE the financed premium.
            # jane: "HUD doesn't count a financed UFMIP against FHA loan limits
            # or LTV caps", which is the same rule _ltv_basis_loan_amount
            # follows two lines up.
            #
            # The pipeline wins where it has an answer. fha_calculations is
            # maintained by the data pipeline and its figures are what the
            # borrower was actually quoted; the chart fills the gaps, which is
            # where monthly_mip is NULL, and supplies the rate and duration the
            # pipeline does not carry at all.
            fha_home_value = float(self.financial_data.get("homeMarketValue") or 0)
            fha_ltv = (fha_base / fha_home_value) if fha_home_value > 0 else 0.0
            # Same VA guard the frozen branch carries. Without it a level 1 or
            # 2 client who happens to sit in FHA_DERIVE_LOAN_AMOUNT_USER_IDS is
            # charged a VA funding fee AND an FHA premium on one quote -- the
            # rollout list is a list of user ids, so nothing stops a VA
            # borrower being on it.
            derived_on_a_va_product = self.client_level in (
                LEVEL_VA_CASHOUT,
                LEVEL_IRRRL,
            )

            # data[48] is new_term_with_goodloan IN MONTHS (360 on all 229,069
            # rows, and what amortisation passes as total_periods), which is
            # how fha_annual_mip_rate() reads it to choose the over/under
            # 15-year table.
            term_months = data[48]
            (
                self.fha_annual_mip_rate,
                self.fha_mip_duration,
            ) = fha_annual_mip_rate(fha_base, fha_ltv, term_months)

            # THE PREMIUM SHOWN IS THE PREMIUM FINANCED. This branch has just
            # rebuilt the loan as fha_base * (1 + FHA_UFMIP_RATE), so the
            # upfront premium inside it is fha_base * FHA_UFMIP_RATE and
            # nothing else. The pipeline's ufmip_amount was computed against
            # the pipeline's own base, which is the figure this branch exists
            # to replace -- preferring it printed a premium the loan does not
            # contain, and the Liabilities rows stopped summing to the total.
            #
            # Monthly MI follows the same rule for the same reason: it is a
            # percentage of this branch's base, not of the pipeline's.
            if derived_on_a_va_product:
                self.fha_ufmip = 0.0
                self.fha_monthly_mip = 0.0
                self.fha_annual_mip_rate = None
                self.fha_mip_duration = None
            else:
                self.fha_ufmip = fha_upfront_mip(fha_base)
                self.fha_monthly_mip = fha_monthly_mip(
                    fha_base, self.fha_annual_mip_rate
                )

        # A real quote beats every derived figure, including the FHA overlay
        # above -- hence last. Leftover is recomputed rather than carried over:
        # the derived loan and the quoted one cover different amounts of debt,
        # so the leftover from the derived figure does not describe this offer.
        if self._quoted_loan_amount is not None:
            self.new_loan_amount = float(self._quoted_loan_amount)
            # A quote is the real lien; it carries no separate UFMIP basis.
            self._ltv_basis_loan_amount = None
            # ...and no separate funding-fee basis either. The fee above was
            # computed against the DERIVED loan, which this line has just
            # discarded, so leaving it set printed a VA FUNDING FEE line on the
            # Liabilities screen for money that is not in the quoted amount --
            # the components stopped summing to the total the rep is quoting.
            # Whatever fee the lender charged is already inside the quote.
            self.va_funding_fee = 0.0
            # FHA's premiums computed against the derived loan go with it: they
            # are a percentage of a base this line has just thrown away.
            self.fha_ufmip = 0.0
            self.fha_monthly_mip = 0.0
            self.fha_annual_mip_rate = None
            self.fha_mip_duration = None
            debt_and_costs = self.new_loan_amount
            if self.fha_details is not None and self.client_level not in (
                LEVEL_VA_CASHOUT,
                LEVEL_IRRRL,
            ):
                # Salvador, 2026-10-19: MIP always counts, quotes included. An
                # FHA quote is the financed lien, so its base is the quote less
                # the 1.75% UFMIP financed into it, and both premiums are
                # worked out from that base -- the same rule as the derived
                # branch above. The monthly MIP then rides on the P&I and both
                # count toward the APR (audit D3).
                quoted_base = self.new_loan_amount / (1 + FHA_UFMIP_RATE)
                quoted_home = float(self.financial_data.get("homeMarketValue") or 0)
                (
                    self.fha_annual_mip_rate,
                    self.fha_mip_duration,
                ) = fha_annual_mip_rate(
                    quoted_base,
                    (quoted_base / quoted_home) if quoted_home > 0 else 0.0,
                    data[48],
                )
                self.fha_ufmip = round(self.new_loan_amount - quoted_base, 2)
                self.fha_monthly_mip = fha_monthly_mip(
                    quoted_base, self.fha_annual_mip_rate
                )
                # LTV on the base, as everywhere else for FHA.
                self._ltv_basis_loan_amount = quoted_base
                debt_and_costs = quoted_base
            self.estimated_closing_cost = debt_and_costs - debt_for_new_loan
            self.leftover_debt = max(0.0, debt_for_new_loan - self.new_loan_amount)
            self.leftover_payment = proportional_leftover_payment(
                original_non_mortgage_balance=self.non_mortgage_balance,
                leftover_debt=self.leftover_debt,
                total_non_mortgage_payment=self.total_monthly_payment
                - float(self._mortgage_payment),
            )

        if self.is_home_equity_loan:
            # Requested cash is funded last, so a loan too small for all of it
            # leaves cash unpaid, not debt: only the debt shortfall is owed.
            self.leftover_debt = max(
                float(self.leftover_debt or 0) - self._requested_cash_out, 0.0
            )
            # The leftover is part of the payoff, which includes the HELOC and
            # second mortgage, so it is scaled against the payoff's payments
            # rather than the non-mortgage ones proportional_leftover_payment
            # assumes.
            self.leftover_payment = (
                self.payoff_payment * self.leftover_debt / self.payoff_balance
                if self.payoff_balance > 0
                else 0.0
            )

        self.new_ltv = calculate_ltv(
            loan_amount=(
                self._ltv_basis_loan_amount
                if self._ltv_basis_loan_amount is not None
                else self.new_loan_amount
            )
            # Combined LTV for the home-equity loan; 0 for every other level.
            + self.senior_lien_balance,
            home_price=float(self.financial_data.get("homeMarketValue") or 0),
        )


        # Base rate (base_rates) + the average rate-sheet LLPA for VA / FHA paper. FHA is the
        # fha_calculations flag (as for the FHA base rate above); VA is level 1 / 2.
        self._rate_family = (
            "fha"
            if self.fha_details is not None
            else "va" if self.client_level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL) else None
        )
        if self.is_home_equity_loan:
            # Flat 12% from base_rates, no LLPAs (Salvador, 2026-10-15).
            self.new_rate_goodloan = self.base_rate
        else:
            self.new_rate_goodloan = calculate_new_rate(
                ltv=self.new_ltv,
                # The base loan, before a financed VA funding fee or UFMIP --
                # the same basis as the LTV above, so a financed fee cannot by
                # itself push a loan over the high-balance line (audit D11).
                loan_amount=(
                    self._ltv_basis_loan_amount
                    if self._ltv_basis_loan_amount is not None
                    else self.new_loan_amount
                ),
                fico_score=data[11],
                today_base_rate=self.base_rate,
                state=self.user_data.get("state"),
                family=self._rate_family,
                purpose="irrrl" if self.client_level == LEVEL_IRRRL else "cash_out",
            )

        # Stored as a percent (7.3750), like mortgage_current_rate; everything
        # downstream wants a decimal.
        if self._quoted_rate is not None:
            self.new_rate_goodloan = float(self._quoted_rate) / 100.0

        if self.new_loan_amount and float(self.new_loan_amount) > 0:
            self.new_payment_without_escrow = calculate_payment_without_escrow(
                annual_interest_rate=self.new_rate_goodloan,
                loan_amount=self.new_loan_amount,
                total_periods=int(
                    self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)
                ),
            )
        else:
            self.new_payment_without_escrow = 0.0

        if self.fha_details is not None and self.new_payment_without_escrow:
            # Monthly MIP rides on top of P&I (not amortized). It flows from here
            # into total_new_payment_with_escrow and the savings delta.
            #
            # EXSTNGIMPL-364, Salvador: "Go ahead and put the grid MIP into the
            # total monthly payment", and "the grid wins. Use the pipeline
            # value only when the grid can't compute." self.fha_monthly_mip is
            # already that choice, made above. It read fha_details.monthly_mip
            # directly, so the grid figure was shown as a line item and then
            # left out of the payment beside it -- the two disagreed on screen
            # for any client where the pipeline and the chart differ, and
            # clients with no pipeline monthly_mip got no MIP in the payment at
            # all.
            self.new_payment_without_escrow = fha_new_monthly_payment(
                amortized_payment=self.new_payment_without_escrow,
                monthly_mip=float(self.fha_monthly_mip or 0),
            )
        # logging.info(f"new payment no escrows  %s", self.new_payment_without_escrow)

        if self.is_home_equity_loan:
            # Taxes and insurance stay escrowed in the first mortgage payment,
            # which the client keeps paying; the home-equity loan carries none.
            self.total_new_payment_with_escrow = self.new_payment_without_escrow
            self.monthly_escrow = 0.0
        else:
            (
                self.total_new_payment_with_escrow,
                self.monthly_escrow,
            ) = total_payment_with_escrow(
                # By financial_data, not data[]: a confirmed homestead
                # exemption zeroes the tax there.
                yearly_property_taxes=self.financial_data.get("propertyTaxes"),
                total_calculated_monthly_payment=self.new_payment_without_escrow,
                yearly_insurance=self.insurance_annual,
            )

        if self.client_level == LEVEL_IRRRL:
            # ISA-07, Salvador: "THE IRRRL WAS ORIGINALLY CODED TO SHOW THE 2
            # SKIPPED MONTHS TO BE USED BY THE BORROWER TO PAY OFF REMAINING
            # DEBT TO MAXIMIZE THE BENEFIT."
            #
            # So the cash the IRRRL sheet prints -- two skipped mortgage
            # payments and the escrow refund -- is what pays the debts off, and
            # a debt only leaves the "after" side if that cash actually clears
            # it. Before this, every non-mortgage payment left the "after" side
            # whatever the cash: a $5,900 cash figure was retiring a $100,000
            # book of debt.
            #
            # Two skipped payments are two of the payment the client makes
            # today, escrow included (current_housing_payment). It read
            # (current_mortgage_payment + escrow) * 2, which counted escrow
            # twice whenever current_mortgage_payment was the payment on file
            # rather than a rebuilt P&I.
            self.two_deferred_payment = (
                self._irrrl_one_skipped_payment * IRRRL_SKIPPED_PAYMENTS
            )
            self.cash_benefit_deferred_payment_5escrows = (
                self.two_deferred_payment
                + self.monthly_escrow * IRRRL_ESCROW_REFUND_MONTHS
            )
            # EXSTNGIMPL-290. The IRRRL letter's third headline figure: a
            # year of the mortgage payment reduction plus the cash handed
            # back at closing.
            #
            # Built on ISA-07's mortgage leg -- current_housing_payment less
            # the new payment, escrow on both sides -- not on the total
            # reduction that adds irrrlPaymentEliminated. Every round of the
            # 290 review turned on comparing like with like, and the debts
            # the skipped-payment cash clears are not the mortgage.
            self.irrrl_mortgage_payment_change = (
                self.current_housing_payment - self.total_new_payment_with_escrow
                if self.current_housing_payment is not None
                else None
            )
            self.first_year_financial_impact_irrrl = (
                first_year_financial_impact_irrrl(
                    self.irrrl_mortgage_payment_change,
                    self.cash_benefit_deferred_payment_5escrows,
                )
            )

            self.irrrl_payoff = irrrl_skipped_payment_payoff(
                self.cash_benefit_deferred_payment_5escrows,
                irrrl_payoff_accounts(
                    self.financial_data,
                    installment_balance=self.install_balance_without_edu,
                    student_loans_included=self.consolidate_student_loans,
                ),
                total_non_mortgage_payment=self.total_non_mortgage_payment,
            )
            # What the client still owes after the payoff, in the same two
            # fields every other product uses for debt its loan did not clear,
            # so every figure built on them (newTotalPaymentGoodLoan, the books,
            # the 15-year scenario) now carries it.
            self.leftover_debt = self.irrrl_payoff["balance_still_owed"]
            self.leftover_payment = self.irrrl_payoff["payment_still_owed"]

            # ISA-07, Salvador: "Gate per VA Guideline". VA guarantees an
            # IRRRL only if it passes 38 U.S.C. 3709's tests, so it is offered
            # only then; irrrl_net_tangible_benefit says which test fails and
            # by how much. Recoupment is measured on principal and interest
            # alone (VA Circular 26-19-22 3.a(3)): today's P&I is the rebuilt
            # one when we rebuilt it, else the payment on file less the same
            # escrow estimate the new payment carries. The costs are the
            # quote's closing costs; the funding fee, which VA leaves out, is
            # carried separately (va_funding_fee) and so is already excluded.
            if self._irrrl_pi_synthesized:
                _current_pi = float(self.current_mortgage_payment or 0)
            else:
                _current_pi = max(
                    float(self.current_housing_payment or 0)
                    - float(self.monthly_escrow or 0),
                    0.0,
                )
            self.irrrl_ntb = irrrl_net_tangible_benefit(
                current_rate_pct=self.financial_data.get("mortgageCurrentRate"),
                new_rate_pct=(
                    float(self.new_rate_goodloan) * 100
                    if self.new_rate_goodloan is not None
                    else None
                ),
                current_pi=_current_pi,
                new_pi=self.new_payment_without_escrow,
                recoupable_costs=self.estimated_closing_cost,
                loan_date=self.effective_loan_date,
                current_rate_estimated=self._current_rate_estimated,
                current_pi_estimated=not self._irrrl_pi_synthesized,
                loan_date_estimated=self._original_loan_date_imputed,
            )

        # EXSTNGIMPL-329. Debt the new loan could NOT absorb is still owed, so
        # it belongs in what the client pays after closing. This read
        # `client_level == 1`, so only VA cash-out counted it: every other
        # consolidating product quoted a payment that ignored the leftover and
        # a saving that therefore could not happen.
        #
        # It bites hardest exactly where the cap is tightest. User 322445,
        # Salvador's file on this ticket, priced as Conventional: the 80% cap
        # leaves $164,117.76 unconsolidated carrying $2,923.31 a month, and the
        # quote showed a $2,674.02 monthly REDUCTION. Counting the leftover, the
        # same file is $249.29 a month WORSE off -- the product costs him money
        # and the page said it saved him. Priced as VA the identical file was
        # right, because the cap is 100%, less is left over, and level 1 was the
        # one branch that counted it.
        #
        # It propagates: monthly_savings_without_taxes -> paymentReduction, ->
        # monthly_savings_with_taxes -> totalMonthlySavingsWithTaxes, and as the
        # extra payment into the savings-applied amortisation, which sets
        # effectiveRateWithGoodLoan and termGoodLoanSavingsApplied. One wrong
        # branch moved six figures on the page.
        #
        # IRRRL IS INCLUDED (ISA-07). It used to be excluded, because its
        # leftover was the whole non-mortgage book scaled by a ratio that could
        # exceed 1, and so its "after" was the new mortgage alone while its
        # "before" carried every other debt. Its leftover is now the debt the
        # skipped payments do NOT pay off, and the payment on it, set just
        # above -- the same meaning as everywhere else.
        #
        # Purchase (7) IS included, deliberately. new_loan_amount sizes its
        # loan from total_current_debt against a 100% cap, exactly as it does
        # for the cash-out family, so a remainder means the same thing for it
        # and is covered by the tests.
        #
        # HELOC (4) counts its leftover too, and adds the first mortgage
        # payment the client keeps making: the home-equity loan pays off
        # everything except the first mortgage, so the "after" figure is that
        # payment plus the new loan's. total_monthly_payment, the "before",
        # already includes it, so savings compare like with like.
        #
        # Everything else uses max(leftover, 0), which is 0 when a loan absorbed
        # the whole debt -- so products that never leave a remainder are
        # unaffected.
        if self.is_home_equity_loan:
            self.total_new_liability_payment = (
                self.kept_mortgage_payment
                + self.total_new_payment_with_escrow
                + max(self.leftover_payment, 0)
            )
        else:
            self.total_new_liability_payment = self.total_new_payment_with_escrow + max(
                self.leftover_payment, 0
            )

        # Negative means the payment goes UP; the IRRRL sheet says so.
        self.monthly_savings_without_taxes = monthly_savings_without_taxes(
            previous_monthly_payment=self.total_monthly_payment,
            new_monthly_payment=self.total_new_liability_payment,
        )

        self.monthly_tax_savings_goodloan = monthly_tax_savings(
            current_mortgage_balance=self._mortgage_balance,
            new_rate_with_goodloan=self.new_rate_goodloan,
            property_taxes=self.financial_data.get("propertyTaxes") or 0,
        )

        self.current_monthly_tax_savings = monthly_tax_savings(
            current_mortgage_balance=float(self._mortgage_balance),
            # EXSTNGIMPL-160: this was the one rate site that read the column
            # raw. Every other caller resolves first; an unresolved 0 here
            # zeroes the client's *current* interest deduction and so inflates
            # the savings delta we quote them.
            new_rate_with_goodloan=float(
                resolve_unknown_mortgage_rate(data[31], data[29])
            )
            / 100,
            property_taxes=self.financial_data.get("propertyTaxes") or 0,
        )
        if self.is_home_equity_loan:
            # The first mortgage, and the deduction on it, do not change. The
            # figure above prices every mortgage balance at the new rate, which
            # for a 12% second lien would invent a deduction on a first
            # mortgage the client still holds at its own rate. Interest on
            # home equity spent paying off cards is not deductible either.
            self.monthly_tax_savings_goodloan = self.current_monthly_tax_savings
        # Tax "savings" is a deduction delta, not cash savings. A lower GoodLoan
        # rate means less deductible interest, so the raw delta can be negative.
        # Floor at 0 — same commercial treatment as extra_payment below.
        self.monthly_tax_savings_delta = max(
            self.monthly_tax_savings_goodloan - self.current_monthly_tax_savings,
            0.0,
        )
        self.monthly_savings_with_taxes = total_monthly_savings_with_tax(
            monthly_savings=self.monthly_savings_without_taxes,
            tax_savings=self.monthly_tax_savings_delta,
        )
        # What the client puts toward the loan each month under "reinvestment
        # of monthly savings". The tax delta is only added on top of real cash
        # savings: when the new payment costs more, a rate rise makes the delta
        # positive (more deductible interest) and used to turn -$259.66 of cash
        # savings into +$111.22 of "prepayment", quoting a shorter term to a
        # client who saves nothing.
        self.reinvested_monthly_savings = (
            max(self.monthly_savings_with_taxes, 0)
            if self.monthly_savings_without_taxes > 0
            else 0
        )

        (
            self.interest_goodloan_when_savings_applied,
            self.term_when_savings_applied,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            total_periods=data[48],  # New term with goodloan
            extra_payment=self.reinvested_monthly_savings,
        )


        (
            self.interest_with_highest_mortgage,
            _,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=float(self.financial_data.get("mortgageCurrentRate"))
            / 100,
            loan_amount=float(self.financial_data.get("mortgageHighestBalance")),
            total_periods=int(self.financial_data.get("mortgageTermLength")),
            extra_payment=0,
        )

        # The blended rate is compared with the GoodLoan effective rate, so it
        # covers the debt the new loan replaces. For the home-equity loan that
        # is the payoff alone: blending in a first mortgage the client keeps
        # would set a 12% second lien against, say, a 3% first.
        if self.is_home_equity_loan:
            _replaced_interest = float(self.total_interest_to_pay) - (
                find_mortgage_interest_over_the_term(
                    float(self.financial_data.get("mortgageOverallBalance") or 0),
                    float(self.financial_data.get("mortgageCurrentRate") or 0),
                    int(self.financial_data.get("mortgageTermLength") or 0),
                )
            )
            _replaced_principal = self.payoff_balance
        else:
            _replaced_interest = self.total_interest_to_pay
            _replaced_principal = self.total_current_balance
        _blended_raw = (
            calculate_effective_monthly_rate(
                total_interest=_replaced_interest,
                principal=_replaced_principal,
            )
            * 12
        )
        if (
            _blended_raw is None
            or not math.isfinite(_blended_raw)
            or _blended_raw < 0
            or _blended_raw > 1
        ):
            self.blended_rate = None
        else:
            self.blended_rate = round(_blended_raw, 5)

        _rate_raw = (
            calculate_effective_monthly_rate(
                total_interest=self.interest_goodloan_when_savings_applied,
                principal=self.new_loan_amount,
            )
            * 12
        )
        if (
            _rate_raw is None
            or not math.isfinite(_rate_raw)
            or _rate_raw < 0
            or _rate_raw > 1
        ):
            self.effective_rate_goodloan = None
        else:
            self.effective_rate_goodloan = round(_rate_raw, 5)

        self.difference_in_month_for_the_current_mortgage = date_difference_in_months(
            date_str=str(self.effective_loan_date)  # Original Loan Date
        )

        self.remaining_term_for_the_current_mortgage = calculate_the_remaining_term(
            difference_in_months=self.difference_in_month_for_the_current_mortgage,
            original_term=data[32],  # Mortgage term
        )

        _rem = self.remaining_term_for_the_current_mortgage
        _term = self.term_when_savings_applied
        self.term_reduction_with_savings_to_remaining_term = (
            (_rem - _term) / 12 if _rem is not None and _term is not None else 0
        )
        self.term_reduction_with_savings_to_30years_term = (
            (360 - _term) / 12 if _term is not None else 0
        )

        if _rem is not None and _rem > 0:
            self.monthly_home_equity_with_current_plan = (
                calculate_home_equity_created_monthly(
                    loan_amount=subject_property_mortgage_balance(self.financial_data),
                    remaining_term=_rem,
                )
            )
        else:
            self.monthly_home_equity_with_current_plan = 0

        self.monthly_home_equity_with_goodloan = calculate_home_equity_created_monthly(
            loan_amount=self.new_loan_amount,
            remaining_term=self.term_when_savings_applied,  # new term with goodloan
            savings_applied=0,
        )

        self.monthly_home_equity_with_goodloan_no_savings_applied = (
            calculate_home_equity_created_monthly(
                loan_amount=self.new_loan_amount,
                remaining_term=self.term_when_savings_applied,  # new term with goodloan
                savings_applied=self.reinvested_monthly_savings,
            )
        )

        self.yearly_networth_contribution = self.monthly_home_equity_with_goodloan * 12

        # For the home-equity loan the payment it replaces is the payoff's,
        # since the first mortgage payment is made either way.
        self.max_term_reduction_term = calculate_loan_term_for_specific_savings(
            mortgage_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            yearly_property_taxes=self.financial_data.get("propertyTaxes"),  # Property taxes
            current_total_payment=(
                self.payoff_payment
                if self.is_home_equity_loan
                else self.total_monthly_payment
            ),
            desired_savings=0,
            yearly_insurance=self.insurance_annual,
            include_escrow=not self.is_home_equity_loan,
        )

        try:
            self.one_dollar_saves_days = how_many_days_one_dollar_saves(
                min_term=self.max_term_reduction_term,
                max_savings=self.monthly_savings_with_taxes,
                max_term=data[48],  # new term with goodloan
            )
        except ValueError:
            self.one_dollar_saves_days = -1

        self.interest_goodloan_over_30_years = find_mortgage_interest_over_the_term(
            balance=self.new_loan_amount,
            annual_rate=self.new_rate_goodloan
            * 100,  # The function is designed to take 500 as 5%
            term_months=data[48],  # new term with goodloan
        )

        self.each_day_reduction_saves_in_interest = each_day_reduction_saves_money(
            interest_over_30_years=self.interest_goodloan_over_30_years,
            interest_with_reinvestment=self.interest_goodloan_when_savings_applied,
            min_term=self.max_term_reduction_term,
            max_term=data[48],  # new term with goodloan
        )

        self.fico_score_to_skyrocket = fico_score_skyrocket(
            fico_score=data[11]  # Database fico score
        )

        self.one_dollar_saves_money = (
            self.one_dollar_saves_days * self.each_day_reduction_saves_in_interest
        )

        self.potential_tax_benefits_first_year = (
            potential_tax_benefit_starting_first_year(
                current_mortgage_balance=self.financial_data.get("mortgageOverallBalance"),  # Mortgage balance
                yearly_new_rate=self.new_rate_goodloan,
                yearly_property_taxes=self.financial_data.get("propertyTaxes"),  # Property taxes
            )
        )
        self.current_tax_benefit = (
            potential_tax_benefit_starting_first_year(
                current_mortgage_balance=self.financial_data.get("mortgageOverallBalance"),
                yearly_new_rate= self.financial_data.get("mortgageCurrentRate", 4)/100,  # current rate. 4 as a default
                yearly_property_taxes=self.financial_data.get("propertyTaxes"),
            )
        )
        # Same floor as monthly_tax_savings_delta: a lower rate can shrink the
        # deductible-interest benefit; never show that as a negative "difference".
        if self.is_home_equity_loan:
            # As for monthly_tax_savings_goodloan: the first mortgage and its
            # deduction stay as they are.
            self.potential_tax_benefits_first_year = self.current_tax_benefit
        self.yearly_tax_benefit_difference = max(
            float(self.potential_tax_benefits_first_year or 0)
            - float(self.current_tax_benefit or 0),
            0.0,
        )

        self.apr = self.calculate_apr(
            new_term_with_goodloan=self.financial_data.get(
                "newTermWithGoodloan", DEFAULT_LOAN_TERM
            )
        )

        # Purchase year, else the loan year; neither readable -> no inflation
        # figures. purchase_date is DD/MM/YYYY but the lockout backfill wrote
        # YYYYMMDD, whose last four digits read as years like 427 or 1216.
        inflation_from = parse_purchase_date(
            self.financial_data.get("purchaseDate")
        ) or parse_date(self.financial_data.get("originalLoanDate"))
        self.year_to_use_for_inflation = inflation_from.year if inflation_from else None

        cpi_data_previous = get_cpi_data_for_year(self.year_to_use_for_inflation)
        cpi_data_current = get_cpi_data_for_year(datetime.now().year)

        if cpi_data_previous is None:
            logging.warning(
                f"CPI data for the year {self.year_to_use_for_inflation} is not available."
            )
            cpi_data_previous = {}
        if cpi_data_current is None:
            logging.warning(f"CPI data for the current year is not available.")
            cpi_data_current = {}

        categories = ["housing", "auto", "food", "energy"]
        for category in categories:
            cpi_previous = cpi_data_previous.get(category)
            cpi_current = cpi_data_current.get(category)
            inflation_rate = calculate_inflation(cpi_previous, cpi_current)
            setattr(self, f"inflation_rate_for_{category}", inflation_rate)

        # EXSTNGIMPL-311: two skipped MORTGAGE payments, not two months of the
        # client's entire outlay.
        #
        # This read total_monthly_payment for every level except IRRRL -- the
        # mortgage PLUS every consumer debt. Deferring a mortgage defers the
        # mortgage; the credit cards still want paying. On client 331584 it
        # produced $44,444 of "deferred payments" against a $5,323 mortgage,
        # because her $16,899 revolving payment was counted as cash the
        # refinance frees up.
        #
        # The escrow term was `monthly_escrow * (client_level - 1)`, which is
        # arithmetic on a CATEGORY. Level names a product -- 1 VA cash-out,
        # 2 IRRRL, 3 FHA, 5 DSCR, 8 general cash-out -- not a quantity. The
        # multiplier only ever meant "add escrow for IRRRL", whose payment is
        # P&I and needs it; at level 5 it silently added four months of escrow
        # to a two-payment figure, and at level 8, seven.
        #
        # IRRRL is set earlier, beside the payoff it funds (ISA-07): its
        # twoDeferredPayments and cashBenefitDeferredPayment5Escrows are the
        # cash that pays the client's other debts off, so they have to exist
        # before the payment reduction is worked out.
        if self.client_level != LEVEL_IRRRL:
            if self.is_home_equity_loan:
                # A refinance skips payments on the mortgage it replaces. The
                # home-equity loan replaces no mortgage, so the client keeps
                # paying it and nothing is deferred; with no new escrow account
                # there is no escrow refund either (monthly_escrow is 0).
                self.two_deferred_payment = 0.0
            else:
                self.two_deferred_payment = float(self._mortgage_payment or 0) * 2
            self.cash_benefit_deferred_payment_5escrows = (
                self.two_deferred_payment
                + self.monthly_escrow * ESCROW_REFUND_MONTHS
            )

        self.wealth_created_monthly_irrrl = (
            self.monthly_home_equity_with_goodloan_no_savings_applied
            + self.monthly_savings_without_taxes
        )

        # The principal the client owes TODAY, which is what their CURRENT rate
        # applies to -- so every financed fee has to come back out of it.
        #
        # EXSTNGIMPL-293 review: new_loan_amount carries the financed VA
        # funding fee and estimated_closing_cost does not, so without the
        # subtraction this reads the client's existing debt as larger than it
        # is and overstates their current interest by fee x rate / 12.
        # first_month_principal_payment_current is their payment MINUS this
        # figure, so it is understated by exactly the same amount -- the pair
        # is shown as the split of a payment they are making today, and the
        # fee is part of neither.
        #
        # PRE-EXISTING AND NOT FIXED HERE: FHA has the identical defect with
        # its financed UFMIP. The overlay sets new_loan_amount to
        # fha_base * 1.0175 and estimated_closing_cost to
        # fha_base - debt_for_new_loan, so this expression yields
        # debt + 0.0175 * fha_base. That is a live product (6,316 clients) and
        # a separate change; adding `- ufmip` to the line below fixes it, but
        # it moves figures on shipped FHA quotes and belongs in its own ticket.
        # EXSTNGIMPL-384 item 2. The FHA half of this was left as a known
        # defect by 293 and is fixed here: the financed UFMIP was counted as
        # debt the client already owes, so "current interest" read high and
        # "current principal" low by the same amount on every FHA client. The
        # note 293 left said adding `- ufmip` is the fix, and this is it.
        debt_being_refinanced = (
            float(self.new_loan_amount)
            - float(self.va_funding_fee or 0)
            - float(getattr(self, "fha_ufmip", 0) or 0)
            - float(self.estimated_closing_cost or 0)
        )
        self.first_month_interest_payment_current = (
            debt_being_refinanced
            * float(self.financial_data.get("mortgageCurrentRate"))
            / 100
            / 12
        )
        self.first_month_interest_payment_goodloan = (
            self.new_loan_amount * self.new_rate_goodloan / 12
        )

        self.first_month_principal_payment_current = (
            (self.current_mortgage_payment if self.client_level == 2 else self.total_monthly_payment)
            - self.first_month_interest_payment_current
        )
        if self.is_home_equity_loan:
            # The debt the home-equity loan replaces is the funded payoff, at
            # the payoff's own blended rate rather than the first mortgage's,
            # and the payment it replaces is the payoff's.
            _replaced = max(self.payoff_balance - float(self.leftover_debt or 0), 0.0)
            self.first_month_interest_payment_current = (
                _replaced * float(self.blended_rate or 0) / 12
            )
            self.first_month_principal_payment_current = (
                self.payoff_payment
                - max(self.leftover_payment, 0)
                - self.first_month_interest_payment_current
            )
        self.first_month_principal_payment_goodloan = (
            self.new_payment_without_escrow - self.first_month_interest_payment_goodloan
        )

        # EXSTNGIMPL-387. Measured on the POST-fee loan, so a financed VA
        # funding fee is not offered back as equity the client can still
        # borrow, and floored so FHA's on-top UFMIP cannot print a negative.
        _home_price = float(self.financial_data.get("homeMarketValue") or 0)
        _cap = max_ltv_cap_for_level(self.client_level)
        self.additional_cash_available = additional_cash_available(
            _home_price,
            self.new_loan_amount,
            max_ltv_cap=_cap,
            senior_lien_balance=self.senior_lien_balance,
        )
        # The books print this as an equation: basis - loan = additional. With
        # the cap applied only to the result, a 0.8-cap client read
        # "$1,000,000 - $700,000 = $100,000". So the FIRST operand is the
        # capped basis too, and the three cells agree again. Identical to the
        # home value for every 1.0-cap product, which is 229,046 of 229,076
        # rows; only DSCR, Conventional and general cash-out see a difference.
        self.cash_out_basis_value = round(_cap * _home_price, 2)
        # The label over that first cell. At a 1.0 cap the basis IS the home
        # value and the books say so; at 0.8 it is not, and calling $800,000
        # the "estimated home value" of a $1,000,000 house is wrong on a page
        # the client reads. The books switch to "80% OF HOME VALUE" on this.
        #
        # NOT YET RIGHT FOR THE HOME-EQUITY LOAN: its basis is cap x home
        # value MINUS the first mortgage, but this cell is labelled "80% OF
        # HOME VALUE", so it keeps the labelled figure and the printed equation
        # is off by the first mortgage. The books need a home-equity version.
        self.cash_out_basis_pct = round(_cap * 100)
        self.total_cash_available = calculate_total_cash_available(
            # The debt the loan clears: for the home-equity loan that includes
            # the HELOC or second mortgage it pays off.
            total_non_mortgage_debt=(
                self.payoff_balance
                if self.is_home_equity_loan
                else self.non_mortgage_balance
            ),
            new_loan_amount=self.new_loan_amount,
            home_price=_home_price,
            max_ltv_cap=_cap,
            senior_lien_balance=self.senior_lien_balance,
        )

        self.future_current_balance_with_goodloan_term = projected_balance(
            principal=float(self.financial_data.get("mortgageOverallBalance")),
            annual_rate_pct=float(self.financial_data.get("mortgageCurrentRate")),
            monthly_pmt=float(self.financial_data.get("mortgageMonthlyPayment")) - self.monthly_escrow,
            months=self.term_when_savings_applied,
        ) + self._revolving_priced

        invest_rate = 0.099
        monthly_sav = float(self.reinvested_monthly_savings)

        self.fv_in_10y = future_value_monthly_investment(monthly_sav, invest_rate, 10)
        self.fv_in_15y = future_value_monthly_investment(monthly_sav, invest_rate, 15)
        self.fv_in_20y = future_value_monthly_investment(monthly_sav, invest_rate, 20)
        self.fv_in_30y = future_value_monthly_investment(monthly_sav, invest_rate, 30)

        self.fv_in_near_term = future_value_monthly_investment(monthly_sav, 0.04, 5)
        self.fv_in_middle_term = future_value_monthly_investment(monthly_sav, 0.05, 10)
        self.fv_in_long_term = future_value_monthly_investment(monthly_sav, 0.07, 20)

        milestones = amortization_milestones_by_principal(
            principal=float(self.new_loan_amount),
            annual_rate_decimal=float(self.new_rate_goodloan),
            monthly_payment=float(self.new_payment_without_escrow),
            extra_payment=float(self.reinvested_monthly_savings),
        )

        credit_balance = float(self.financial_data.get("revolvingDebt") or 0.0)
        car_balance = float(self.financial_data.get("autoLoanTotalBalance") or 0.0)
        installment_balance = float(self.install_balance_without_edu or 0.0)

        self.interest_payment_breakdown = {
            "creditCards": interest_breakdown(credit_balance, CREDIT_APR_DISPLAY),
            "carLoan": interest_breakdown(car_balance, CAR_APR_DISPLAY),
            "installment": interest_breakdown(installment_balance, INSTALLMENT_APR_DISPLAY),
        }

        purchase_price = float(self.financial_data.get("purchasePrice") or 0)
        original_loan = float(self.financial_data.get("originalLoanAmount") or 0)
        current_balance = subject_property_mortgage_balance(self.financial_data)
        home_value = float(self.financial_data.get("homeMarketValue") or 0)

        self.down_payment = max(purchase_price - original_loan, 0)
        self.total_available_equity = max(home_value - current_balance, 0)

        # Equity the owner put in with their own money: the down payment plus
        # every dollar of principal since. Measuring it from original_loan_amount
        # -- the balance the day the loan funded -- silently dropped the down
        # payment into neither bucket: user 346868 bought at $630,000 with
        # $81,750 down, and that $81,750 showed up in no piece of the graph, so
        # the pieces came up short of totalAvailableEquity by exactly that much.
        # Purchase price is the right basis; purchase_price - current_balance is
        # down payment + principal paid in one figure. With no purchase price on
        # file the split is unknowable, so fall back to the loan: principal paid
        # is still real, the down payment simply is not known.
        owner_basis = purchase_price if purchase_price > 0 else original_loan
        self.equity_through_payments = min(
            max(owner_basis - current_balance, 0), self.total_available_equity
        )
        # Everything the owner did not put in is appreciation. Taking it as the
        # remainder keeps the two pieces reconstructing totalAvailableEquity for
        # every client -- including a cash-out refi whose balance now exceeds the
        # purchase price, and a home worth less than it cost, both of which the
        # standalone home_value - purchase_price overstated.
        self.equity_through_ownership = (
            self.total_available_equity - self.equity_through_payments
        )

        (
            self.extra_cash_scenario2,
            self.term_with_scenario2,
            self.flag_scenario2,
            self.savings_with_scenario2,
        ) = calculate_cash_and_term_for_specific_savings(
            mortgage_rate=self.new_rate_goodloan,
            current_loan_amount=self.new_loan_amount,
            yearly_property_taxes=float(self.financial_data.get("propertyTaxes")),
            current_total_payment=(
                self.payoff_payment
                if self.is_home_equity_loan
                else self.total_monthly_payment
            ),
            current_savings=self.monthly_savings_without_taxes,
            home_value=float(self.financial_data.get("homeMarketValue") or 0),
            max_ltv=max_ltv_cap_for_level(self.client_level),
            term_months=int(
                self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)
            ),
            yearly_insurance=self.insurance_annual,
            senior_lien_balance=self.senior_lien_balance,
            include_escrow=not self.is_home_equity_loan,
        )

        (
            _,
            self.term_when_savings_applied_plus_500,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            total_periods=int(
                self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)),
            extra_payment=self.reinvested_monthly_savings + 500,
        )

        # What paying a further PRESENTATION_EXTRA_PAYMENT a month, on top of
        # the reinvested savings, saves in interest (the webapp's IRRRL
        # savings tile, which used to re-amortize it client-side).
        (
            _interest_with_extra,
            _term_with_extra,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            total_periods=int(
                self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)),
            extra_payment=self.reinvested_monthly_savings + PRESENTATION_EXTRA_PAYMENT,
        )
        if -1 in (_interest_with_extra, self.interest_goodloan_when_savings_applied):
            self.interest_saved_with_extra_payment = None  # either run failed
        else:
            self.interest_saved_with_extra_payment = additional_payment_shaves_off(
                self.term_when_savings_applied,
                self.interest_goodloan_when_savings_applied,
                _term_with_extra,
                _interest_with_extra,
            )[1]

        (
            _,
            self.term_when_savings_applied_plus_1000,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            total_periods=int(
                self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)),
            extra_payment=self.reinvested_monthly_savings + 1000,
        )

        (
            _,
            self.term_when_savings_applied_plus_1500,
        ) = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=self.new_rate_goodloan,
            loan_amount=self.new_loan_amount,
            total_periods=int(
                self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)),
            extra_payment=self.reinvested_monthly_savings + 1500,
        )

        mortgage_monthly_interest = interest_breakdown(
            float(self.financial_data.get("mortgageOverallBalance") or 0.0),
            float(self.financial_data.get("mortgageCurrentRate") or 0.0),
        )["monthly"]

        cc_monthly = float(self.interest_payment_breakdown.get("creditCards", {}).get("monthly", 0.0) or 0.0)
        car_monthly = float(self.interest_payment_breakdown.get("carLoan", {}).get("monthly", 0.0) or 0.0)
        inst_monthly = float(self.interest_payment_breakdown.get("installment", {}).get("monthly", 0.0) or 0.0)

        self.interest_monthly_total = round(
            float(mortgage_monthly_interest or 0.0) + cc_monthly + car_monthly + inst_monthly, 2
        )
        self.possible_disability = determine_possible_disability(
            purchase_price, original_loan
        )
        # EXSTNGIMPL-384. Shown to the rep as a prompt; never read by the fee.
        self.va_fee_exempt_suggested = va_funding_fee_exempt_suggested(
            purchase_price, original_loan
        )

        open_accounts_payments = "all"
        try:
            open_accounts_for_calc = int(float(self.open_accounts_count))
        except (TypeError, ValueError, OverflowError):
            open_accounts_for_calc = None

        if open_accounts_for_calc is not None and open_accounts_for_calc >= 3:
            try:
                term_months_for_calc = int(float(self.term_when_savings_applied or 0))
            except (TypeError, ValueError, OverflowError):
                term_months_for_calc = 0

            term_months_for_calc = max(term_months_for_calc, 0)
            open_accounts_payments = open_accounts_for_calc * term_months_for_calc

        self.total_monthly_payments_eliminated = open_accounts_payments
        # Over the debts this run was given. views.get_user_financial_data
        # recomputes both from the all-debts run when the rep left accounts
        # unticked (estimated_annual_income's docstring says why).
        self.annual_income = estimated_annual_income(
            self.debt_to_income, self.total_monthly_payment
        )
        self.new_dti = new_debt_to_income(
            self.annual_income, self.total_new_liability_payment
        )


        self.financial_calculations = {
            "baseGoodloanRate": self.base_rate,
            "personalizedGoodloanRate": self.new_rate_goodloan,
            "newLoanAmountGoodLoan": self.new_loan_amount,
            "leftoverBalance": self.leftover_debt,
            "estimatedClosingCost": self.estimated_closing_cost,
            # EXSTNGIMPL-293: its own figure, so the Liabilities screen can
            # show how the loan is built rather than only its total.
            "vaFundingFee": self.va_funding_fee,
            "newRateGoodLoan": self.new_rate_goodloan,
            "newPaymentGoodLoanNoEscrow": self.new_payment_without_escrow,
            # EXSTNGIMPL-377. This is the figure a panel prints beside
            # paymentReduction, so the two must share a base. It read
            # total_new_payment_with_escrow, which EXCLUDES leftover, while
            # paymentReduction derives from total_new_liability_payment, which
            # includes it -- so Current minus New did not give the Reduction
            # printed next to it, by exactly max(leftover_payment, 0).
            #
            # Now the total. The mortgage-only figure it used to carry has its
            # own key below, because a breakdown still needs it: the client
            # PDF prints "Amount Going Towards Mortgage" against this and
            # "Consumer Debt" against leftoverPayment, and had this become the
            # total while that row stayed, the PDF would have counted the
            # leftover twice in front of the borrower.
            "newTotalPaymentGoodLoan": self.total_new_liability_payment,
            # The new loan's own payment, WITHOUT the debt it could not
            # absorb. Only for breakdowns that show the leftover separately.
            "newMortgagePaymentGoodLoan": self.total_new_payment_with_escrow,
            "totalLiabilityPayment": self.total_new_liability_payment,
            "leftoverPayment": self.leftover_payment,
            "paymentReduction": self.monthly_savings_without_taxes,
            "monthlyTaxSavingsWithGoodloan":self.monthly_tax_savings_goodloan,
            "monthlyTaxSavings": self.monthly_tax_savings_delta,
            "totalMonthlySavingsWithTaxes": self.monthly_savings_with_taxes,
            "isFhaClient": self.fha_details is not None,
            # EXSTNGIMPL-293. Read the computed attributes, not fha_details
            # directly: the pipeline leaves monthly_mip NULL on some rows, and
            # these fall back to jane's HUD chart rather than reporting a
            # borrower's mortgage insurance as nothing.
            "fhaMonthlyMip": self.fha_monthly_mip or None,
            "fhaUfmip": self.fha_ufmip or None,
            # The rate and how long it is charged -- neither is in
            # fha_calculations, and "0.55% for 11 years" is what makes the
            # monthly figure checkable by a rep.
            "fhaAnnualMipRate": self.fha_annual_mip_rate,
            "fhaMipDuration": self.fha_mip_duration,
            "fhaNewOfferedLoan": float(self.fha_details.new_offered_loan_amount or 0) if self.fha_details else None,
            "fhaCountyName": self.fha_details.county_name if self.fha_details else None,
            "fhaLoanCapped": self.fha_details.loan_capped if self.fha_details else None,
            "totalCreditCardInterestWithQuickRepay": self.credit_card_interest_quick_repay,
            "thatsEnoughToBuyHowManyCarsWithCreditCardInterest": self.enough_to_buy_car_from_interest,
            "totalCreditCardInterestWithCurrentHabits": self.credit_card_interest_to_pay,
            "totalInterestToBePaid": self.total_interest_to_pay,
            "totalInterestToBePaidOnHighestMortgage": self.interest_with_highest_mortgage,
            "firstMonthInterestPaymentCurrent": self.first_month_interest_payment_current,
            "firstMonthInterestPaymentGoodloan": self.first_month_interest_payment_goodloan,
            "firstMonthPrincipalPaymentCurrent": self.first_month_principal_payment_current, # Todo the number is wrong
            "firstMonthPrincipalPaymentGoodloan": self.first_month_principal_payment_goodloan,
            "ageWhenCurrentDebtPaid": self.age_when_debt_is_paid,
            "nonMortgageBalance": self.non_mortgage_balance,
            "totalCurrentBalance": self.total_current_balance,
            # First mortgage + second mortgage + HELOC: the mortgage side of
            # totalCurrentBalance, the same figure the payoff is built on.
            "totalMortgageBalance": self._mortgage_balance,
            "totalMortgagePayment": self._mortgage_payment,
            "totalNonMortgagePayment": self.total_non_mortgage_payment,
            # What the client pays monthly on the debts this run's plan pays
            # off: every non-mortgage payment plus the junior liens (second
            # mortgage, HELOC) on the mortgage side -- not the first mortgage
            # being refinanced, and not insurance paid outside escrow (which
            # total_monthly_payment carries). The email recap's "$Y monthly".
            "planPayoffPayment": float(self.total_non_mortgage_payment or 0)
            + max(
                float(self._mortgage_payment or 0)
                - float(self.financial_data.get("mortgageMonthlyPayment") or 0),
                0.0,
            ),
            "totalMonthlyPayment": self.total_monthly_payment,
            "estimatedMonthlyEscrow": self.monthly_escrow,
            "twoDeferredPayments": self.two_deferred_payment,
            "cashBenefitDeferredPayment5Escrows": self.cash_benefit_deferred_payment_5escrows,
            # ISA-07, IRRRL only (None otherwise). The payment reduction is
            # (currentHousingPayment - newMortgagePaymentGoodLoan) + irrrlPaymentEliminated:
            # the mortgage leg like for like, plus the debt payments the
            # skipped-payment cash actually pays off. pdf_irrrl.html prints both.
            "currentHousingPayment": self.current_housing_payment,
            # EXSTNGIMPL-290. The rate on the SAME loan the new rate replaces.
            # The band was showing currentBlendedRate, which blends the
            # mortgage with the client's consumer debt -- 218824 reads 7.512%
            # against an actual mortgage rate of 2.60%, so a rate RISE
            # rendered as a reduction. A decimal fraction, to match
            # newRateGoodLoan; financialData keeps it as a percent.
            "irrrlCurrentRate": (
                float(self.financial_data.get("mortgageCurrentRate")) / 100
                if self.financial_data.get("mortgageCurrentRate") not in (None, "")
                else None
            ),
            "firstYearFinancialImpactIrrrl": self.first_year_financial_impact_irrrl,
            "irrrlMortgagePaymentChange": (
                self.current_housing_payment - self.total_new_payment_with_escrow
                if self.current_housing_payment is not None
                else None
            ),
            "irrrlPayoffCash": (self.irrrl_payoff or {}).get("cash"),
            "irrrlPayoffCashUsed": (self.irrrl_payoff or {}).get("cash_used"),
            "irrrlPayoffCashLeft": (self.irrrl_payoff or {}).get("cash_left"),
            "irrrlPaymentEliminated": (self.irrrl_payoff or {}).get("payment_eliminated"),
            "irrrlPaymentStillOwed": (self.irrrl_payoff or {}).get("payment_still_owed"),
            "irrrlBalanceStillOwed": (self.irrrl_payoff or {}).get("balance_still_owed"),
            "irrrlPaidOff": (self.irrrl_payoff or {}).get("paid_off"),
            "irrrlStillOwed": (self.irrrl_payoff or {}).get("still_owed"),
            # ISA-07, IRRRL only (None otherwise): VA's net tangible benefit
            # test. irrrlNtbPasses False means the IRRRL is NOT an offer: the
            # rep sees why, and every document raises IrrrlNotOffered.
            "irrrlNtb": self.irrrl_ntb,
            "irrrlNtbPasses": (
                self.irrrl_ntb.get("passes") if self.irrrl_ntb is not None else None
            ),
            # The escrow refund check on the IRRRL sheet, so the template does
            # not hard-code the number of months (it said |mul:5).
            "escrowRefundMonths": ESCROW_REFUND_MONTHS,
            "escrowRefundCheck": float(self.monthly_escrow or 0) * ESCROW_REFUND_MONTHS,
            "interestWithGoodLoanSavingsApplied": self.interest_goodloan_when_savings_applied,
            "termGoodLoanSavingsApplied": self.term_when_savings_applied,
            "currentBlendedRate": self.blended_rate,
            "effectiveRateWithGoodLoan": self.effective_rate_goodloan,
            "remainingTermCurrentMortgage": self.remaining_term_for_the_current_mortgage,
            "termReductionWithSavingsAppliedToRemainingTerm": self.term_reduction_with_savings_to_remaining_term,
            "termReductionWithSavingsAppliedTo30Years": self.term_reduction_with_savings_to_30years_term,
            "monthlyHomeEquityCurrently": self.monthly_home_equity_with_current_plan,
            "monthlyHomeEquityGoodloanWithSavings": self.monthly_home_equity_with_goodloan,
            "monthlyHomeEquityGoodloanNoSavings": self.monthly_home_equity_with_goodloan_no_savings_applied,
            "wealthCreatedMonthlyIRRRL": self.wealth_created_monthly_irrrl,
            "yearlyNetWorthContribution": self.yearly_networth_contribution,
            "termScenarioMaxTermReduction": self.max_term_reduction_term,
            "oneDollarSavesDays": self.one_dollar_saves_days,
            "eachDayReductionSavesInInterest": self.each_day_reduction_saves_in_interest,
            "soOneDollarYouPutIntoLoanPayment": self.one_dollar_saves_money,
            "currentYearlyTaxBenefit": self.current_tax_benefit,
            "potentialTaxBenefitsStartingFirstYear": self.potential_tax_benefits_first_year,
            "yearlyTaxBenefitDifference": self.yearly_tax_benefit_difference,
            "ficoScoreSkyrocket": self.fico_score_to_skyrocket,
            "totalAvailableCashOut": self.total_cash_available,
            # The "estimated additional cash available" row. The books used to
            # subtract in the template, unfloored; EXSTNGIMPL-387.
            "additionalCashAvailable": self.additional_cash_available,
            # The first operand of that equation; see cash_out_basis_value.
            "cashOutBasisValue": self.cash_out_basis_value,
            # The cap behind it, as a whole percent, so the books can label
            # the cell honestly. 100 for every product but DSCR,
            # Conventional and general cash-out.
            "cashOutBasisPercent": self.cash_out_basis_pct,
            # EXSTNGIMPL-360 R4: the cash a rep added with "Add Cash", so the
            # Liabilities screen can show it as ONE line item. Without this the
            # amount was only visible as a transient note under the button and
            # as a silent uplift inside newLoanAmountGoodLoan -- the rep could
            # see the loan grow but not what grew it.
            "requestedCashOut": self._requested_cash_out,
            "estimatedAPR": self.apr,
            "yearToUseForInflation": self.year_to_use_for_inflation,
            "inflationRateForHousing": self.inflation_rate_for_housing,
            "inflationRateForAuto": self.inflation_rate_for_auto,
            "inflationRateForFood": self.inflation_rate_for_food,
            "inflationRateForEnergy": self.inflation_rate_for_energy,
            "futureBalanceWithGoodloanTerm": self.future_current_balance_with_goodloan_term,
            # Savings Invested outputs
            "savingsInvestedSNP10y": self.fv_in_10y,
            "savingsInvestedSNP15y": self.fv_in_15y,
            "savingsInvestedSNP20y": self.fv_in_20y,
            "savingsInvestedSNP30y": self.fv_in_30y,
            "savingsInvestedHYSA5years": self.fv_in_near_term,
            "savingsInvestedMidTerm10years": self.fv_in_middle_term,
            "savingsInvestedLongTerm20years": self.fv_in_long_term,
            # Milestone outputs
            "firstThirdDurationMonths": milestones["durations"]["firstThirdMonths"],
            "secondThirdDurationMonths": milestones["durations"]["secondThirdMonths"],
            "finalThirdDurationMonths": milestones["durations"]["finalThirdMonths"],
            "firstThirdDurationPretty": milestones["durations"]["firstThirdAsYearsMonths"],
            "secondThirdDurationPretty": milestones["durations"]["secondThirdAsYearsMonths"],
            "finalThirdDurationPretty": milestones["durations"]["finalThirdAsYearsMonths"],
            "overallTermPretty": milestones["durations"]["overallAsYearsMonths"],
            "balanceAfterFirstThird": milestones["balancesAtSegments"]["afterFirstThird"],
            "balanceAfterSecondThird": milestones["balancesAtSegments"]["afterSecondThird"],
            "balanceAfterFinalThird": milestones["balancesAtSegments"]["afterFinalThird"],
            # Interest daily, monthly, yearly
            "interestDailyCreditCards": self.interest_payment_breakdown["creditCards"]["daily"],
            "interestMonthlyCreditCards": self.interest_payment_breakdown["creditCards"]["monthly"],
            "interestYearlyCreditCards": self.interest_payment_breakdown["creditCards"]["yearly"],
            "interestDailyCarLoan": self.interest_payment_breakdown["carLoan"]["daily"],
            "interestMonthlyCarLoan": self.interest_payment_breakdown["carLoan"]["monthly"],
            "interestYearlyCarLoan": self.interest_payment_breakdown["carLoan"]["yearly"],
            "interestDailyInstallment": self.interest_payment_breakdown["installment"]["daily"],
            "interestMonthlyInstallment": self.interest_payment_breakdown["installment"]["monthly"],
            "interestYearlyInstallment": self.interest_payment_breakdown["installment"]["yearly"],
            "interestMonthlyTotalCurrently": self.interest_monthly_total,
            # graph
            "downPayment": self.down_payment,
            "equityThroughPayments": self.equity_through_payments,
            "equityThroughOwnership": self.equity_through_ownership,
            "totalAvailableEquity": self.total_available_equity,
            "possibleDisability": self.possible_disability,
            # A prompt for the rep, not an input to the fee.
            "vaFundingFeeExemptSuggested": self.va_fee_exempt_suggested,
            # scenario 2
            "flagScenario2": self.flag_scenario2,
            "extraCashWithScenario2": self.extra_cash_scenario2,
            "termWithScenario2": self.term_with_scenario2,
            "savingsWithScenario2": self.savings_with_scenario2,
            # scenario 0
            "termWithSavingsPlus500": self.term_when_savings_applied_plus_500,
            "interestSavedWithExtraPayment": self.interest_saved_with_extra_payment,
            "termWithSavingsPlus1000": self.term_when_savings_applied_plus_1000,
            "termWithSavingsPlus1500": self.term_when_savings_applied_plus_1500,
            # number of open accounts
            "openAccountsCount": self.open_accounts_count,
            "openAccountsCounts": self.open_accounts_counts,
            "totalMonthlyPaymentsEliminated": self.total_monthly_payments_eliminated,
            "creditCardUtilization": self.credit_card_utilization,
            "debtToIncome": self.debt_to_income,
            # Public-records / collections count (HDEROG08) for audience pp_public_records.
            "publicRecordsAndCollections": self.public_records_collections,
            # Refinance count (Step-4 mortgage-history events, title data) for audience mod_refi_frequency.
            "refinanceCount": self.refinance_count,
            "goodloanDebtToIncome": self.new_dti,
            "estimatedAnnualSalary": self.annual_income,
            "isDscrClient": is_dscr_level(self.client_level),
            # Level 4: newLtv is then a combined LTV, and the first mortgage
            # below stays in place behind the new loan.
            "isHomeEquityLoan": self.is_home_equity_loan,
            "keptMortgagePayment": self.kept_mortgage_payment,
            "seniorLienBalance": self.senior_lien_balance,
        }

    def _give_back_replaced_debt(self, replacement):
        """Take a second mortgage's DebtReplacement out of the buckets that held it.

        Both installment balances move together, so
        installment_debt_excluding_student reads the same net figure in either
        data regime; both payment columns too, since the engine reads whichever
        is larger.
        """
        fd = self.financial_data
        fd["secondMortgageFromHeloc"] = round(replacement.from_heloc, 2)
        fd["secondMortgageFromInstallment"] = round(replacement.from_installment, 2)
        fd["secondMortgageFromRevolving"] = round(replacement.from_revolving, 2)
        _less(fd, "helocBalance", replacement.from_heloc)
        _less(fd, "helocMonthlyPayment", replacement.from_heloc_payment)
        for key in ("installmentDebt", "installmentDebtWoStudentDebt"):
            _less(fd, key, replacement.from_installment)
        for key in ("installmentTotalMonthlyPayment", "installmentEstimatedMonthlyPayment"):
            _less(fd, key, replacement.from_installment_payment)
        _less(fd, "revolvingDebt", replacement.from_revolving)
        _less(fd, "revolvingDebtMonthlyPayment", replacement.from_revolving_payment)

    def _absorb_stated_second(self, heloc_source, bankcard):
        """A second mortgage on file is debt the bureau already carries, not more.

        Typed on Edit Profile, it is usually a trade the credit file already
        counts: in the mortgage total when the bureau files it as a mortgage
        (stated_lien_in_mortgage_total), else as the home-equity balance the
        engine derived (all_balances, nmh). Each gives it up once, up to its
        balance, so the typed figure replaces the bureau's and never adds to it.
        Installment and revolving keep theirs: on the soft-pull backtest a typed
        second taken out of them was further from the truth 3 times in 5.

        Soft-pull second-mortgage rows are their own trades and are left
        alone; itemized mortgage rows keep the mortgage total, and any soft
        pull keeps the derived balance. Skipped for DSCR, whose mortgage total
        is a portfolio. Returns the derived HELOC it took, 0.0 when none.
        """
        fd = self.financial_data
        if is_dscr_level(fd.get("level")):
            # A DSCR mortgage total is a portfolio: its gap is the other doors,
            # and dscr_combined_* already holds the second once.
            return 0.0
        user_id = self.user_data["userId"]
        present = soft_pull_categories_present(
            user_id,
            [SoftPullEntry.Category.SECOND_MORTGAGE, SoftPullEntry.Category.MORTGAGE],
        )
        if SoftPullEntry.Category.SECOND_MORTGAGE in present:
            return 0.0
        balance = float(fd.get("secondMortgageBalance") or 0)
        payment = float(fd.get("secondMortgageMonthlyPayment") or 0)
        left = balance
        if SoftPullEntry.Category.MORTGAGE not in present:
            moved, moved_pmt = stated_lien_in_mortgage_total(
                fd.get("mortgageOverallBalance"),
                fd.get("mortgageHighestBalance"),
                fd.get("mortgageMonthlyPayment"),
                balance,
                payment,
            )
            if moved > 0:
                fd["mortgageOverallBalance"] = float(fd["mortgageOverallBalance"]) - moved
                fd["mortgageMonthlyPayment"] = (
                    float(fd.get("mortgageMonthlyPayment") or 0) - moved_pmt
                )
                fd["secondMortgageFromMortgage"] = moved
                left -= moved
        if left <= 0 or SoftPullEntry.objects.filter(user_id=user_id).exists():
            return 0.0
        derived = heloc_source in ("all_balances", "nmh")
        # Not installment or revolving: a typed second taken out of them was
        # further from the soft pull as often as closer (2 closer, 3 further).
        replacement = replace_modeled_debt(
            left,
            payment * left / balance,
            0,
            0,
            0,
            0,
            None,
            derived_heloc=derived and fd.get("helocBalance"),
            derived_heloc_payment=derived and fd.get("helocMonthlyPayment"),
        )
        self._give_back_replaced_debt(replacement)
        return replacement.from_heloc

    def _apply_title_second_mortgage(self, second, replacement):
        """Rebuild financial_data on the title's second mortgage.

        The second mortgage takes the deed's figures; installment and revolving
        give back what `replacement` says they carried of it. Both installment
        balances move together, so installment_debt_excluding_student reads
        the same net figure in either data regime; both payment columns too,
        since the engine reads whichever is larger.
        """
        fd = self.financial_data
        fd["secondMortgageBalance"] = round(second.balance, 2)
        fd["secondMortgageMonthlyPayment"] = round(second.payment, 2)
        fd["secondMortgageCurrentRate"] = round(second.rate, 3)
        # What is left to pay: the engine prices the interest still to come.
        fd["secondMortgageTermLength"] = second.remaining_months
        fd["secondMortgageSource"] = "title"
        fd["secondMortgageRateFromTitle"] = second.rate_from_title
        self._give_back_replaced_debt(replacement)
        logger.info(
            "title second mortgage for user %s: %.0f owed at %.0f/mo; replaced "
            "%.0f derived HELOC, %.0f installment, %.0f revolving",
            self.user_data["userId"], second.balance, second.payment,
            replacement.from_heloc, replacement.from_installment, replacement.from_revolving,
        )

    @staticmethod
    def _is_unavailable_sentinel(value: Any) -> bool:
        """True when a helper returned its -1 'could not compute' marker."""
        if value is None or isinstance(value, bool):
            return False
        try:
            return float(value) == -1
        except (TypeError, ValueError):
            return False

    def _blank_unavailable_values(self, calculated: Dict[str, Any]) -> Dict[str, Any]:
        """Replace -1 'could not compute' markers with None (EXSTNGIMPL-315).

        Helpers in this module signal failure by returning -1 -- 25 sites. Those
        values reach calculatedData unchanged, where -1 is indistinguishable
        from a real figure: a dollar amount, a day count, a term. Roughly 22% of
        clients carry at least one.

        Nothing renders them today. The book's scenario-2 card is wrapped in
        {% if flagScenario2 == True %}, so the markers stay hidden. This is
        hygiene: it stops the next consumer of these keys -- a template, an
        export, an API -- from publishing "-$1" as a figure.

        One of them already compounds. soOneDollarYouPutIntoLoanPayment is
        oneDollarSavesDays * eachDayReductionSavesInInterest, so two sentinels
        multiply to a perfectly plausible +1. Blank the product whenever either
        input was a marker.

        Applied at the presentation boundary only; no upstream arithmetic
        changes. flagScenario2 stays as-is -- it is the authoritative signal and
        the template depends on it.
        """
        # calculate_cash_and_term_for_specific_savings returns the flag False on
        # every failure path, so trust the flag rather than sniffing for -1.
        if calculated.get("flagScenario2") is not True:
            for key in (
                "extraCashWithScenario2",
                "termWithScenario2",
                "savingsWithScenario2",
            ):
                calculated[key] = None

        compounded = False
        for key in ("oneDollarSavesDays", "eachDayReductionSavesInInterest"):
            if self._is_unavailable_sentinel(calculated.get(key)):
                calculated[key] = None
                compounded = True
        if compounded:
            calculated["soOneDollarYouPutIntoLoanPayment"] = None

        return calculated

    def _apply_quote_availability(self, user_data, financial_data, calculated):
        """Blank what a missing input makes unknowable (CALC-09).

        Salvador, 2026-10-19: blanks render "Unavailable" and never crash. The
        arithmetic above has already run on safe stand-ins, so this only
        decides what may be SHOWN: with a quote input missing, every offer
        figure becomes None, the missing input itself becomes None (so its
        provenance dot reads "Not available" rather than "Sourced" beside a
        $0), and calculatedData says why. Current-state figures are untouched.

        Applied at the presentation boundary only, like the -1 blanking below.
        """
        missing = list(getattr(self, "quote_unavailable_inputs", None) or [])
        assumed = dict(getattr(self, "quote_assumed_inputs", None) or {})
        base_rate_reason = getattr(self, "base_rate_missing_reason", None)
        calculated["quoteAvailable"] = not missing
        calculated["quoteUnavailableInputs"] = missing
        calculated["quoteUnavailableReasons"] = [
            base_rate_reason if key == "baseRate" and base_rate_reason
            else QUOTE_INPUT_LABELS.get(key, key)
            for key in missing
        ]
        calculated["baseRateMissingReason"] = base_rate_reason
        # Inputs the quote was priced on a stand-in for: key -> the value used.
        calculated["quoteAssumedInputs"] = assumed
        if base_rate_reason:
            calculated["baseGoodloanRate"] = None
        if "fico" in assumed:
            # The skyrocket figure describes the client's own score.
            user_data["fico"] = None
            for key in FICO_KEYS:
                if key in calculated:
                    calculated[key] = None
        if not missing:
            return
        for key in QUOTE_OFFER_KEYS:
            if key in calculated:
                calculated[key] = None
        calculated["flagScenario2"] = False
        if "homeMarketValue" in missing:
            financial_data["homeMarketValue"] = None
            for key in HOME_VALUE_KEYS:
                if key in calculated:
                    calculated[key] = None
        if "fico" in missing:
            user_data["fico"] = None
            for key in FICO_KEYS:
                if key in calculated:
                    calculated[key] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert user and financial data to a dictionary.

        Returns:
            dict: User and financial data.
        """
        calculated = self._blank_unavailable_values(self.financial_calculations)
        user_data, financial_data = self.user_data, self.financial_data
        if getattr(self, "quote_unavailable_inputs", None) or getattr(
            self, "quote_assumed_inputs", None
        ):
            # Copies: the engine's own state keeps the stand-in it computed on.
            user_data, financial_data = dict(user_data), dict(financial_data)
        self._apply_quote_availability(user_data, financial_data, calculated)
        return {
            "userData": user_data,
            "financialData": financial_data,
            "calculatedData": calculated,
        }

    def calculate_rate(
        self,
        nper,
        pmt,
        pv,
        fv=0,
        type=0,
        guess=0.1,
        tolerance=1e-6,
        max_iterations=1000,
    ):
        """
        Calculate the interest rate using the bisection method. Standard function, replicated

        :param nper: Number of periods
        :param pmt: Payment made each period
        :param pv: Present value
        :param fv: Future value (default 0)
        :param type: When payments are due (0: end of period, 1: beginning of period)
        :param guess: Initial guess for the rate (default 0.1)
        :param tolerance: Tolerance for the result (default 1e-6)
        :param max_iterations: Maximum number of iterations (default 1000)
        :return: The rate per period
        """

        def npv(rate):
            if rate == -1:
                return float("inf")
            return (
                pv * (1 + rate) ** nper
                + pmt * (1 + rate * type) * ((1 + rate) ** nper - 1) / rate
                + fv
            )

        low = 0
        high = 1

        for _ in range(max_iterations):
            rate = (low + high) / 2
            res = npv(rate)

            if abs(res) < tolerance:
                return rate

            if res > 0:
                low = rate
            else:
                high = rate

        raise ValueError(
            "Failed to converge after {} iterations".format(max_iterations)
        )

    def calculate_apr(self, new_term_with_goodloan):
        """
        Calculate the Annual Percentage Rate (APR) for the loan.

        Audit D3, Salvador 2026-10-19: "The VA Funding Fee is assumed as waived
        for our APR scenario / MIP should always be counting towards APR."

        * VA funding fee: left out of the APR loan entirely, as if waived. The
          APR is figured on the loan without the fee and that loan's P&I.
        * FHA upfront MIP: financed into the loan and a prepaid finance charge,
          so it comes off the amount financed. It used to be counted as money
          the borrower received, which understated every FHA APR.
        * FHA monthly MIP: part of the payment stream for as long as HUD
          charges it -- 11 years (132 payments) or the life of the loan --
          not for the whole term regardless.
        * Closing costs: 4% of the base loan, before any financed premium.

        Returns:
        float: The calculated APR as a decimal (e.g., 0.05 for 5% APR)
        """
        nper = int(new_term_with_goodloan or DEFAULT_LOAN_TERM)
        if self.is_home_equity_loan:
            # The home-equity loan's 6%, as sized -- not the 4% assumed below.
            loan_amount = float(self.new_loan_amount or 0)
            apr = annual_percentage_rate(
                loan_amount - float(self.estimated_closing_cost or 0),
                float(self.new_payment_without_escrow or 0),
                nper,
            )
        else:
            loan_amount = float(self.new_loan_amount or 0) - float(
                self.va_funding_fee or 0
            )
            ufmip = float(self.fha_ufmip or 0)
            prepaid_finance_charges = (
                loan_amount - ufmip
            ) * APR_CLOSING_COST_RATE + ufmip
            # Only where the payment itself carries MIP (fha_new_monthly_payment).
            monthly_mip = (
                float(self.fha_monthly_mip or 0) if self.fha_details is not None else 0.0
            )
            mip_months = (
                MIP_ELEVEN_YEAR_PAYMENTS
                if self.fha_mip_duration == MIP_ELEVEN_YEARS
                else nper
            )
            try:
                principal_and_interest = calculate_payment_without_escrow(
                    annual_interest_rate=float(self.new_rate_goodloan or 0),
                    loan_amount=loan_amount,
                    total_periods=nper,
                )
            except ValueError:
                principal_and_interest = 0.0
            apr = annual_percentage_rate(
                loan_amount - prepaid_finance_charges,
                principal_and_interest,
                nper,
                monthly_mip=monthly_mip,
                mip_months=mip_months,
            )
        if apr is None:
            logging.error(
                "Error calculating APR: loan %s, term %s", self.new_loan_amount, nper
            )
        return apr

