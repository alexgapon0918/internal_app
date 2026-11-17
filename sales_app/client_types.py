"""
Client / loan type levels for the sales portal (EXSTNGIMPL-180, EXSTNGIMPL-191, EXSTNGIMPL-260).

Level is stored on FinancialStatus.level. DSCR clients (level 5) use:
  - mortgage_overall_balance / mortgage_monthly_payment → Primary Mortgage
  - mortgage_highest_balance / mortgage_highest_payment → Investment Mortgage
  - max LTV 80% (not 100%) for new-loan and cash-out sizing — see max_ltv_cap_for_level()

Purchase clients (level 7) are portal-only — no book, dashboard, or rebuttals.
"""

from __future__ import annotations

from typing import Any, Optional, Union

# FinancialStatus.level values
LEVEL_VA_CASHOUT = 1
LEVEL_IRRRL = 2
LEVEL_FHA = 3
LEVEL_HELOC = 4
LEVEL_DSCR = 5
LEVEL_CONVENTIONAL = 6
LEVEL_PURCHASE = 7
LEVEL_CASHOUT_GENERAL = 8
LEVEL_CASHOUT = LEVEL_VA_CASHOUT

# DSCR, Conventional and FHA cash-out cap at 80% LTV; VA types use 100% (1.0).
DSCR_MAX_LTV = 0.8
CONVENTIONAL_MAX_LTV = 0.8
DEFAULT_MAX_LTV = 1.0
# The home-equity loan sits behind the first mortgage, so its 80% is COMBINED:
# first mortgage plus the new loan. Salvador, 2026-10-15.
HOME_EQUITY_MAX_CLTV = 0.8
# FHA (level 3) consolidates debt, which makes it a cash-out refinance, and HUD
# 4000.1 caps an FHA cash-out at 80% LTV. It fell through to DEFAULT_MAX_LTV,
# and with the 1.75% UFMIP financed on top offers reached 100.5% (ISA-08).
# Behind settings.FHA_CASHOUT_LTV_CAP_ENABLED (default on) until ops confirm no
# FHA streamline -- which has no cash-out and no such cap -- is sold as level 3.
FHA_CASHOUT_MAX_LTV = 0.8

TYPE_FIELD_TO_LEVEL: dict[str, int] = {
    "VA-CASH-OUT": LEVEL_VA_CASHOUT,
    "CASH-OUT-GENERAL": LEVEL_CASHOUT_GENERAL,
    "IRRRLS": LEVEL_IRRRL,
    "FHA": LEVEL_FHA,
    "HELOC": LEVEL_HELOC,
    "DSCR": LEVEL_DSCR,
    "CONVENTIONAL": LEVEL_CONVENTIONAL,
    "PURCHASE": LEVEL_PURCHASE,
    "CASH-OUT": LEVEL_VA_CASHOUT,
}

LEVEL_TO_TYPE_FIELD: dict[int, str] = {
    LEVEL_VA_CASHOUT: "VA-CASH-OUT",
    LEVEL_CASHOUT_GENERAL: "CASH-OUT-GENERAL",
    LEVEL_IRRRL: "IRRRLS",
    LEVEL_FHA: "FHA",
    LEVEL_HELOC: "HELOC",
    LEVEL_DSCR: "DSCR",
    LEVEL_CONVENTIONAL: "CONVENTIONAL",
    LEVEL_PURCHASE: "PURCHASE",
}

LEVEL_TO_DISPLAY: dict[int, str] = {
    LEVEL_VA_CASHOUT: "VA Cash-Out",
    LEVEL_IRRRL: "IRRRL",
    LEVEL_FHA: "FHA",
    LEVEL_HELOC: "HELOC",
    LEVEL_DSCR: "DSCR",
    LEVEL_CONVENTIONAL: "Conventional",
    LEVEL_PURCHASE: "Purchase",
    LEVEL_CASHOUT_GENERAL: "Cash-Out",
}

# Loan type of the mortgage the client ALREADY HOLDS, for the Mortgage History
# card (EXSTNGIMPL-315). Distinct from LEVEL_TO_DISPLAY, which names the GoodLoan
# product we are selling them.
#
# financial_status.loan_type exists but is NULL in all 229,065 rows, so the level
# is the only signal available. It implies the existing loan only where the
# product requires one: an IRRRL refinances a VA loan, FHA streamline an FHA
# loan. Levels that imply nothing are deliberately absent so they render blank —
# a guess is what put the literal "VA Loan" on 23,721 non-VA clients.
# LEVEL_CASHOUT_GENERAL is deliberately absent: a general cash-out says nothing
# about the loan being refinanced, and guessing is what put the literal "VA Loan"
# on 23,721 non-VA clients in the first place (EXSTNGIMPL-337).
LEVEL_TO_CURRENT_LOAN_TYPE: dict[int, str] = {
    LEVEL_VA_CASHOUT: "VA Loan",
    LEVEL_IRRRL: "VA Loan",
    LEVEL_FHA: "FHA Loan",
    LEVEL_DSCR: "DSCR",
    LEVEL_CONVENTIONAL: "Conventional",
}

PORTAL_TYPE_CHOICES: tuple[tuple[str, str], ...] = (
    ("VA-CASH-OUT", "VA CASH-OUT"),
    ("CASH-OUT-GENERAL", "CASH-OUT"),
    ("IRRRLS", "IRRRLS"),
    ("FHA", "FHA"),
    ("HELOC", "HELOC"),
    ("CONVENTIONAL", "CONVENTIONAL"),
    ("DSCR", "DSCR"),
    ("PURCHASE", "PURCHASE"),
)


def posted_type_to_level(type_field: Optional[str]) -> Optional[int]:
    """The level a picker value names, or None when it names nothing.

    EXSTNGIMPL-325 item 6. type_field_to_level() answers "what level should
    this be", substituting a default for anything it cannot read -- right when
    a client is being CREATED and there is no level yet, wrong when one is
    being EDITED and there already is.

    The edit form's Type selector opens with <option value="">Select Type</option>
    and marks nothing selected when the client's stored level has no portal
    type. The form then posts an empty string, and a save that ran it through
    type_field_to_level rewrote the client's level to the default -- on every
    save, whether or not the rep touched the dropdown.

    So this one reports absence instead of filling it, and the caller decides.
    None means "the rep did not choose", which on an edit must leave the stored
    level alone. An unrecognised non-empty value is also None: garbage is not a
    choice either, and treating it as one is the same silent rewrite wearing a
    different value.

    Zaur, 2026-09-14, on which value that rewrite writes today: "it is
    conventional now, not cash out" -- EXSTNGIMPL-337 moved the default. The
    bug is the rewrite, not the value it lands on.
    """
    if not type_field:
        return None
    return TYPE_FIELD_TO_LEVEL.get(type_field.strip().upper())


def type_field_to_level(type_field: Optional[str], default: int = LEVEL_FHA) -> int:
    """Map portal type selector value to FinancialStatus.level.

    ISA-19 (Salvador, 2026-10-20): the default program is VA cash-out or FHA
    cash-out, never Conventional. The views no longer call this for a blank
    picker: they use posted_type_to_level() and, when nobody chose,
    default_level.default_level(), which reads the client's VA evidence. This
    function cannot see evidence, so its own fallback is the no-evidence
    answer, FHA cash-out -- still not a VA product, which is what
    EXSTNGIMPL-337 below set out to stop.

    EXSTNGIMPL-337: the default was LEVEL_CASHOUT, so a blank or unrecognised
    type selector silently filed the client as cash-out -- a VA product. That
    labelled them a veteran in every printed document AND priced them at the
    cash-out rate, and it is one of the two places the NULL-level cohort kept
    refilling from.

    Conventional per jane (2026-09-09), who chose it knowing it changes the rate
    quoted from 6.75% to 7.375%: it is the base category, and the only pack that
    asserts no program. Superseded by ISA-19 above (product owner sign-off).

    Callers may still pass `default` explicitly when they have better
    information than "nobody chose".
    """
    if not type_field:
        return default
    return TYPE_FIELD_TO_LEVEL.get(type_field.strip().upper(), default)


def current_loan_type_display(level: Optional[Union[int, str]]) -> str:
    """Loan type the client currently holds, or "" when the level does not imply one."""
    try:
        return LEVEL_TO_CURRENT_LOAN_TYPE.get(int(level), "")
    except (TypeError, ValueError):
        return ""


def is_dscr_level(level: Optional[Union[int, str]]) -> bool:
    try:
        return int(level) == LEVEL_DSCR
    except (TypeError, ValueError):
        return False


def is_irrrl_level(level: Optional[Union[int, str]]) -> bool:
    """Level 2 alone, not VA generally.

    LEVEL_CASHOUT and LEVEL_IRRRL share the "va" copy pack (see
    print_copy._LEVEL_TO_VARIANT), so anything that must distinguish an IRRRL
    from a VA cash-out has to ask the level rather than the variant.
    """
    try:
        return int(level) == LEVEL_IRRRL
    except (TypeError, ValueError):
        return False


def is_purchase_level(level: Optional[Union[int, str]]) -> bool:
    try:
        return int(level) == LEVEL_PURCHASE
    except (TypeError, ValueError):
        return False


def supports_book_materials(level: Optional[Union[int, str]]) -> bool:
    """Book, rebuttals, and debt-restructure marketing artifacts."""
    return not is_purchase_level(level)


def supports_customer_dashboard(level: Optional[Union[int, str]]) -> bool:
    """Customer-facing dashboard / registration PDF surfaces."""
    return not is_purchase_level(level)


VA_LEVELS = (LEVEL_CASHOUT, LEVEL_IRRRL)


def holds_va_loan(level: Optional[Union[int, str]]) -> bool:
    """True when the client actually holds a VA loan (cash-out or IRRRL).

    ~90% of the book. This is the test that decides whether VA wording is the
    TRUE thing to say to a client, which is the rule EXSTNGIMPL-337 exists to
    establish: jane, 2026-09-10, "VA should see VA version, non-VA should see
    non-VA version."
    """
    try:
        return int(level) in VA_LEVELS
    except (TypeError, ValueError):
        return False


def offers_va_only_materials(level: Optional[Union[int, str]]) -> bool:
    """Whether to offer a rep the five envelopes and the one-pagers.

    VA borrowers only. jane decided the restriction on 2026-09-10 ("hide for
    non-VA... yes"); the set is all five envelopes -- Book, PullOut,
    Postcard #1, Legal Page, Postcard #2 -- plus the one-pagers.

    The LETTERS are not in here. Book, Short Book, PullOut, both postcards and
    the legal page "go according to levels", so a non-VA client keeps every
    letter and loses only the envelopes that would carry them.

    This is NOT a statement about the content. The letters and one-pagers
    became program-aware in 1af42b0 -- a HELOC client's one-pager reads "home
    loan", not "VA Loan" -- and the envelopes never carried program wording at
    all; they are addressing and branding. The restriction is a product choice
    pending per-program versions, so this predicate is the single thing to
    delete when those land: nothing else encodes it.

    Menu-only, also her call: the pages themselves stay reachable by URL, the
    same way Spread Small and Spread Image are hidden today.
    """
    return holds_va_loan(level)


def is_conventional_level(level: Optional[Union[int, str]]) -> bool:
    try:
        return int(level) == LEVEL_CONVENTIONAL
    except (TypeError, ValueError):
        return False


def is_general_cashout_level(level: Optional[Union[int, str]]) -> bool:
    """The non-VA cash-out added by EXSTNGIMPL-339."""
    try:
        return int(level) == LEVEL_CASHOUT_GENERAL
    except (TypeError, ValueError):
        return False


def is_fha_level(level: Optional[Union[int, str]]) -> bool:
    try:
        return int(level) == LEVEL_FHA
    except (TypeError, ValueError):
        return False


def fha_cashout_ltv_cap_enabled() -> bool:
    """Whether FHA is sized against FHA_CASHOUT_MAX_LTV (ISA-08). Default on."""
    from django.conf import settings

    return bool(getattr(settings, "FHA_CASHOUT_LTV_CAP_ENABLED", True))


def is_home_equity_level(level: Optional[Union[int, str]]) -> bool:
    """Level 4: a fixed home-equity loan BEHIND the first mortgage.

    Every other level refinances the first mortgage into the new loan. This
    one leaves it in place and pays off the debt around it -- an existing HELOC
    or second mortgage, cards, installment -- so a client who locked a low
    first-mortgage rate keeps it. The level is still named HELOC because that
    is what reps and the type picker call it.
    """
    try:
        return int(level) == LEVEL_HELOC
    except (TypeError, ValueError):
        return False


def max_ltv_cap_for_level(level: Optional[Union[int, str]]) -> float:
    """Maximum LTV ratio used for cash-out / new-loan sizing (1.0 = 100%, DSCR/Conventional = 0.8).

    The general cash-out caps at 80% with Conventional, NOT at the 100% level 1
    uses. Up-to-100% financing is the VA entitlement -- see the VA Cash-Out
    Limits disclosure in print_legal_eligibility_assumptions -- and handing it
    to a borrower who has no entitlement is exactly the inheritance
    EXSTNGIMPL-339 exists to stop, in the arithmetic rather than the wording.

    For the home-equity loan the cap is a COMBINED LTV: callers subtract the
    first mortgage from cap x home value before sizing against it.

    FHA is a debt-consolidation cash-out, capped at 80% by HUD 4000.1 (ISA-08)
    while FHA_CASHOUT_LTV_CAP_ENABLED is on.
    """
    if is_dscr_level(level):
        return DSCR_MAX_LTV
    if is_fha_level(level) and fha_cashout_ltv_cap_enabled():
        return FHA_CASHOUT_MAX_LTV
    if is_conventional_level(level) or is_general_cashout_level(level):
        return CONVENTIONAL_MAX_LTV
    if is_home_equity_level(level):
        return HOME_EQUITY_MAX_CLTV
    return DEFAULT_MAX_LTV


def _to_float(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def dscr_primary_mortgage_balance(financial_data: dict) -> float:
    return _to_float(financial_data.get("mortgageOverallBalance"))


def dscr_primary_mortgage_payment(financial_data: dict) -> float:
    return _to_float(financial_data.get("mortgageMonthlyPayment"))


# EXSTNGIMPL-313: there is deliberately no dscr_investment_mortgage_* here.
#
# The pair that used to fill that role -- mortgageHighestBalance and
# mortgageHighestPayment -- are not a second loan. calculate_soft_pull_totals
# writes mortgageOverallBalance as the SUM over the client's mortgage
# tradelines and mortgageHighestBalance as the MAX over that same set
# (views.py:7043-7048), so adding them counted the largest mortgage twice and
# rendered it a second time as a phantom "Investment Mortgage" row.
#
# A real primary/investment split is not derivable from the credit report at
# all: it lists real-estate accounts flat, ungrouped (prefi/mapping.py:204).
# The only source that groups loans by property is Pre-Fi Properties[]. That
# grouping is now preserved in PropertyEntry (EXSTNGIMPL-313), and
# EXSTNGIMPL-299 reads it: sales_app/dscr.py splits the portfolio into the
# primary residence and the doors, and computes per-property figures there.
#
# It is still not done HERE, and should not be. These functions read the flat
# financial_status aggregates, which cannot express the split no matter what
# PropertyEntry holds. A caller that wants the portfolio view calls dscr.py.


def dscr_combined_mortgage_balance(financial_data: dict) -> float:
    return dscr_primary_mortgage_balance(financial_data) + _to_float(
        financial_data.get("secondMortgageBalance")
    )


def dscr_combined_mortgage_payment(financial_data: dict) -> float:
    return dscr_primary_mortgage_payment(financial_data) + _to_float(
        financial_data.get("secondMortgageMonthlyPayment")
    )


def enrich_financial_data_for_dscr(financial_data: dict) -> dict:
    """Add split mortgage fields and isDscrClient for templates / API consumers."""
    financial_data = dict(financial_data)
    financial_data["isDscrClient"] = is_dscr_level(financial_data.get("level"))
    if financial_data["isDscrClient"]:
        financial_data["primaryMortgageBalance"] = dscr_primary_mortgage_balance(
            financial_data
        )
        financial_data["primaryMortgagePayment"] = dscr_primary_mortgage_payment(
            financial_data
        )
        financial_data["combinedMortgageBalance"] = dscr_combined_mortgage_balance(
            financial_data
        )
        financial_data["combinedMortgagePayment"] = dscr_combined_mortgage_payment(
            financial_data
        )
    return financial_data
