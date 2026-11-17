"""Portfolio figures for the DSCR book (EXSTNGIMPL-288).

The DSCR book is a PORTFOLIO product. Its opening spread quotes one set of
numbers about everything the client owns -- total value, how many doors, how
much equity is reachable -- where the rest of this codebase describes a single
home. `PropertyEntry` is the only table that holds a portfolio, so every figure
here is an aggregate over it.

Pure functions over plain dicts, no ORM: `portfolio_rows()` does the one query
and hands rows to `aggregate()`, which is what the tests exercise. Same split
as utils/household.py, and for the same reason.

WHAT IS DELIBERATELY ABSENT: the debt-service-coverage ratio itself. It divides
rent by financing, `PropertyEntry.monthly_rent` is NULL until a rep captures it
from a lease or a Form 1007 (see the model docstring), and no vendor supplies
it. A DSCR computed from a listing estimate would be wrong in the borrower's
favour on the single number the approval turns on. So this module reports value,
equity and count -- never a ratio, never a qualification.

docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
"""

import math
from decimal import Decimal

# EXSTNGIMPL-288 review: the mortgage split moved to dscr.py so that the
# DSCR projection rules (EXSTNGIMPL-299, #482) can use it rather than
# carrying a second copy. Re-exported here because the book's own debt
# table calls it and its tests import it from this module.
from sales_app.dscr import (
    PURCHASE_DOWN_PAYMENT,
    financing_capacity as shared_financing_capacity,
    split_mortgage_by_use,
)
from sales_app import dscr_pricing

# Share of INVESTMENT-property value a DSCR cash-out can reach.
#
# 0.80, stated outright on the book's cash-available page ("MAX DSCR
# LOAN-TO-VALUE 80%"), which also settles the older 75/80 disagreement: it
# matches client_types.DSCR_MAX_LTV, and the "up to 75% of equity" caption on
# the portfolio page was the odd one out. print_copy's _dscr_copy still says
# "up to 100%" on its cash-available line -- that one is still wrong.
#
# Applied to the investment portfolio ONLY. The design is explicit ("your four
# rentals are worth $1,400,000 and carry $520,000 of debt"); the primary
# residence is not collateral for a DSCR portfolio loan, and including it
# overstated the cash by a quarter of a million dollars.
DSCR_CASH_OUT_LTV = Decimal("0.80")

# Closing costs as a share of the new loan: dscr_pricing's, the one constant the
# book, the dashboard and the portal subtract -- 4% (product owner,
# 2026-10-21). The design's $436,000 reconciled to 2%; at 4% it is $413,200.
DSCR_CLOSING_COST_SHARE = dscr_pricing.DSCR_CLOSING_COST_SHARE

# Debt-service coverage the portfolio must still clear at that LTV. Quoted in
# the cash-available page's pro tip ("still covers its own financing at 1.15x"),
# which settles the other open question on the DSCR spec. Nothing computes a
# ratio yet -- rent is absent -- so this is here to be quoted, not divided by.
DSCR_TARGET_COVERAGE = Decimal("1.15")

# The new portfolio loan's own term. EXSTNGIMPL-288 review: pitia_new used to
# amortise it over calculatedData.termGoodLoanSavingsApplied, the engine's
# accelerated payoff term for the client's PRIMARY mortgage. For 283262 that
# field happens to be 360 and the figure looked right; a client whose engine
# term is 132 would have had $1.04M amortised over eleven years and read a
# PITIA of about $11.2K a month.
DSCR_LOAN_TERM_MONTHS = Decimal(dscr_pricing.DSCR_TERM_MONTHS)

# Equity a modelled additional door consumes: 25% down plus ~5% costs.
# An ASSUMPTION, not sourced from the design or from any vendor field. It seeds
# the "modelled portfolio" cards, which the rep can edit in place like every
# other figure in the book. Nothing downstream reads it.
MODELLED_EQUITY_PER_DOOR = Decimal("0.30")


# The down payment a DSCR lender wants on a purchase. Used twice: to size the
# financing the client's equity supports (page 3) and the doors the cash at
# closing can buy (page 7). One constant so the two pages cannot drift apart.
DSCR_DOWN_PAYMENT_SHARE = PURCHASE_DOWN_PAYMENT


# Equity a modelled purchase must cover. It was the complement of the cash-out
# LTV (20% at 80%), which made capacity a PURCHASE PRICE at 20% down -- while
# the More Doors page sized its own purchases at 15%, so the two pages assumed
# different down payments for the same client. EXSTNGIMPL-288 review settles it
# on the page that states its assumption: DSCR_DOWN_PAYMENT_SHARE, 15%.
#
# The equity behind it is deliberately ALL real estate, the primary home
# included: the book goes to the client, and a client's own equity is
# reachable -- just not through a DSCR loan, which is why the page does not
# call the result DSCR financing. The figure itself is
# dscr.financing_capacity, shared with the dashboard (EXSTNGIMPL-299).
MODELLED_DOWN_PAYMENT_FRACTION = DSCR_DOWN_PAYMENT_SHARE


def _dec(value):
    """Decimal, or None. Never raises, never invents a zero."""
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return None


def _total(rows, key):
    """Sum a column, skipping missing values. None when nothing was present.

    None and 0 mean different things on a printed page: 0 is a fact about the
    portfolio, None is our own ignorance. The template shows an em-dash for the
    second, so the two must not collapse here.
    """
    present = [_dec(row.get(key)) for row in rows]
    present = [value for value in present if value is not None]
    if not present:
        return None
    return sum(present, Decimal("0"))


def _total_strict(rows, key):
    """Sum a column, or None if ANY row is missing it. The _escrow rule.

    EXSTNGIMPL-288 review, Salvador: _total skips a row that has no figure and
    sums the rest, which is right for a column where the reader can see what
    is listed -- and wrong for a LIEN. A rental whose balance was never
    captured counts as $0 against the portfolio, so the liens come out low,
    the cash-out comes out high, and pages 2, 7 and 9 print more cash in hand
    than exists. It errs in the borrower's favour, which is the direction that
    matters here.

    Deliberately not a change to _total itself: value and equity are figures
    the snapshot page lists per property, where a short total is visible on
    the page beside the rows that make it. A lien total is not listed that
    way; it is consumed.
    """
    present = [_dec(row.get(key)) for row in rows]
    if not present or any(value is None for value in present):
        return None
    return sum(present, Decimal("0"))


def _escrow(rows):
    """Taxes + insurance + HOA across `rows`, or None if any of it is unknown.

    Deliberately all-or-nothing, unlike _total. _total skips a missing column
    and sums the rest, which is right for a balance -- but an escrow total that
    silently omits one property's insurance UNDERSTATES PITIA, and every
    cash-flow figure below it is rent minus PITIA, so the understatement comes
    back as money the client does not have. That is the direction of error
    EXSTNGIMPL-313 was raised for, so one gap makes the whole thing unknown.

    has_hoa is the discriminator for dues: False means a real zero, True with
    no monthly_hoa means the amount was never captured.
    """
    total = Decimal("0")
    for row in rows:
        taxes = _dec(row.get("monthly_taxes"))
        insurance = _dec(row.get("monthly_insurance"))
        if taxes is None or insurance is None:
            return None
        hoa = _dec(row.get("monthly_hoa"))
        if hoa is None:
            if row.get("has_hoa"):
                return None
            hoa = Decimal("0")
        total += taxes + insurance + hoa
    return total


def aggregate(rows, *, cash_out_ltv=DSCR_CASH_OUT_LTV):
    """Portfolio-level figures for the book's opening spread.

    `rows` are plain dicts -- one per property, keys matching PropertyEntry
    fields. Every value may be missing; an empty portfolio yields a dict of
    Nones and a door_count of 0, which is what a client whose soft pull returned
    no Properties[] should print.
    """
    rows = list(rows or [])

    investments_rows = [row for row in rows if not row.get("is_primary")]

    total_value = _total(rows, "estimated_value")
    total_equity = _total(rows, "estimated_equity")
    # Liens are all-or-nothing; see _total_strict. Payments follow them: a
    # rental whose payment is unknown understates the monthly obligation the
    # same way, and the two are read side by side on the debt table.
    loan_balance = _total_strict(rows, "open_loan_balance")
    loan_payment = _total_strict(rows, "open_loan_payment")

    investment_value = _total(investments_rows, "estimated_value")
    investment_liens = _total_strict(investments_rows, "open_loan_balance")

    # What a DSCR loan against the RENTALS can reach, before anything is paid
    # off with it. Investment-only: see DSCR_CASH_OUT_LTV.
    new_loan = None
    cash_out = None
    if investment_value is not None:
        new_loan = investment_value * Decimal(str(cash_out_ltv))
        # `or Decimal("0")` here turned an unknown lien total back into a zero
        # and reinstated the overstatement the strict total exists to stop.
        cash_out = _sub(new_loan, investment_liens)
        # A portfolio already levered past the cap reaches nothing, and a
        # negative "cash available" is not a number to print at a client.
        # Guarded for None: the floor applies to a figure we have, and an
        # unknown lien total must stay unknown rather than floor to zero --
        # which would be the overstatement again, wearing a different hat.
        if cash_out is not None and cash_out < 0:
            cash_out = Decimal("0")

    modelled_doors = None
    if cash_out is not None and total_value is not None and rows:
        # Average value per door, so the projection scales with THIS portfolio
        # rather than a national figure.
        per_door = total_value / Decimal(len(rows))
        cost_per_door = per_door * MODELLED_EQUITY_PER_DOOR
        if cost_per_door > 0:
            modelled_doors = int(cash_out / cost_per_door)

    # Debt behind the printed equity figure. Deliberately value-minus-equity
    # rather than the recorded-lien sum: the snapshot page prints value, equity
    # and debt on one line, and the vendor's equity estimate does not always
    # reconcile with its own lien estimates. Deriving it keeps the three
    # numbers on that line adding up, which is what a reader checks.
    implied_debt = None
    if total_value is not None and total_equity is not None:
        implied_debt = total_value - total_equity

    # The financing the equity supports: dscr.financing_capacity, the same
    # function the dashboard calls, so the book and the dashboard print one
    # number. It was full vendor equity / 0.15 - equity here, while the
    # dashboard used available equity at 80% LTV / 0.15 -- two figures for
    # one client. EXSTNGIMPL-299 settled it on the dashboard's maths
    # (Salvador, 2026-10-20). None when any property has no value.
    capacity = shared_financing_capacity(rows)
    financing_capacity = capacity["financing"] if capacity else None

    primary = next((row for row in rows if row.get("is_primary")), None)
    investments = investments_rows

    return {
        "door_count": len(rows),
        "total_value": total_value,
        "implied_debt": implied_debt,
        "financing_capacity": financing_capacity,
        "total_rent": _total(rows, "monthly_rent"),
        "primary": primary,
        "investments": investments,
        "investment_totals": {
            "door_count": len(investments),
            "value": _total(investments, "estimated_value"),
            "equity": _total(investments, "estimated_equity"),
            "rent": _total(investments, "monthly_rent"),
            # Strict, like the outer pair: this balance is the rental row on
            # the debt table and this payment is pitia_current's P&I, so a
            # gap in either understates what the client owes.
            "loan_balance": _total_strict(investments, "open_loan_balance"),
            "loan_payment": _total_strict(investments, "open_loan_payment"),
            "escrow": _escrow(investments),
        },
        "total_equity": total_equity,
        "loan_balance": loan_balance,
        "loan_payment": loan_payment,
        # Equity a DSCR loan reaches against the rentals, BEFORE payoffs and
        # costs. cash_available_summary() nets those to the figure the book
        # prints; do not show this one at a client.
        "cash_out_gross": cash_out,
        "new_loan": new_loan,
        "investment_value": investment_value,
        "investment_liens": investment_liens,
        "cash_out_ltv_percent": int(Decimal(str(cash_out_ltv)) * 100),
        "target_coverage": DSCR_TARGET_COVERAGE,
        "modelled_additional_doors": modelled_doors,
        # True only when the vendor actually returned a portfolio. The book's
        # portfolio header is suppressed otherwise rather than printing $0.
        "has_portfolio": bool(rows),
        # Rent drives the ratio and is never present yet -- see the module
        # docstring. Kept as an explicit flag so a template can never imply a
        # DSCR was calculated.
        "has_rent": any(_dec(row.get("monthly_rent")) is not None for row in rows),
        "holding_entities": holding_entities(rows),
    }


def holding_entities(rows):
    """Distinct county vesting names, in first-seen order.

    The cover prints one as the holding entity. `owner_names` is UNCONFIRMED as
    an LLC carrier (PropertyEntry docstring) -- an investor's sample showed
    individuals -- so this returns what county records say and nothing is
    inferred about entity type.
    """
    seen = []
    for row in rows or []:
        # EXSTNGIMPL-288 review: skip the primary residence. portfolio_rows
        # orders "-is_primary" first, so its vesting name used to win the
        # cover -- and a home held in the client's own name printed that
        # person as the "holding entity". The cover is about the rentals.
        if row.get("is_primary"):
            continue
        name = (row.get("owner_names") or "").strip()
        if name and name not in seen:
            seen.append(name)
    return seen


# ---------------------------------------------------------------------------
# No sample portfolio. Removed EXSTNGIMPL-288.
#
# There used to be one: five invented properties that stood in whenever a
# client had no property_entries rows, so pages 4 and 5 would render for
# review instead of collapsing. It was marked by a SAMPLE DATA badge and had a
# setting to switch it off, and both were removed on request -- after which a
# real client's book printed five addresses they did not own, with nothing
# anywhere on the page to say so. Client 283262, the only level-5 client in
# production, was rendering exactly that.
#
# The pages already handle an absent portfolio: aggregate() returns Nones with
# has_portfolio=False, and each page suppresses its own figures rather than
# printing $0. An empty page is a visible gap a rep can act on; an invented
# one is not.
#
# If the design needs review rows again, they belong in a fixture or a
# preview-only view, not behind a fallback that a client-facing PDF can reach.
# ---------------------------------------------------------------------------



def portfolio_rows(user_id):
    """The one query. Kept apart from aggregate() so the rules stay testable."""
    from sales_app.models import PropertyEntry

    return list(
        PropertyEntry.objects.filter(user_id=user_id)
        .order_by("-is_primary", "-estimated_value", "id")
        .values(
            "address",
            "estimated_value",
            "estimated_equity",
            "open_loan_balance",
            "open_loan_payment",
            "monthly_rent",
            "owner_names",
            "property_type",
            "is_primary",
            # The TIA of PITIA. Added to PropertyEntry after EXSTNGIMPL-313
            # asked for them; nothing read them until now.
            "monthly_taxes",
            "monthly_insurance",
            "monthly_hoa",
            "has_hoa",
        )
    )


def plan_context(user_id, calculated_data=None):
    """Every DSCR figure a book prints, from the DSCR dashboard's own plan.

    The DSCR book, and the regular and short books' cash page for a DSCR
    client, call this so they print the dashboard's figures and nothing
    derived another way (parity check, 2026-10-22).
    """
    from sales_app import dscr, dscr_projection

    calculated_data = calculated_data or {}
    calc = calculated_data.get("calculatedData") or {}
    context = portfolio_context(
        user_id, financial_data=calculated_data.get("financialData")
    )
    dashboard = dscr.dashboard_context(
        user_id, total_non_mortgage_payment=calc.get("totalNonMortgagePayment")
    )
    terms = dscr_projection.book_terms(dashboard.get("projection"))
    context["dscr_terms"] = terms
    context["dscr_cashflow"] = cashflow_summary(
        context["dscr_portfolio"], calc, terms=terms
    )
    context["dscr_cash"] = cash_available_summary(
        context["dscr_portfolio"], calc, terms=terms
    )
    return context


def portfolio_context(user_id, financial_data=None):
    """Book context for one client: the portfolio rollup and the debt table.

    The client's own property_entries rows, or nothing. There is no fallback:
    a book that substitutes invented properties for a real client states five
    addresses they do not own, and nothing on the page marks it. A client with
    no rows gets a portfolio of Nones and has_portfolio=False, which every
    page already handles by suppressing its figures.
    """
    rows = portfolio_rows(user_id)
    summary = aggregate(rows)
    summary["properties"] = rows
    return {
        "dscr_portfolio": summary,
        "dscr_debts": monthly_debt_table(financial_data, summary),
    }


# ---------------------------------------------------------------------------
# Page 5 -- "What's Costing You Every Month"
#
# The design splits every debt into PERSONAL and BUSINESS & INVESTMENT. Nothing
# in this schema records that split: SoftPullEntry.Category has seven values and
# none of them is a business marker, and the credit report lists accounts flat
# and ungrouped (prefi/mapping.py). So the two sides are built from the only two
# sources that CAN speak to it:
#
#   personal  -- the FinancialStatus category totals the other books already
#                print. Real figures, unchanged.
#   business  -- "Rental Mortgages (N)" is the liens recorded against the
#                client's non-primary properties, which PropertyEntry.is_primary
#                does distinguish. Real.
#
# Business Revolving and Business Installment have NO source and resolve to
# None, which prints an em dash for a rep to fill. They are not folded into the
# totals, so a business total is a floor, not a claim -- see `complete` on the
# returned section. Do not "fix" that by defaulting them to 0: that would assert
# the client has no business revolving debt, which we do not know.
# ---------------------------------------------------------------------------

# (label, balance key, payment key, icon) against calculated_data["financialData"].
#
# `icon` is a filename stem under static/images/dscr/. Those icons carry their
# own coloured circle and come in two shades -- #FF4343 for the personal rows,
# #E12929 for the business ones -- so the slug names the ROLE, not the glyph:
# personal-mortgage and business-mortgage are the same house in two colours and
# a name like "home" could not tell them apart.
_PERSONAL_ROWS = (
    (
        "Primary Mortgage",
        "mortgageOverallBalance",
        "mortgageMonthlyPayment",
        "personal-mortgage",
    ),
    (
        "HELOC / Second Mortgage",
        "helocSecondMortgageBalance",
        "helocSecondMortgageMonthlyPayment",
        "personal-second-mortgage",
    ),
    ("Revolving", "revolvingDebt", "revolvingDebtMonthlyPayment", "personal-revolving"),
    (
        "Installment",
        "installmentDebt",
        "installmentTotalMonthlyPayment",
        "personal-installment",
    ),
    ("Car", "autoLoanTotalBalance", "autoLoanMaxPayment", "personal-car"),
)


def _row(label, balance, payment, icon):
    return {"label": label, "balance": balance, "payment": payment, "icon": icon}


def _section(title, rows):
    """Totals over the rows that actually carried a figure.

    `complete` is False when any row is unsourced, so the template can mark the
    total as a floor instead of presenting a short number as the whole picture.
    """
    balance = _total(rows, "balance")
    payment = _total(rows, "payment")
    return {
        "title": title,
        "rows": rows,
        "balance": balance,
        "payment": payment,
        "complete": all(row["payment"] is not None for row in rows),
    }


def monthly_debt_table(financial_data, portfolio=None):
    """Personal and business debt sections, with each row's share of payments.

    `financial_data` is calculated_data["financialData"]; `portfolio` is an
    aggregate() result. Both may be empty. Shares are computed against the sum
    of the payments present, so they total 100% of what is shown rather than of
    an unknown true figure.
    """
    financial_data = financial_data or {}
    portfolio = portfolio or {}

    # EXSTNGIMPL-313: the mortgage total covers the rentals too, so it is split
    # before either section prints it. See split_mortgage_by_use.
    primary_mortgage, rental_mortgage = split_mortgage_by_use(
        financial_data, portfolio
    )

    personal = [
        _row(label, _dec(financial_data.get(bal)), _dec(financial_data.get(pay)), icon)
        for label, bal, pay, icon in _PERSONAL_ROWS
        if bal != "mortgageOverallBalance"
    ]
    personal.insert(
        0,
        _row(
            "Primary Mortgage",
            primary_mortgage["balance"],
            primary_mortgage["payment"],
            "personal-mortgage",
        ),
    )

    investments = portfolio.get("investment_totals") or {}
    door_count = investments.get("door_count") or 0
    business = [
        _row(
            f"Rental Mortgages ({door_count})" if door_count else "Rental Mortgages",
            # The property vendor's own lien sum, via split_mortgage_by_use.
            # This used to be the rental share of the CREDIT REPORT's total;
            # the split replaced that, and both rows now come from the same
            # source, so they reconcile with each other whatever the bureau
            # says. EXSTNGIMPL-288 review: the old wording described the
            # arrangement this one replaced.
            rental_mortgage["balance"],
            rental_mortgage["payment"],
            "business-mortgage",
        ),
        # No marker distinguishes these from their personal counterparts. None,
        # not 0 -- see the section comment above.
        _row("Business Revolving", None, None, "business-revolving"),
        _row("Business Installment", None, None, "business-installment"),
    ]

    personal_section = _section("Your Personal Debts", personal)
    business_section = _section("Your Business & Investment Debts", business)

    total_payment = _total(
        [
            {"payment": personal_section["payment"]},
            {"payment": business_section["payment"]},
        ],
        "payment",
    )
    total_balance = _total(
        [
            {"balance": personal_section["balance"]},
            {"balance": business_section["balance"]},
        ],
        "balance",
    )

    def _share(payment):
        """A FRACTION, not a percentage.

        The template renders these through the as_percent filter, whose
        documented contract is a fraction -- multiplying here as well printed
        shares like "2448.8%".
        """
        if payment is None or not total_payment:
            return None
        return payment / total_payment

    for section in (personal_section, business_section):
        for row in section["rows"]:
            row["share"] = _share(row["payment"])
        section["share"] = _share(section["payment"])

    return {
        "personal": personal_section,
        "business": business_section,
        # Ordered for the template's single loop -- the page draws the two
        # sections identically, so iterating beats duplicating the markup.
        "sections": [personal_section, business_section],
        "total_balance": total_balance,
        "total_payment": total_payment,
        # A fraction, like the row shares. Always 1 -- i.e. 100% of what is
        # SHOWN, not of the client's true obligations, which is why the
        # sections carry a "known accounts only" note when a row is unsourced.
        "total_share": Decimal("1") if total_payment else None,
        "complete": personal_section["complete"] and business_section["complete"],
    }


# ---------------------------------------------------------------------------
# Pages 6 and 7 -- "Your Monthly Cash Flow" and "Years Off Your Payoff"
#
# Both pages are one argument in two rows: rent, less what financing and debt
# cost, equals what the client keeps -- today, and after a recapitalisation.
#
# WHAT IS REAL: the rent total, consumer debt payments
# (totalNonMortgagePayment), both payoff terms (remainingTermCurrentMortgage
# and termGoodLoanSavingsApplied) and the interest never paid, which is the
# difference of two figures the engine already produces.
#
# PORTFOLIO PITIA is computed here now. It was not when this note was first
# written: PropertyEntry carried a P&I estimate and an HOA *boolean* and
# nothing else, so the escrow half was absent and both equations rendered as
# em dashes. EXSTNGIMPL-299 added monthly_taxes, monthly_insurance and
# monthly_hoa, and _escrow reads them all-or-nothing -- a portfolio missing
# any one of them still gets the em dash, which is now a statement about that
# client's captured data rather than about the schema.
# ---------------------------------------------------------------------------

# DSCR buying power each $1,000 of monthly cash flow supports, quoted in the
# page 6 pro tip. A rule of thumb from the approved copy, not a derivation.
DSCR_BUYING_POWER_PER_1000 = Decimal("136000")


def _sub(*values):
    """Subtract the tail from the head. None anywhere makes the whole None.

    An equation printed with one term missing is worse than one printed as an
    em dash: the reader has no way to see that a number is absent rather than
    zero, and every figure downstream of it inherits the error.
    """
    values = [_dec(value) for value in values]
    if any(value is None for value in values):
        return None
    head, *tail = values
    for value in tail:
        head = head - value
    return head


def _add(*values):
    """Sum the terms. None anywhere makes the whole None -- see _sub."""
    values = [_dec(value) for value in values]
    if any(value is None for value in values):
        return None
    return sum(values, Decimal("0"))


def _annuity_payment(principal, annual_rate, term_months):
    """Level monthly payment amortising `principal`, or None if any term is
    missing or non-positive.

    The engine's own PMT through dscr_pricing.monthly_payment (2026-10-21: no
    private annuity copies). This wrapper only keeps the book's "unknown"
    contract: a missing or non-positive input is None, not $0.
    """
    principal = _dec(principal)
    annual_rate = _dec(annual_rate)
    term_months = _dec(term_months)
    if principal is None or annual_rate is None or term_months is None:
        return None
    if principal <= 0 or term_months <= 0 or annual_rate < 0:
        return None
    return dscr_pricing.monthly_payment(principal, annual_rate, int(term_months))


def _months_to_payoff(principal, annual_rate, payment):
    """Months to clear `principal` at `payment` a month, or None.

    The inverse of _annuity_payment, and the reason page 6 can say what
    putting the cash flow back into principal is actually worth. It used to
    print the SCHEDULED term beside that sentence -- "put all of it back into
    principal and the $1,040,000 loan clears in 30 years" -- which is the
    answer for a client who puts nothing back.

    None when the payment cannot clear the interest: at or below
    principal x monthly_rate the balance never falls, and a loan that is never
    repaid has no payoff term to print. EXSTNGIMPL-288 review.
    """
    principal = _dec(principal)
    annual_rate = _dec(annual_rate)
    payment = _dec(payment)
    if principal is None or annual_rate is None or payment is None:
        return None
    if principal <= 0 or payment <= 0 or annual_rate < 0:
        return None
    monthly_rate = annual_rate / Decimal("12")
    if monthly_rate == 0:
        return principal / payment
    interest_only = principal * monthly_rate
    if payment <= interest_only:
        return None
    # n = -log(1 - P*i/pmt) / log(1 + i), through float: Decimal has no log,
    # and a payoff term printed to the month does not need Decimal precision.
    ratio = Decimal("1") - (principal * monthly_rate / payment)
    months = -math.log(float(ratio)) / math.log(float(Decimal("1") + monthly_rate))
    return Decimal(str(months))


def _months_to_years(months):
    """Months as a Decimal number of years, or None."""
    months = _dec(months)
    if months is None:
        return None
    return months / Decimal("12")


def _years_pretty(months):
    """ "10 years 11 months", the way the page 7 intro states the new term."""
    months = _dec(months)
    if months is None:
        return None
    whole = int(months // 12)
    rest = int(round(float(months - whole * 12)))
    if rest == 12:  # rounding can land on a full year
        whole, rest = whole + 1, 0
    parts = [f"{whole} year{'s' if whole != 1 else ''}"]
    if rest:
        parts.append(f"{rest} month{'s' if rest != 1 else ''}")
    return " ".join(parts)


def cashflow_summary(portfolio, calculated, *, new_loan_rate=None, terms=None):
    """Every figure pages 6 and 7 print, derived once so the two agree.

    The pages share their inputs -- page 7's "financing and debt payments" is
    page 6's PITIA plus consumer debt, and its "kept as income" is page 6's
    cash flow today. Computing them in one place is what stops the two pages
    contradicting each other on the same client.

    `new_loan_rate` is the annual rate for the new portfolio loan, as a decimal
    (0.0675). It is a parameter rather than a constant because it lives in the
    base_rates table and this module does not read the database outside
    portfolio_rows. Omit it and pitia_new is unknown: the alternative is
    amortising the client's loan at a rate nobody chose.

    `terms` is dscr_projection.book_terms(projection): the DSCR dashboard's own
    priced loan (dscr_pricing). The view always passes it, and then the rate,
    loan, payment, PITIA and both cash flows are the dashboard's, so the book
    and the dashboard cannot disagree. Unavailable terms leave the new-loan
    figures unknown. `new_loan_rate` without `terms` is the older, standalone
    reading (the portfolio's own loan at that rate), kept for unit tests.
    """
    portfolio = portfolio or {}
    calculated = calculated or {}
    investments = portfolio.get("investment_totals") or {}

    gross_rent = _dec(investments.get("rent"))
    consumer_payment = _dec(calculated.get("totalNonMortgagePayment"))

    # The portfolio's CURRENT payoff term has NO SOURCE, so it is unknown.
    #
    # It was calculatedData.remainingTermCurrentMortgage -- the engine's
    # remaining term for the client's PRIMARY mortgage, which page 6 then
    # attributed to the rentals. For 283262 that is 292 months about a home
    # the page is not concerned with, beside rentals carrying their own
    # $740,000 of liens.
    #
    # A term needs a rate. PropertyEntry has no rate field and
    # SoftPullEntry.interest_rate is NULL on all 12,451 rows in production,
    # so there is nothing to derive one from; inferring it by assuming an
    # original term is a guess layered on a guess, on a figure a client plans
    # around.
    #
    # EXSTNGIMPL-288 review, Salvador: "I'd rather render the em dash than
    # ship a number we know is about the wrong loan." What makes it urgent
    # rather than theoretical is the direction of the gate -- years_off only
    # goes POSITIVE when the engine finds acceleration, which is exactly a
    # client the refinance helps. The confident wrong number therefore
    # appeared precisely where it did most harm, while the clients it hurt
    # were covered by "No benefit at current rates".
    term_current_months = None

    # The portfolio loan's own scheduled term, so both halves of the
    # before/after row are about the same loan.
    term_new_months = DSCR_LOAN_TERM_MONTHS

    # EXSTNGIMPL-288. The new loan comes from the PORTFOLIO, and deliberately
    # from the same field cash_available_summary reads. Page 7 quotes "the $X
    # loan" and pages 3 and 10 quote the cash-out against that loan; taking
    # them from two sources printed $675,000 on one page and $1,120,000 on
    # another, in the same book, for the same client.
    # aggregate() derives it from the portfolio's investment value and the
    # cash-out LTV, so it is real for every portfolio, there being no other
    # kind now.
    new_loan_amount = _dec(portfolio.get("new_loan"))

    # PITIA, now that the per-property terms exist. EXSTNGIMPL-313 asked for
    # them ("Per-property taxes, insurance and the HOA amount are still
    # missing. Needed for PITIA.") and PropertyEntry gained monthly_taxes,
    # monthly_insurance and monthly_hoa afterwards -- this module just never
    # read them, so both figures stayed hardcoded to None.
    #
    # Still all-or-nothing: _escrow returns None if any property is missing a
    # term, and a PITIA short of its T, I or A understates financing and
    # overstates every cash-flow figure below it. The em dashes remain for a
    # portfolio whose expenses were never captured -- they are now a statement
    # about the data rather than about this function.
    escrow = _dec(investments.get("escrow"))

    # Today: what the existing loans cost, plus escrow.
    pitia_current = _add(_dec(investments.get("loan_payment")), escrow)

    # After: the new portfolio loan's P&I, plus the same escrow -- taxes,
    # insurance and dues follow the properties, not the financing.
    #
    # The rate is the caller's (base_rates.dscr) and the term is the LOAN'S
    # OWN -- DSCR_LOAN_TERM_MONTHS, not the engine's accelerated term for a
    # different mortgage. Absent the rate, pitia_new stays unknown rather than
    # being amortised at a rate nobody chose.
    new_loan_payment = _annuity_payment(
        new_loan_amount, new_loan_rate, DSCR_LOAN_TERM_MONTHS
    )
    pitia_new = _add(new_loan_payment, escrow)

    # What the properties clear before the consumer debt is served. The page 6
    # intro states it, and it is the intermediate step of the row below -- so it
    # is derived here rather than subtracted again in the template.
    properties_clearing = _sub(gross_rent, pitia_current)

    # Today: rent, less financing, less the consumer debt riding alongside it.
    cash_flow_today = _sub(gross_rent, pitia_current, consumer_payment)
    # After: the consumer debt is gone, so that term is a real zero, not a gap.
    cash_flow_new = _sub(gross_rent, pitia_new)

    if terms is not None:
        # The dashboard's priced loan (see the docstring). Today's side comes
        # from the same projection when it priced, so the before/after delta is
        # one model's; when it could not price, today's side stays the book's
        # own and the new-loan side is unknown.
        if terms.get("available"):
            gross_rent = _dec(terms.get("gross_rent"))
            consumer_payment = _dec(terms.get("current_debt_payment"))
            pitia_current = _dec(terms.get("current_door_service"))
            properties_clearing = _sub(gross_rent, pitia_current)
            cash_flow_today = _dec(terms.get("current_cash_flow"))
            new_loan_amount = _dec(terms.get("new_loan"))
            new_loan_rate = _dec(terms.get("rate"))
            # The new loans' own payments (kept doors' payments are in PITIA).
            new_loan_payment = _dec(terms.get("new_loan_payment"))
            pitia_new = _dec(terms.get("door_service"))
            cash_flow_new = _dec(terms.get("cash_flow"))
        else:
            new_loan_amount = new_loan_rate = new_loan_payment = None
            pitia_new = cash_flow_new = None
    consumer_payment_new = Decimal("0")
    if terms is not None:
        consumer_payment_new = (
            _dec(terms.get("debt_payment")) if terms.get("available") else None
        )
    cash_flow_delta = _sub(cash_flow_new, cash_flow_today)

    # Page 7 states financing and consumer debt as one number.
    financing_and_debt = None
    if pitia_current is not None and consumer_payment is not None:
        financing_and_debt = pitia_current + consumer_payment

    # What the new loan clears in when the whole new cash flow goes back into
    # principal -- the sentence page 6 actually makes. It printed the
    # SCHEDULED term beside that sentence, so "put all of it back into
    # principal" changed nothing: $1,040,000 at 6.75% with $1,123 a month
    # extra clears in 20.2 years, and the page said 30.
    #
    # Used only in that sentence. It is NOT fed into years_off: that would
    # Three cases, and the middle one is the trap. A cash flow we KNOW is
    # zero or negative means there is nothing extra to apply and the loan
    # clears on schedule -- a real answer. A cash flow we do not know is not
    # that: "put all of it back into principal" promises to apply a figure we
    # do not have, so the payoff is unknown rather than the scheduled term.
    term_new_accelerated_months = None
    # A plan with hard money has a 12-month interest-only loan in it: no
    # amortising payoff to project.
    has_hard_money = bool((terms or {}).get("hard_money_count"))
    if new_loan_payment and cash_flow_new is not None and not has_hard_money:
        extra_principal = cash_flow_new if cash_flow_new > 0 else Decimal("0")
        term_new_accelerated_months = _months_to_payoff(
            new_loan_amount, new_loan_rate, new_loan_payment + extra_principal
        )

    term_current_years = _months_to_years(term_current_months)
    term_new_years = _months_to_years(term_new_months)
    term_new_accelerated_years = _months_to_years(term_new_accelerated_months)
    # Unknown while the current side is: a saving is a difference and one
    # operand has no source. _sub propagates, so no guard is needed here --
    # but this is the figure the page headlines, so it is said out loud.
    years_off = _sub(term_current_years, term_new_accelerated_years)

    # Also the engine's PRIMARY-mortgage pair, so their difference is not
    # interest saved on the portfolio loan. Same missing rate, same answer.
    interest_never_paid = None

    buying_power = None
    if cash_flow_delta is not None:
        buying_power = cash_flow_delta / Decimal("1000") * DSCR_BUYING_POWER_PER_1000

    # EXSTNGIMPL-288 review. The page used to print DSCR_TARGET_COVERAGE as
    # though it were this portfolio's measured coverage: "still covers its own
    # financing at 1.15x". For 283262 the real figure is 9,770 / 8,647 = 1.13,
    # and a coverage claim we have not measured cannot go to a borrower. None
    # when either half is unknown, so the page drops the sentence rather than
    # quoting a target as a result.
    coverage_ratio = None
    if gross_rent is not None and pitia_new:
        coverage_ratio = (gross_rent / pitia_new).quantize(Decimal("0.01"))

    return {
        "door_count": investments.get("door_count") or 0,
        "coverage_ratio": coverage_ratio,
        "target_coverage": DSCR_TARGET_COVERAGE,
        "meets_target_coverage": (
            coverage_ratio is not None and coverage_ratio >= DSCR_TARGET_COVERAGE
        ),
        "gross_rent": gross_rent,
        "consumer_payment": consumer_payment,
        # Consumer payments left after the new loan: the dashboard's remaining
        # debt (terms), or a real $0 in the standalone reading, where the
        # refinance clears them all.
        "consumer_payment_new": consumer_payment_new,
        "pitia_current": pitia_current,
        "pitia_new": pitia_new,
        "new_loan_amount": new_loan_amount,
        "properties_clearing": properties_clearing,
        "cash_flow_today": cash_flow_today,
        "cash_flow_new": cash_flow_new,
        "cash_flow_delta": cash_flow_delta,
        # The page's "Yearly Cash Flow Freed" (it multiplied in the template).
        "cash_flow_delta_yearly": (
            None if cash_flow_delta is None else cash_flow_delta * 12
        ),
        "financing_and_debt": financing_and_debt,
        "term_current_years": term_current_years,
        "term_new_years": term_new_years,
        "term_new_accelerated_years": term_new_accelerated_years,
        "term_new_pretty": _years_pretty(term_new_accelerated_months),
        "years_off": years_off,
        "interest_never_paid": interest_never_paid,
        "buying_power_per_1000": DSCR_BUYING_POWER_PER_1000,
        "buying_power": buying_power,
        # The new loan's pricing, from the same terms (None when unpriced).
        "new_loan_rate": _dec(new_loan_rate),
        "new_loan_payment": new_loan_payment,
        # The dashboard's per-property plan, door by door.
        "properties": (terms or {}).get("properties"),
        "plan_summary": (terms or {}).get("summary"),
        "hard_money_count": (terms or {}).get("hard_money_count") or 0,
        "fico_missing_assumed_640": bool((terms or {}).get("fico_missing_assumed_640")),
        "rate_note": (terms or {}).get("rate_note"),
        "unavailable_reason": (terms or {}).get("unavailable_reason")
        if terms is not None and not terms.get("available")
        else None,
    }


# ---------------------------------------------------------------------------
# Page 8 -- "More Doors"
#
# How many further rentals the cash at closing can put a down payment on. The
# cash is cash_available_summary's cash_in_hand -- the same figure pages 3 and
# 10 print -- so all three agree by construction.
#
# The three inputs below are ASSUMPTIONS taken from the approved copy, not
# derivations and not client data: a representative door price, the down payment
# a DSCR lender wants on a purchase, and what a door of that price rents for.
# They are constants so the page quotes one set of figures from one place, and
# so a rep can see immediately what the arithmetic rests on.
# ---------------------------------------------------------------------------

DSCR_DOOR_PRICE = Decimal("250000")
# DSCR_DOWN_PAYMENT_SHARE is defined with the portfolio constants above: both
# this page and the capacity figure on page 3 are sized on it, and they used
# to disagree (15% here, 20% there) for the same client.
# The design labels the per-door cash "15% down on a $250,000 door" and prints
# $42,500 -- but 15% of $250,000 is $37,500. The $5,000 gap is closing costs, so
# it is modelled as exactly that rather than by bending the down-payment share
# to fit (which would make the label wrong instead of the figure). Flag on the
# ticket if the intent was a different price or a different percentage.
DSCR_DOOR_CLOSING_COST = Decimal("5000")
# Monthly rent as a share of price. 0.0082 x $250,000 = $2,050, the per-door
# rent the design's "$30,270 a month" implies for ten new doors.
DSCR_NEW_DOOR_RENT_RATIO = Decimal("0.0082")


def expansion_summary(portfolio, cash_available=None):
    """Page 8's figures: doors the cash at closing can buy, and the rent they add.

    Takes the NET cash from cash_available_summary, not the gross reach on the
    portfolio -- page 8 and page 10 print the same number.
    """
    portfolio = portfolio or {}
    cash_available = cash_available or {}
    investments = portfolio.get("investment_totals") or {}

    cash_at_closing = _dec(cash_available.get("cash_in_hand"))
    down_payment = DSCR_DOOR_PRICE * DSCR_DOWN_PAYMENT_SHARE + DSCR_DOOR_CLOSING_COST

    doors_affordable = None
    cash_deployed = None
    reserves_left = None
    if cash_at_closing is not None and down_payment > 0:
        doors_affordable = int(cash_at_closing // down_payment)
        cash_deployed = down_payment * doors_affordable
        reserves_left = cash_at_closing - cash_deployed

    current_doors = investments.get("door_count") or 0
    current_rent = _dec(investments.get("rent"))

    rent_per_new_door = DSCR_DOOR_PRICE * DSCR_NEW_DOOR_RENT_RATIO
    rent_added = None
    rent_after = None
    if doors_affordable is not None:
        rent_added = rent_per_new_door * doors_affordable
        if current_rent is not None:
            rent_after = current_rent + rent_added

    # What the portfolio is worth once those doors are bought: today's
    # investment value plus the doors at DSCR_DOOR_PRICE. Here rather than in
    # a template so the second letter and page 8 cannot print two different
    # totals for the same client.
    current_value = _dec(investments.get("value"))
    value_added = None
    portfolio_value_after = None
    if doors_affordable is not None:
        value_added = DSCR_DOOR_PRICE * doors_affordable
        if current_value is not None:
            portfolio_value_after = current_value + value_added

    return {
        "cash_at_closing": cash_at_closing,
        "door_price": DSCR_DOOR_PRICE,
        "down_payment_per_door": down_payment,
        "door_closing_cost": DSCR_DOOR_CLOSING_COST,
        "down_payment_percent": int(DSCR_DOWN_PAYMENT_SHARE * 100),
        "doors_affordable": doors_affordable,
        "cash_deployed": cash_deployed,
        "reserves_left": reserves_left,
        "current_doors": current_doors,
        "doors_after": (
            (current_doors + doors_affordable) if doors_affordable is not None else None
        ),
        "rent_per_new_door": rent_per_new_door,
        "rent_added": rent_added,
        "rent_added_yearly": rent_added * 12 if rent_added is not None else None,
        "rent_after": rent_after,
        # What the new doors are worth, which is the GAIN. Kept apart from
        # portfolio_value_after because a card that prints "+" in front of a
        # figure is claiming an increase, and the total is not one: at $1.3M
        # owned and four doors the total reads +$2.3M where the gain is $1M.
        # EXSTNGIMPL-290 review.
        "value_added": value_added,
        "portfolio_value_after": portfolio_value_after,
        # Real estate each dollar of CASH DEPLOYED controls. Not 1 / 0.15 =
        # 6.67: the page pairs this with cash_deployed, and that figure also
        # carries DSCR_DOOR_CLOSING_COST per door, so the down-payment share
        # alone overstated it. $1,000,000 of property for $170,000 of cash is
        # 5.88, and $170,000 x 6.67 is not $1,000,000 -- the sentence used to
        # contradict the number beside it. EXSTNGIMPL-288 review.
        "leverage_per_dollar": (
            (DSCR_DOOR_PRICE * doors_affordable / cash_deployed).quantize(
                Decimal("0.01")
            )
            if cash_deployed
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Page 9 -- "Annual Tax Deduction"
#
# Entirely real. Despite their names, currentYearlyTaxBenefit and
# potentialTaxBenefitsStartingFirstYear are DEDUCTION amounts, not tax saved:
# potential_tax_benefit_starting_first_year() returns
# `balance * rate + property_taxes` and never multiplies by TAX_SAVINGS_RATE.
# So they are exactly what this page labels "deductible today" and "deductible
# with GoodLoan", and subtracting yearly property taxes recovers the mortgage
# interest half that the design shows beside them.
#
# (Page 3 prints the same two fields under "annual tax benefit", which is the
# looser label of the two. Worth settling on the ticket -- a deduction and the
# tax it saves differ by the bracket.)
# ---------------------------------------------------------------------------


def tax_deduction_summary(calculated, financial_data=None):
    """Page 9's two rows: what is deductible today, and after the refinance."""
    calculated = calculated or {}
    financial_data = financial_data or {}

    # Consumer interest earns no deduction, which is the page's whole point.
    non_deductible = _total(
        [
            {"v": calculated.get("interestYearlyCreditCards")},
            {"v": calculated.get("interestYearlyCarLoan")},
            {"v": calculated.get("interestYearlyInstallment")},
        ],
        "v",
    )

    property_taxes = _dec(financial_data.get("propertyTaxes"))
    deductible_today = _dec(calculated.get("currentYearlyTaxBenefit"))
    deductible_new = _dec(calculated.get("potentialTaxBenefitsStartingFirstYear"))

    # The engine bundles interest and taxes; the page shows them apart.
    mortgage_interest_today = _sub(deductible_today, property_taxes)
    mortgage_interest_new = _sub(deductible_new, property_taxes)

    more_deducted = _dec(calculated.get("yearlyTaxBenefitDifference"))
    if more_deducted is None:
        more_deducted = _sub(deductible_new, deductible_today)
    if more_deducted is not None and more_deducted < 0:
        more_deducted = None

    from sales_app.services import TAX_SAVINGS_RATE

    bracket = Decimal(str(TAX_SAVINGS_RATE))
    worth_at_bracket = None
    if non_deductible is not None:
        worth_at_bracket = non_deductible * bracket

    return {
        "non_deductible_today": non_deductible,
        # After the refinance the consumer balances are gone, so this is a real
        # zero rather than a missing figure.
        "non_deductible_left": Decimal("0") if non_deductible is not None else None,
        "property_taxes": property_taxes,
        "mortgage_interest_today": mortgage_interest_today,
        "mortgage_interest_new": mortgage_interest_new,
        "deductible_today": deductible_today,
        "deductible_new": deductible_new,
        "more_deducted": more_deducted,
        "bracket_percent": int(bracket * 100),
        "worth_at_bracket": worth_at_bracket,
    }


# ---------------------------------------------------------------------------
# Page 10 -- "Your Cash Available"
#
# The page that shows the whole cash-out derivation, and the one that settles
# what pages 3 and 8 quote. Two rows:
#
#   today   investment value - existing liens = equity, and $0 reachable
#           because a DTI lender will not lend against it
#   after   investment value x 80% = the new loan, less the payoffs, less
#           closing costs = cash in hand
#
# Every figure the approved design prints falls out of this: $1,400,000 of
# value, $520,000 of liens, $880,000 of equity, a $1,120,000 loan, $662,000 of
# payoffs (the liens plus the consumer debt) and $436,000 in hand. Which in turn
# gives page 8 its 10 doors, $11,000 of reserves and $20,500 of new monthly
# rent, and page 11 its $246,000 a year -- all of which had been unreachable
# while the cash figure was computed on the whole portfolio at 75%.
# ---------------------------------------------------------------------------


def cash_available_summary(portfolio, calculated=None, *, terms=None):
    """The cash-out derivation, and the cash figure the whole book quotes.

    With `terms` (dscr_projection.book_terms, which the view always passes)
    the loan, LTV, closing costs, payoffs and cash in hand are the dashboard's
    max-cash sizing, so pages 3, 8 and 10 print the dashboard's cash. Without
    it, the portfolio's own 80% loan (unit tests).
    """
    portfolio = portfolio or {}
    calculated = calculated or {}
    if terms is not None:
        return _cash_from_terms(portfolio, terms)

    investment_value = _dec(portfolio.get("investment_value"))
    existing_lien = _dec(portfolio.get("investment_liens"))
    new_loan = _dec(portfolio.get("new_loan"))

    equity_locked = _sub(investment_value, existing_lien)

    # Everything the new loan has to clear: the liens it replaces, plus the
    # consumer balances that are the point of the refinance.
    consumer_debt = _dec(calculated.get("nonMortgageBalance"))
    payoffs = None
    if existing_lien is not None and consumer_debt is not None:
        payoffs = existing_lien + consumer_debt

    closing_costs = None
    if new_loan is not None:
        closing_costs = new_loan * DSCR_CLOSING_COST_SHARE

    cash_in_hand = _sub(new_loan, payoffs, closing_costs)
    if cash_in_hand is not None and cash_in_hand < 0:
        cash_in_hand = Decimal("0")
    # Before the consumer payoffs: the dashboard's "cash out available".
    cash_available = _sub(new_loan, existing_lien, closing_costs)
    if cash_available is not None and cash_available < 0:
        cash_available = Decimal("0")

    return {
        "investment_value": investment_value,
        "existing_lien": existing_lien,
        "equity_locked": equity_locked,
        "ltv_percent": portfolio.get("cash_out_ltv_percent"),
        "new_loan": new_loan,
        "consumer_debt": consumer_debt,
        "payoffs": payoffs,
        "closing_costs": closing_costs,
        "cash_available": cash_available,
        "cash_in_hand": cash_in_hand,
        # $0 today is the argument, not a gap: a DTI lender will not lend
        # against rental equity without returns.
        "cash_today": Decimal("0") if equity_locked is not None else None,
        "door_count": (portfolio.get("investment_totals") or {}).get("door_count") or 0,
        "target_coverage": DSCR_TARGET_COVERAGE,
    }


def _cash_from_terms(portfolio, terms):
    """cash_available_summary's figures, from the dashboard's priced loan."""
    investments = portfolio.get("investment_totals") or {}
    door_count = investments.get("door_count") or 0
    if not terms.get("available"):
        investment_value = _dec(portfolio.get("investment_value"))
        existing_lien = _dec(portfolio.get("investment_liens"))
        equity_locked = _sub(investment_value, existing_lien)
        return {
            "investment_value": investment_value,
            "existing_lien": existing_lien,
            "equity_locked": equity_locked,
            "ltv_percent": None,
            "new_loan": None,
            "consumer_debt": None,
            "payoffs": None,
            "closing_costs": None,
            "cash_available": None,
            "cash_in_hand": None,
            "cash_today": Decimal("0") if equity_locked is not None else None,
            "door_count": door_count,
            "target_coverage": DSCR_TARGET_COVERAGE,
            "fico_missing_assumed_640": bool(terms.get("fico_missing_assumed_640")),
            "unavailable_reason": terms.get("unavailable_reason"),
        }
    investment_value = _dec(terms.get("door_value"))
    existing_lien = _dec(terms.get("liens"))
    cleared = _dec(terms.get("cleared_balance"))
    properties = terms.get("properties") or []
    # Only the financed doors' liens are paid off; kept doors keep theirs.
    refinanced_liens = sum(
        (_dec(p["lien"]) for p in properties if p["kind"] != "keep"), Decimal("0")
    )
    equity_locked = _sub(investment_value, existing_lien)
    ltv = _dec(terms.get("ltv"))
    return {
        "investment_value": investment_value,
        "existing_lien": existing_lien,
        "equity_locked": equity_locked,
        "ltv_percent": int(ltv * 100) if ltv is not None else None,
        "new_loan": _dec(terms.get("new_loan")),
        "consumer_debt": cleared,
        "payoffs": _add(refinanced_liens, cleared),
        # Closing costs plus any hard-money points: the costs the page prints.
        "closing_costs": _add(terms.get("closing_costs"), terms.get("points")),
        "properties": properties,
        # The plan's cash out (before the consumer payoffs) -- the figure the
        # dashboard, the client page and the portal print -- and what is left
        # after them, which Ten More Doors spends.
        "cash_available": _dec(terms.get("cash_available")),
        "cash_in_hand": _dec(terms.get("cash_at_closing")),
        "cash_today": Decimal("0") if equity_locked is not None else None,
        "door_count": door_count,
        "target_coverage": DSCR_TARGET_COVERAGE,
        "fico_missing_assumed_640": bool(terms.get("fico_missing_assumed_640")),
        "unavailable_reason": None,
    }
