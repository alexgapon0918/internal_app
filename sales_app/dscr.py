"""Portfolio, debt and coverage aggregates for DSCR clients (EXSTNGIMPL-299).

The portal's standard view models one owner-occupied mortgage and one set of
consumer debts. A DSCR borrower is an investor: qualification turns on what the
doors collect against what they cost, and on debt held by an entity that a
consumer credit pull never sees. None of that is in `calculated_data`.

This module is the single owner of those aggregates. `dscr_email.portfolio_summary`
delegates here rather than summing `property_entries` a second time -- the
warning in that module's docstring ("duplicating any of that here would give us
two models to keep in agreement") applies with more force now that a dashboard
reads the same figures.

WHAT IS DELIBERATELY NOT HERE
-----------------------------

*Projection.* Recapitalisation sizing, buying power, the "ten more doors"
expansion math. Those live in `sales_app.dscr_projection`, which builds on
this module; this module only describes the portfolio as it stands today.

*The verdict against the PROPOSED loan.* `coverage_verdict` reads today's
coverage and today's leverage against jane's thresholds (EXSTNGIMPL-299,
comment 17308). Coverage on the new payment is `dscr_projection`'s, reported
per sizing; the verdict stays about the portfolio as it stands, and says so.

ABSENT IS NOT ZERO
------------------

Every function here returns None -- never 0 -- for a figure nobody has recorded.
Rent is rep-entered from the lease and is NULL until it is; taxes, insurance and
HOA dues are the same. A missing input that lands as 0 does not produce a
cautious DSCR, it produces a confident one that is wrong in the borrower's
favour, on the number the loan approval turns on. `clean_rent` established that
rule for rent and this module holds to it for everything else.
"""

from decimal import Decimal, ROUND_HALF_UP

from sales_app.client_types import DSCR_MAX_LTV
from sales_app.models import PropertyEntry, SoftPullEntry

ZERO = Decimal("0")

# The cash-out ceiling a DSCR borrower prices against, as a Decimal so it can
# multiply a property value without going through float. client_types holds the
# canonical float; this is that same number, not a second opinion about it.
MAX_LTV = Decimal(str(DSCR_MAX_LTV))

# jane, EXSTNGIMPL-299 comment 17308 (2026-09-22): "the coverage threshold at
# least 1.0x but we can go as low as no ratio with 70% LTV". Two routes in:
# rent that covers the debt, or leverage low enough that coverage is not asked.
MIN_COVERAGE = Decimal("1.00")
NO_RATIO_MAX_LTV = Decimal("0.70")

# The minimum down payment on a purchase (Salvador, EXSTNGIMPL-299). The
# dashboard's buying power, Ten More Doors and financing capacity, and the
# client book's capacity and More Doors pages, all size purchases on it.
PURCHASE_DOWN_PAYMENT = Decimal("0.15")


def _dec(value):
    """A Decimal, or None. None and blank stay None -- they are not zero."""
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None


def _sum(values):
    """Sum, treating None as absent. Returns None when NOTHING was present.

    The distinction is the point: a total of zero means every contributing row
    said zero, while None means no row said anything. A portfolio with no
    recorded rent must not report rent of $0.
    """
    present = [v for v in (_dec(v) for v in values) if v is not None]
    if not present:
        return None
    return sum(present, ZERO)


def _quantize(value, places="0.01"):
    if value is None:
        return None
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


# --------------------------------------------------------------------------- #
# Properties
# --------------------------------------------------------------------------- #


def _available_equity(row):
    """Equity reachable at the DSCR 80% LTV cap, or None.

    NOT `estimated_equity`, which is the vendor's value-minus-liens figure. What
    a borrower can actually draw is bounded by the product's cap, so a property
    can hold real equity and still offer nothing to take out. Floored at zero
    rather than going negative: a property past the cap offers nothing, which is
    a different statement from owing us money.
    """
    return _equity_at(row, MAX_LTV)


def _equity_at(row, cap):
    """Equity reachable at `cap` LTV, floored at zero, or None without a value."""
    value = _dec(row.estimated_value)
    if value is None:
        return None
    loans = _dec(row.open_loan_balance) or ZERO
    return max(ZERO, (value * cap) - loans)


def financing_capacity(rows):
    """The financing the client's equity supports, or None.

    The ONE definition, for the dashboard and the client book alike: they
    computed it two ways and printed two numbers for the same client until
    EXSTNGIMPL-299 settled it on the dashboard's maths (Salvador,
    2026-10-20). Available equity on every property passed in -- all real
    estate, the primary home included -- at the 80% cash-out LTV, used as a
    15% down payment: equity / 0.15 (his "x 6.66").

    `rows` are dicts with `estimated_value` and `open_loan_balance`, which
    both the dashboard's property_rows() and the book's plain rows carry. A
    property with no value would silently shrink the total, so it makes the
    whole figure None rather than an understatement. No loan balance is read
    as owned outright, as everywhere else on the dashboard.
    """
    rows = list(rows or [])
    if not rows:
        return None
    equity = ZERO
    for row in rows:
        value = _dec(row.get("estimated_value"))
        if value is None:
            return None
        loans = _dec(row.get("open_loan_balance")) or ZERO
        equity += max(ZERO, (value * MAX_LTV) - loans)
    return {
        "equity": equity,
        "down_payment_rate": PURCHASE_DOWN_PAYMENT,
        "financing": equity / PURCHASE_DOWN_PAYMENT,
    }


def _debt_service(row):
    """Monthly PITIA for one property, and which basis was available.

    Returns (amount, basis). basis is "pitia" when taxes, insurance and dues
    are all recorded, "pi" when only the loan payment is. A property with no
    recorded payment at all returns (None, None) -- it contributes nothing and
    is reported as a gap rather than counted as free to hold.
    """
    principal_interest = _dec(row.open_loan_payment)
    taxes = _dec(row.monthly_taxes)
    insurance = _dec(row.monthly_insurance)
    hoa = _dec(row.monthly_hoa)

    if principal_interest is None:
        return None, None

    if taxes is not None and insurance is not None and hoa is not None:
        return principal_interest + taxes + insurance + hoa, "pitia"

    # Partial escrow data is deliberately NOT added in. Adding taxes but not
    # insurance produces a denominator that is neither P&I nor PITIA, and
    # nothing downstream could describe what it was. The basis label has to
    # stay true to the arithmetic it names.
    return principal_interest, "pi"


def property_rows(user_id):
    """Every property on file, primary first, each annotated for display."""
    rows = []
    for row in PropertyEntry.objects.filter(user_id=user_id).order_by(
        "-is_primary", "address_normalized"
    ):
        service, basis = _debt_service(row)
        rows.append(
            {
                "entry": row,
                "id": row.pk,
                "address": row.address,
                "is_primary": row.is_primary,
                "source": row.source,
                "is_manual": row.source == PropertyEntry.SOURCE_MANUAL,
                "estimated_value": _dec(row.estimated_value),
                "estimated_equity": _dec(row.estimated_equity),
                "available_equity": _available_equity(row),
                "open_loan_balance": _dec(row.open_loan_balance),
                "open_loan_payment": _dec(row.open_loan_payment),
                "monthly_rent": _dec(row.monthly_rent),
                "rent_source": row.rent_source,
                "property_type": row.property_type,
                "monthly_taxes": _dec(row.monthly_taxes),
                "monthly_insurance": _dec(row.monthly_insurance),
                "monthly_hoa": _dec(row.monthly_hoa),
                "debt_service": service,
                "debt_service_basis": basis,
            }
        )
    return rows


def portfolio(user_id):
    """The client's real estate, split primary vs doors, or None if they own none.

    None means "no properties on file", which for a DSCR client is a data gap
    worth showing as such -- not an empty portfolio worth showing as zeros.
    """
    rows = property_rows(user_id)
    if not rows:
        return None

    primary = [r for r in rows if r["is_primary"]]
    doors = [r for r in rows if not r["is_primary"]]

    return {
        "all": rows,
        # At most one, but the vendor has no uniqueness guarantee and a second
        # address matching the client's own would otherwise vanish silently.
        "primary": primary[0] if primary else None,
        "extra_primaries": primary[1:],
        "doors": doors,
        "door_count": len(doors),
        "total_value": _sum(r["estimated_value"] for r in rows),
        "total_equity": _sum(r["estimated_equity"] for r in rows),
        "total_available_equity": _sum(r["available_equity"] for r in rows),
        "total_loan_balance": _sum(r["open_loan_balance"] for r in rows),
        "door_value": _sum(r["estimated_value"] for r in doors),
        "door_equity": _sum(r["estimated_equity"] for r in doors),
        "door_available_equity": _sum(r["available_equity"] for r in doors),
        "door_loan_balance": _sum(r["open_loan_balance"] for r in doors),
        "doors_missing_value": [r for r in doors if r["estimated_value"] is None],
        "gross_rent": _sum(r["monthly_rent"] for r in doors),
        "doors_missing_rent": [r for r in doors if r["monthly_rent"] is None],
        # EXSTNGIMPL-303 review, fourth round. A door with rent but no payment
        # is excluded from the ratio just as surely as one with no rent, and
        # nothing counted it -- so the copy said "rent is missing on 0 of 2"
        # and the cash flow took both doors' rent against one door's payment.
        "doors_missing_payment": [r for r in doors if r["debt_service"] is None],
        "doors_missing_escrow": [
            r for r in doors if r["debt_service_basis"] != "pitia"
        ],
    }


# --------------------------------------------------------------------------- #
# Debts
# --------------------------------------------------------------------------- #


def is_business_debt(row):
    """Whether this debt belongs to the entity rather than the person.

    THE single definition, deliberately. Two things read it and they must never
    disagree: this module, which files the row into the Business panel, and
    `calculate_soft_pull_totals`, which must then leave that same row OUT of
    the consumer aggregates. If one said business and the other said personal,
    a debt would either be counted twice or vanish from both panels.

    Two ways to be business, and both matter. `ownership` is the rep's call
    about THIS row -- an entity-held credit card sits in `revolving` and
    nothing but the flag can say so. The category test covers the debt types
    only a business ever holds, so a rep adding an equipment loan does not have
    to remember to flip a second field for it to be treated correctly.
    """
    return (
        row.ownership == SoftPullEntry.Ownership.BUSINESS
        or row.category in SoftPullEntry.BUSINESS_CATEGORIES
    )


def _weighted_rate(rows):
    """Balance-weighted average rate over rows that HAVE a rate, or None.

    Rows with no recorded rate are excluded from both sides of the fraction
    rather than counted at zero, which would drag the blend toward 0% in
    proportion to how little we know. `debt_split` reports how many were
    excluded so the figure can be shown with its own caveat.
    """
    numerator = ZERO
    denominator = ZERO
    for row in rows:
        rate = _dec(row.interest_rate)
        balance = _dec(row.balance_amount)
        if rate is None or balance is None or balance <= ZERO:
            continue
        numerator += rate * balance
        denominator += balance
    if denominator <= ZERO:
        return None
    return _quantize(numerator / denominator, "0.001")


def _debt_bucket(rows):
    return {
        "rows": rows,
        "count": len(rows),
        "balance": _sum(r.balance_amount for r in rows),
        "payment": _sum(r.payment_amount for r in rows),
        "weighted_rate": _weighted_rate(rows),
        "missing_rate_count": sum(1 for r in rows if r.interest_rate is None),
    }


def _sum_strict(rows, key):
    """Sum a column, or None if ANY row is missing it.

    The counterpart to _sum, which skips a gap and totals the rest. For a lien
    or a payment that understates what the client owes, so EXSTNGIMPL-288
    made those all-or-nothing. Local to split_mortgage_by_use: _sum's leniency
    is load-bearing elsewhere in this module and changing it would move the
    dashboard's figures, which is EXSTNGIMPL-299's call, not this ticket's.
    """
    present = [_dec(row.get(key)) for row in rows]
    if not present or any(value is None for value in present):
        return None
    return sum(present, ZERO)


def _portfolio_parts(summary):
    """(any_rows, primary_row, rental_rows) from EITHER portfolio shape.

    EXSTNGIMPL-288 review, Salvador: this function moved here so 299 could
    reuse it, but it read has_portfolio / primary / investment_totals, and
    only dscr_book.aggregate() produces those. portfolio() in this module
    returns doors / door_loan_balance and no has_portfolio, so a 299 caller
    passing it in fell straight through to the credit-report branch -- the
    double-count this function exists to prevent, arrived at silently.

    Both shapes carry the two things actually needed: the primary row and the
    rental rows. Reading those rather than a precomputed total is what makes
    one implementation serve both, since the totals differ in name AND in
    rule (portfolio() sums leniently through _sum; see _sum_strict).

    An unrecognised non-empty mapping raises rather than guessing. Empty and
    None stay quiet: monthly_debt_table passes {} to mean "no portfolio".
    """
    if not summary:
        return False, None, []
    if "investment_totals" in summary or "has_portfolio" in summary:
        return (
            bool(summary.get("has_portfolio")),
            summary.get("primary"),
            summary.get("investments") or [],
        )
    if "doors" in summary:
        return (
            bool(summary.get("all")),
            summary.get("primary"),
            summary.get("doors") or [],
        )
    raise ValueError(
        "split_mortgage_by_use: unrecognised portfolio shape "
        f"(keys: {sorted(summary)[:8]}). Pass dscr_book.aggregate() or "
        "dscr.portfolio() output, or {} for no portfolio."
    )


def split_mortgage_by_use(financial_data, portfolio_summary):
    """(primary, rental) mortgage figures, split by what each loan is on.

    Lives here rather than in dscr_book because it is not a book concern: the
    DSCR projection rules (EXSTNGIMPL-299) need the same split, and a copy in
    two modules is how the two would drift.

    EXSTNGIMPL-313's lesson. There the bug was
    mortgageOverallBalance + mortgageHighestBalance -- two names for one set of
    loans, so the largest mortgage printed twice and carried a 4x payment
    reduction downstream. The book can reach the same place by mixing its two
    mortgage sources, because they are two vendors describing the same loans:

        mortgageOverallBalance   the credit report's mortgage total, summed
                                 over real-estate tradelines, which the report
                                 lists FLAT -- rentals alongside the home, with
                                 nothing marking which is which
                                 (prefi/mapping.py:204)
        property_entries         Pre-Fi's Properties[], the only source that
                                 groups loans BY PROPERTY, and so the only one
                                 that knows which loan is the home

    Measured against production on 2026-09-14, over every client then holding
    a rental row. The per-client figures are on EXSTNGIMPL-288 rather than
    here: they are real client IDs beside their mortgage balances, which is
    not something a source comment should carry.

    The shape of the result is what matters. For a client with a home and a
    rental the credit total tracked the PRIMARY alone; for a client with
    rentals and no home on file it tracked the RENTAL alone. There is no rule
    that holds for both, which is exactly Zaur's finding on 313: the split is
    not derivable from the credit report. Subtracting rentals out of the
    credit total -- the obvious fix -- would wrongly cut a five-figure sum off
    the home loan of a client whose credit total already excluded them.

    So when the client has property rows, BOTH figures come from
    property_entries. One source cannot overlap itself, and the two rows
    reconcile with each other whatever the other vendor says. A client with
    rentals but no primary row shows $0 against the home, which is true: they
    have no home recorded. The credit total is used only when there are no
    property rows at all -- the case the book has always handled, where no
    split exists to make.
    """
    financial_data = financial_data or {}
    any_rows, primary_row, rental_rows = _portfolio_parts(portfolio_summary)

    credit_total = _dec(financial_data.get("mortgageOverallBalance"))
    credit_payment = _dec(financial_data.get("mortgageMonthlyPayment"))

    if not any_rows:
        # No property rows: nothing to split against, and no rental row to draw.
        return (
            {"balance": credit_total, "payment": credit_payment},
            {"balance": None, "payment": None},
        )

    # Summed from the rental ROWS, not from a caller's totals: the two
    # portfolio shapes name them differently and sum them by different rules.
    rental = {
        "balance": _sum_strict(rental_rows, "open_loan_balance"),
        "payment": _sum_strict(rental_rows, "open_loan_payment"),
    }

    if primary_row is None:
        # Rentals but no home on file. $0 against the home is a fact about
        # this client, not a gap: there is no home to carry a balance.
        return ({"balance": ZERO, "payment": ZERO}, rental)

    # A home IS on file. Its balance is then whatever the row says, including
    # None -- which used to be flattened to $0 by an `or`, so a home whose
    # lien nobody had captured printed as owned outright and the debt table's
    # total silently understated what the client owes. _section already
    # carries the distinction: a None payment marks the section incomplete and
    # the template prints the total as a floor. EXSTNGIMPL-288 review.
    return (
        {
            "balance": _dec(primary_row.get("open_loan_balance")),
            "payment": _dec(primary_row.get("open_loan_payment")),
        },
        rental,
    )


def debt_split(user_id):
    """Personal vs business debt for the dashboard's two panels.

    Only rows the rep has left included count toward the totals --
    `flag_for_including` is their decision about what this client's picture
    actually is, and it is honoured here exactly as the soft-pull totals honour
    it. Excluded rows are still returned so the panels can render them greyed,
    the way the soft-pull accordions do.

    A row counts as business when the REP marked it so, or when its category is
    one only a business holds. Both directions matter: an entity-held card sits
    in `revolving` and only `ownership` can say so, while a rep adding an
    equipment loan should not have to also remember to flip a second field.
    """
    entries = list(SoftPullEntry.objects.filter(user_id=user_id))

    included = [r for r in entries if r.flag_for_including]
    excluded = [r for r in entries if not r.flag_for_including]

    personal = [r for r in included if not is_business_debt(r)]
    business = [r for r in included if is_business_debt(r)]

    personal_bucket = _debt_bucket(personal)
    business_bucket = _debt_bucket(business)

    return {
        "personal": personal_bucket,
        "business": business_bucket,
        "excluded": excluded,
        # The design's combined "Balances Total" row.
        "total_balance": _sum([personal_bucket["balance"], business_bucket["balance"]]),
        "total_payment": _sum([personal_bucket["payment"], business_bucket["payment"]]),
    }


# --------------------------------------------------------------------------- #
# Coverage
# --------------------------------------------------------------------------- #


def dscr_ratio(user_id):
    """Rent over debt service across the client's doors.

    Returns None when the client has no investment doors -- there is no
    coverage ratio for someone who owns no rentals, and rendering one as 0.00x
    would read as catastrophic rather than absent.

    Otherwise returns a dict whose `ratio` may still be None, with
    `unavailable_reason` saying which input is missing. That shape exists so the
    page can tell a rep WHY there is no figure -- "no rent recorded on 3
    properties" is an action they can take, where a blank cell is not.

    `basis` is "pitia" only when every contributing door has taxes, insurance
    and dues recorded. Where it reads "pi" the denominator is principal and
    interest alone, so the ratio is FLATTERING and the page must say so.

    No threshold is applied here; `coverage_verdict` reads this result.
    """
    book = portfolio(user_id)
    if not book or not book["doors"]:
        return None

    doors = book["doors"]

    # EXSTNGIMPL-303 review. Both halves must cover the SAME doors. Summing
    # rent over the doors that have it while summing PITIA over the doors that
    # have that counts a door's cost without its income: two doors at $2,000
    # rent and $1,400 PITIA, one with no rent on file, read 0.71x and
    # -$800/mo. Neither figure describes anything the client owns.
    #
    # A door missing either half is left out of both and counted in
    # doors_excluded, so the page can say which doors the ratio covers.
    countable = [
        d
        for d in doors
        if d["monthly_rent"] is not None and d["debt_service"] is not None
    ]
    gross_rent = _sum(d["monthly_rent"] for d in countable) if countable else None
    debt_service = _sum(d["debt_service"] for d in countable) if countable else None
    bases = {d["debt_service_basis"] for d in countable if d["debt_service_basis"]}
    basis = "pitia" if bases == {"pitia"} else ("pi" if bases else None)

    result = {
        "ratio": None,
        "basis": basis,
        "gross_rent": gross_rent,
        "debt_service": debt_service,
        "door_count": len(doors),
        # How many doors the ratio actually covers, and how many it could not.
        "doors_counted": len(countable),
        "doors_excluded": len(doors) - len(countable),
        "doors_missing_rent": len(book["doors_missing_rent"]),
        "doors_missing_payment": len(book["doors_missing_payment"]),
        "doors_missing_escrow": len(book["doors_missing_escrow"]),
        "unavailable_reason": None,
    }

    if not countable:
        result["unavailable_reason"] = (
            "No door has both a rent and a monthly payment recorded, so there "
            "is nothing to measure coverage over."
        )
        return result

    if gross_rent is None:
        result["unavailable_reason"] = (
            "No rent recorded. Rent is entered from the lease or Form 1007 "
            "rent schedule."
        )
        return result

    if debt_service is None:
        result["unavailable_reason"] = (
            "No monthly payment recorded against any property."
        )
        return result

    if debt_service <= ZERO:
        # Free-and-clear doors. Real, and not a divide-by-zero to paper over:
        # coverage is undefined rather than infinite, and a rep should read
        # that sentence rather than an "inf" glyph.
        result["unavailable_reason"] = (
            "Properties are free and clear — no debt service to cover."
        )
        return result

    result["ratio"] = _quantize(gross_rent / debt_service)
    return result


def _door_ltv(book):
    """Loan balance over value across the doors, or None if any door lacks a value.

    All or nothing. Leaving an unvalued door out of the denominator while its
    loan may still be in the numerator -- or out of both -- reports a leverage
    figure for a portfolio the client does not own. A missing loan balance is
    read as no lien, the same reading `_available_equity` gives it.
    """
    if book["doors_missing_value"]:
        return None
    value = book["door_value"]
    if value is None or value <= ZERO:
        return None
    return _quantize((book["door_loan_balance"] or ZERO) / value, "0.0001")


def gaps_note(missing_rent, missing_payment, doors):
    """What is actually missing, in the words every surface prints.

    EXSTNGIMPL-303 review, fourth round. Three places said "Rent is missing
    on N of M doors" from a rent-only count, so a door excluded for want of a
    PAYMENT read as "0 of 2". Written once here and read everywhere, so they
    cannot drift apart again.
    """
    rent = missing_rent or 0
    payment = missing_payment or 0
    if rent and payment:
        return (
            f"Rent is missing on {rent} and a payment on {payment} " f"of {doors} doors"
        )
    if rent:
        return f"Rent is missing on {rent} of {doors} doors"
    if payment:
        return f"A payment is missing on {payment} of {doors} doors"
    return f"Some of the {doors} doors cannot be rated"


def coverage_verdict(coverage, book):
    """Whether the doors qualify for DSCR financing, and by which route.

    jane's rule (comment 17308): coverage of at least 1.0x, or no ratio at all
    when leverage is at most 70% LTV. Returns None when there are no doors,
    otherwise a dict whose `status` is one of

        qualifies    rent covers PITIA at >= 1.0x; cash-out to the 80% cap.
        provisional  >= 1.0x, but on P&I alone. PITIA can only lower it, so
                     this is a pass that escrow figures may take back.
        no_ratio     coverage is short or not computed, but the doors sit at
                     or under 70% LTV; cash-out is capped at 70%.
        declined     coverage is short AND leverage is over 70%.
        unknown      coverage is not a pass and leverage cannot be computed,
                     so neither route can be confirmed or ruled out.

    A P&I ratio under 1.0x is a real miss, not a provisional one: adding
    taxes, insurance and dues to the denominator can only push it lower.

    Both inputs are TODAY's: current payments and current balances. The loan a
    lender actually underwrites carries a new payment, which the 288 projection
    owns. `basis_note` says so on every verdict rather than leaving a rep to
    remember it.
    """
    if not coverage or not book or not book["doors"]:
        return None

    ratio = coverage["ratio"]
    ltv = _door_ltv(book)

    # EXSTNGIMPL-303 review, second round. The ratio covers only the doors
    # that have both rent and a payment, so on a file with a door missing
    # rent it is a real ratio over PART of the portfolio -- not a verdict on
    # the portfolio. Reading it as one let two doors at $1,400 PITIA, one
    # without rent, qualify at the 80% cap on a single door's rent, while the
    # loan that route sizes priced at 0.40x across both.
    #
    # So a partial ratio decides nothing. It cannot pass a file and it cannot
    # fail one: a door we have no rent for is not a door earning nothing.
    # Only the no-ratio route stays open, because that one is judged on
    # leverage alone. This is the all-or-nothing rule _door_ltv already
    # applies to missing values.
    #
    # Letting partial coverage qualify would be a lending-rule change and
    # needs jane or George to sign it off first.
    measured = ratio is not None and not coverage.get("doors_excluded")
    covers = measured and ratio >= MIN_COVERAGE
    short = measured and ratio < MIN_COVERAGE

    if covers and coverage["basis"] == "pitia":
        status, cap = "qualifies", MAX_LTV
    elif covers:
        status, cap = "provisional", MAX_LTV
    elif ltv is not None and ltv <= NO_RATIO_MAX_LTV:
        status, cap = "no_ratio", NO_RATIO_MAX_LTV
    elif short and ltv is not None:
        status, cap = "declined", None
    else:
        # Coverage we could not measure is not coverage that failed.
        status, cap = "unknown", None

    # "Unknown" now has two causes and the card has to say which: leverage we
    # cannot compute, or coverage we cannot measure because a door has no rent.
    # Saying "leverage cannot be computed" to a rep whose file shows an LTV
    # sends them looking for the wrong missing field.
    unknown_reason = None
    if status == "unknown":
        unknown_reason = "leverage" if ltv is None else "coverage"

    return {
        "status": status,
        "ratio": ratio,
        "ltv": ltv,
        "min_coverage": MIN_COVERAGE,
        "no_ratio_max_ltv": NO_RATIO_MAX_LTV,
        "max_ltv": cap,
        # What the doors could release at the route's cap. None when no route
        # is open, so a declined file never shows a cash figure.
        "door_cash_out": (
            _sum(_equity_at(d["entry"], cap) for d in book["doors"])
            if cap is not None
            else None
        ),
        "doors_missing_value": len(book["doors_missing_value"]),
        "unknown_reason": unknown_reason,
        "door_count": len(book["doors"]),
        "doors_unrated": coverage.get("doors_excluded"),
        # EXSTNGIMPL-303 review, third round: doors_excluded also counts doors
        # with no PAYMENT, so copy about missing rent overcounted. Vendor rows
        # always carry a payment (0 when free and clear), so it only bit rows
        # a rep typed in -- but the sentence should say what it means.
        "doors_missing_rent": coverage.get("doors_missing_rent"),
        "doors_missing_payment": coverage.get("doors_missing_payment"),
        "gaps_note": gaps_note(
            coverage.get("doors_missing_rent"),
            coverage.get("doors_missing_payment"),
            len(book["doors"]),
        ),
        "basis_note": "Against today's payments and balances, not the new loan.",
    }


def dashboard_context(
    user_id, monthly_non_mortgage_payment=None, total_non_mortgage_payment=None
):
    """Everything the DSCR dashboard renders, in one call.

    One function so the view does not decide the order things are computed in,
    and so a template never triggers a query it did not mean to.
    """
    book = portfolio(user_id)
    debts = debt_split(user_id)
    coverage = dscr_ratio(user_id)
    verdict = coverage_verdict(coverage, book)

    # Imported here: dscr_projection builds on this module.
    from sales_app import dscr_projection

    return {
        "portfolio": book,
        "debts": debts,
        "coverage": coverage,
        "verdict": verdict,
        # total_non_mortgage_payment: calculatedData.totalNonMortgagePayment,
        # every debt payment today (the debt rule).
        "projection": dscr_projection.for_user(
            user_id,
            book,
            debts,
            coverage,
            verdict,
            total_non_mortgage_payment=total_non_mortgage_payment,
        ),
        "summary": portfolio_summary(
            user_id, monthly_non_mortgage_payment=monthly_non_mortgage_payment
        ),
    }


def portfolio_summary(user_id, monthly_non_mortgage_payment=None):
    """Doors, gross rent and retained cash flow, or None.

    The figures `dscr_email` has always sent, now computed from this module's
    single definition of a door. None still means "no investment doors on
    file", which the email must render as silence rather than as zero.
    """
    book = portfolio(user_id)
    if not book or not book["doors"]:
        return None

    doors = book["doors"]
    gross_rent = book["gross_rent"] or ZERO
    mortgage_payments = _sum(d["open_loan_payment"] for d in doors) or ZERO
    net_of_mortgages = gross_rent - mortgage_payments
    consumer = _dec(monthly_non_mortgage_payment) or ZERO

    return {
        "doors": len(doors),
        "gross_rent": gross_rent,
        "mortgage_payments": mortgage_payments,
        # What the doors clear before consumer and business debt.
        "net_of_mortgages": net_of_mortgages,
        # What the client keeps today. Can be negative -- a portfolio whose
        # debt service exceeds its rent is exactly the client this product is
        # for, and hiding it would be the EXSTNGIMPL-325 4b mistake again.
        "retained": net_of_mortgages - consumer,
        "consumer_debt_payment": consumer,
    }


# --------------------------------------------------------------------------- #
# The client record (EXSTNGIMPL-303)
#
# The portal's client record is built around one owner-occupied property and a
# consumer debt picture. A DSCR file is underwritten on the doors' cash flow
# and on the entity, so a rep opening a DSCR client currently has to rebuild
# the deal off-page.
#
# This is the figure half of that: the "DSCR · this file" block, the portfolio
# table, and the before/after columns. The entity block, lease columns,
# scenarios and the eligibility matrix need fields nothing in the schema
# records yet (EIN, guarantee %, investor years, reserves, lease dates,
# prepayment options, investor rate adjustment) and are deliberately absent
# rather than stubbed with zeros.
#
# Every figure is derived from portfolio(), which is also what the DSCR
# dashboard reads, so the two pages cannot quote different numbers for one
# client.
# --------------------------------------------------------------------------- #

# What a primary residence can be refinanced with instead. The specific
# program (VA vs conventional vs FHA) is the "second track" comparison, which
# needs county loan limits and the existing lien's type -- so the record names
# the track without claiming to have priced it.
PRIMARY_ALTERNATE_PATH = "cash-out refinance"


def _add_or_none(a, b):
    """Sum two figures, or None if either is missing.

    Not `(a or 0) + (b or 0)`: a missing half would make the total read as the
    other half alone, which on a mortgage panel is a smaller debt than the
    client has.
    """
    if a is None or b is None:
        return None
    return a + b


def _ltv(balance, value):
    if balance is None or not value:
        return None
    return _quantize(balance / value * 100, "1")


def _dscr(rent, debt_service):
    """Rent over PITIA. None unless both halves are real.

    A door with no recorded rent is not a 0.00x door -- it is a door we have
    no rent for, and the record says so. Dividing by a zero or missing debt
    service is the same kind of claim in the other direction.
    """
    if rent is None or not debt_service:
        return None
    return _quantize(rent / debt_service, "0.01")


def _split_address(address):
    """("118 Maple Ave", "Saint Cloud, FL 34769").

    The vendor stores the two halves newline-separated, which is what the
    table's bold street and grey locality line are. A row that does not split
    keeps the whole string as the street, so nothing is lost on an address
    shaped differently from the rest.
    """
    if not address:
        return "", ""
    street, _, locality = address.partition("\n")
    return street.strip(), locality.strip()


def _door_row(row):
    """One property as the portfolio table shows it."""
    pitia = row["debt_service"]
    dscr_value = _dscr(row["monthly_rent"], pitia)
    street, locality = _split_address(row["address"])
    return {
        "address": row["address"],
        "street": street,
        "locality": locality,
        "property_type": row.get("property_type"),
        "is_primary": row["is_primary"],
        "value": row["estimated_value"],
        "lien": row["open_loan_balance"],
        "equity": row["estimated_equity"],
        "ltv": _ltv(row["open_loan_balance"], row["estimated_value"]),
        "rent": row["monthly_rent"],
        "pitia": pitia,
        # Named so the template can mark a row whose PITIA is really only P&I
        # rather than letting it read as a full-escrow figure.
        "pitia_basis": row["debt_service_basis"],
        "dscr": dscr_value,
        # EXSTNGIMPL-303 review, second round: the figure was always rendered
        # green, so a 0.80x door read as a pass next to copy saying it is
        # below the line. Same check the scenarios use.
        "below_floor": dscr_value is not None and dscr_value < MIN_COVERAGE,
    }


def client_record_context(
    user_id, financial_data=None, *, state=None, zip_code=None, has_va_lien=False
):
    """The DSCR figures the portal's client record shows.

    None throughout where a figure is not knowable, never zero: the record is
    read by a rep on a call, and "we have no rent for this door" and "this door
    earns nothing" are different sentences.
    """
    book = portfolio(user_id)
    if not book:
        return {"has_portfolio": False}

    doors = book["doors"]
    door_rows = [_door_row(r) for r in doors]
    primary_rows = [_door_row(r) for r in book["all"] if r["is_primary"]]

    # EXSTNGIMPL-303 review: one blended DSCR per page. This used to compute
    # its own, all-or-nothing over every door, while the Benefits panel and
    # the Eligibility card read dscr_ratio(), which covers the doors it can
    # measure. One client, one page, two figures -- "--" in one panel and
    # 2.86x in another. Both now read the same derivation.
    ratio = dscr_ratio(user_id) or {}
    gross_rent = ratio.get("gross_rent")
    portfolio_pitia = ratio.get("debt_service")
    blended = ratio.get("ratio")

    cashflow = (
        None
        if gross_rent is None or portfolio_pitia is None
        else gross_rent - portfolio_pitia
    )
    # Two different counts, and the page needs both: how many doors the client
    # has, and how many the coverage figures could be measured over. The alert
    # reads "covers 1 of 2 doors", which needs them kept apart.
    door_count = book["door_count"]
    # Per door over the doors the figures actually cover, not every door on
    # file: dividing a two-door cash flow by three doors understates each one.
    counted = ratio.get("doors_counted") or 0

    primary = book["primary"]
    eligible = primary is None

    # The Financial Details panel's two mortgage rows. EXSTNGIMPL-313 pulled
    # the investment row because the only split available then was
    # mortgageHighestBalance -- the MAX over the same tradelines the primary
    # row SUMs, so one mortgage printed twice. split_mortgage_by_use groups by
    # property instead, which is the per-property source that comment asked
    # for, so the row can come back saying what it claims to say.
    primary_debt, rental_debt = split_mortgage_by_use(financial_data or {}, book)

    # The panel's own "Total Mortgage" is the credit report's real-estate
    # total, which for a portfolio client is short by most of the portfolio:
    # 283262 reads $291,687 against $972,000 actually owed across five
    # properties. So the DSCR panel totals the two rows it shows rather than
    # printing a third figure that contradicts them.
    mortgage_total = {
        "balance": _add_or_none(primary_debt["balance"], rental_debt["balance"]),
        "payment": _add_or_none(primary_debt["payment"], rental_debt["payment"]),
    }

    return {
        "has_portfolio": True,
        "mortgage_primary": primary_debt,
        "mortgage_investment": rental_debt,
        "mortgage_total": mortgage_total,
        # The file's own property. A DSCR loan cannot sit on an owner-occupied
        # home, so for most clients this says no and the reason matters more
        # than the verdict.
        "occupancy": (
            "Primary residence · owner-occupied" if primary else "Investment"
        ),
        "eligible": eligible,
        "eligibility_reason": None if eligible else "owner-occupied",
        "doors": door_count,
        "portfolio_value": book["door_value"],
        "portfolio_rent": gross_rent,
        "portfolio_pitia": portfolio_pitia,
        "cashflow_monthly": cashflow,
        "cashflow_yearly": None if cashflow is None else cashflow * 12,
        "cashflow_per_door_monthly": (
            None if cashflow is None or not counted else _quantize(cashflow / counted)
        ),
        "cashflow_per_door_yearly": (
            None
            if cashflow is None or not counted
            else _quantize(cashflow / counted * 12)
        ),
        "blended_dscr": blended,
        # What the ratio covers, so the table can say which doors it describes.
        "doors_counted": ratio.get("doors_counted"),
        "doors_excluded": ratio.get("doors_excluded"),
        "coverage_unavailable_reason": ratio.get("unavailable_reason"),
        "rows": door_rows,
        "eligible_total": {
            # EXSTNGIMPL-303 review, second round. This row summed every door
            # while labelling itself with doors_counted, so a two-door file
            # with one door missing rent read "1 door" above value, lien and
            # equity covering both. The label now counts what the row sums;
            # `doors_rated` says how many the ratio beside it covers, which
            # the template shows when the two differ.
            "doors": len(door_rows),
            "doors_rated": ratio.get("doors_counted"),
            "value": book["door_value"],
            "lien": book["door_loan_balance"],
            "equity": book["door_equity"],
            "ltv": _ltv(book["door_loan_balance"], book["door_value"]),
            "rent": gross_rent,
            "pitia": portfolio_pitia,
            "dscr": blended,
            "below_floor": blended is not None and blended < MIN_COVERAGE,
        },
        # Listed apart from the doors, with why, so nobody reads the DSCR
        # figures above as covering the whole of what the client owns.
        "not_eligible": [
            dict(
                r,
                reason="primary residence, held personally",
                alternate=PRIMARY_ALTERNATE_PATH,
            )
            for r in primary_rows
        ],
        # The primary's own deal, priced. None when there is no primary or no
        # value for it.
        "second_track": second_track_context(
            primary_rows[0] if primary_rows else None,
            state=state,
            zip_code=zip_code,
            has_va_lien=has_va_lien,
        ),
        # Gaps the table should mark rather than silently absorb.
        "doors_missing_rent": len(book["doors_missing_rent"]),
        "doors_missing_payment": len(book["doors_missing_payment"]),
        "doors_missing_escrow": len(book["doors_missing_escrow"]),
    }


def benefits_overview(projection, coverage, verdict=None):
    """The client record's three columns: now, with GoodLoan, and the change.

    The GoodLoan column is the max-LTV cash-out route, which is the one the
    projection recommends and the one the scenarios table marks. The other two
    routes stay on the dashboard; repeating all three here would make the
    panel a scenario table without the constraint column that explains it.

    Returns None when the projection could not be priced -- a panel of em
    dashes tells the rep nothing the dashboard's own reason does not say
    better.

    Every "difference" figure is gated on being an improvement. payment_change
    is the client's payment TODAY less their payment after, so it goes
    negative whenever the new loan is larger -- which for a cash-out is most
    of the time. 283262 is -$2,385. Printing that under "Payment Reduction"
    states the opposite of what happened; the same mistake EXSTNGIMPL-325 4b
    fixed on the letters.
    """
    if not projection or not projection.get("available"):
        return None

    current = projection.get("current") or {}
    plan = projection.get("max_cash") or {}
    cleared = plan.get("cleared") or {}

    # Review catch: max_cash is sized on the LTV cap alone, so it can price
    # under the coverage floor. The scenario table already refuses to
    # recommend such a structure; this column must not present it as "the
    # GoodLoan plan" either.
    min_coverage = _dec((verdict or {}).get("min_coverage"))
    plan_coverage = _dec(plan.get("coverage"))
    below_floor = (
        plan_coverage is not None
        and min_coverage is not None
        and plan_coverage < min_coverage
    )

    cash_out = _dec(plan.get("cash_available"))
    cleared_balance = _dec(cleared.get("balance"))
    payment_change = _dec(plan.get("payment_change"))

    return {
        "current": {
            "dscr": (coverage or {}).get("ratio"),
            "monthly_payments": _dec(current.get("total_payment")),
            "cash_available": _dec(current.get("cash_available")) or ZERO,
            "cash_flow": _dec(current.get("cash_flow")),
        },
        "below_floor": below_floor,
        "min_coverage": min_coverage,
        # EXSTNGIMPL-303 review, third round. "Blended DSCR Now" is a partial
        # ratio whenever a door has no rent, and the panel has to say so --
        # the review's rule is that such a figure is shown with the count or
        # not at all. Cash flow takes the "not at all" half (the projection
        # returns None); the ratio takes this one, so the page does not show
        # one number as if it covered everything and another beside it that
        # does not.
        "doors_rated": (coverage or {}).get("doors_counted"),
        "doors_unrated": (coverage or {}).get("doors_excluded"),
        "door_count": (coverage or {}).get("door_count"),
        "goodloan": {
            "dscr": plan_coverage,
            "monthly_payments": _dec(plan.get("total_payment")),
            "cash_out": cash_out,
            "cash_flow": _dec(plan.get("cash_flow")),
            # The two halves of the cash-flow figure above, which the record
            # shows under it as "Rent X - PITIA Y" so the rep can see where a
            # thin number came from without opening the dashboard.
            "rent": _dec(projection.get("gross_rent")),
            "pitia": _dec(plan.get("door_service")),
            # The terms the column is priced on, so the DSCR beside it is not
            # a number without a structure.
            "ltv_pct": (
                None
                if projection.get("ltv_cap") is None
                else _quantize(_dec(projection["ltv_cap"]) * 100, "1")
            ),
            "rate_pct": projection.get("rate_pct"),
            "term_months": projection.get("term_months"),
        },
        "difference": {
            "cash_unlocked": cash_out,
            # None, not a negative: see the docstring.
            "payment_reduction": (
                payment_change
                if payment_change is not None and payment_change > 0
                else None
            ),
            "payment_increase": (
                -payment_change
                if payment_change is not None and payment_change < 0
                else None
            ),
            "consumer_debt_cleared": cleared_balance,
            "left_after_payoff": _add_or_none(
                _dec(plan.get("cash_at_closing")),
                None if cleared_balance is None else -cleared_balance,
            ),
        },
    }


# --------------------------------------------------------------------------- #
# The second track (EXSTNGIMPL-303)
#
# A DSCR client's primary residence cannot sit on a DSCR loan, so its equity is
# a separate deal. This prices the three cash-out programs it CAN take, so the
# rep can see what the page's DSCR figures are not covering.
#
# Max loan is the lower of the LTV cap and the county loan limit. Cash out is
# whatever that clears above the existing lien.
# --------------------------------------------------------------------------- #

# Cash-out LTV caps. VA is the only one that reaches 100%; conventional and FHA
# cash-out are both capped at 80% on an owner-occupied 1-unit.
VA_CASH_OUT_LTV = Decimal("1.00")
CONVENTIONAL_CASH_OUT_LTV = Decimal("0.80")
FHA_CASH_OUT_LTV = Decimal("0.80")


def _program_row(
    name, note, ltv, value, lien, limit, limit_note, eligible, advice=None
):
    """One program's sizing, or Nones where an input is missing.

    Max loan is the LTV cap and the county limit, whichever binds. A missing
    limit means "we could not look it up", not "no limit" -- only VA has no
    limit, and that is passed explicitly.
    """
    max_loan = None
    if value is not None:
        by_ltv = _quantize(value * ltv)
        max_loan = by_ltv if limit is None else min(by_ltv, _dec(limit))
    cash_out = None
    if max_loan is not None and lien is not None:
        # Never negative: a lien above the cap releases nothing, it does not
        # owe the client money.
        cash_out = max(max_loan - lien, ZERO)
    return {
        "program": name,
        "note": note,
        "max_ltv_pct": _quantize(ltv * 100, "1"),
        "max_loan": max_loan,
        "limit": _dec(limit) if limit is not None else None,
        "limit_note": limit_note,
        "cash_out": cash_out,
        "eligible": eligible,
        "advice": advice,
    }


def second_track_context(primary, *, state=None, zip_code=None, has_va_lien=False):
    """The cash-out programs the primary residence can take.

    `primary` is the row client_record_context built for it. None, or a row
    with no value, gives None -- there is nothing to price.

    County limits come from the HUD/GSE tables by state and ZIP. They come back
    None for a client whose ZIP we do not hold (283262's is "2"), and the rows
    then show the LTV cap alone with the limit column marked unavailable,
    rather than implying no limit applies.
    """
    if not primary:
        return None
    value = primary.get("value")
    lien = primary.get("lien")
    if value is None:
        return None

    from sales_app.utils.hud_fha_limits import (
        lookup_conventional_loan_limit,
        lookup_fha_loan_limit,
    )

    fha_limit = lookup_fha_loan_limit(state, zip_code)
    conventional_limit = lookup_conventional_loan_limit(state, zip_code)

    rows = [
        # Only offered when the existing lien IS a VA loan -- that is what
        # va_loan_date records. Entitlement status (full vs partial) is not
        # held anywhere, so the row states the lien and not the entitlement.
        _program_row(
            "VA cash-out",
            "Existing lien is already a VA loan",
            VA_CASH_OUT_LTV,
            value,
            lien,
            None,
            "No county limit",
            eligible=has_va_lien,
        ),
        _program_row(
            "Conventional cash-out",
            "1-unit primary, owner-occupied",
            CONVENTIONAL_CASH_OUT_LTV,
            value,
            lien,
            conventional_limit,
            "Conforming, 1-unit",
            eligible=True,
        ),
        _program_row(
            "FHA cash-out",
            "Adds monthly MIP for the life of the loan",
            FHA_CASH_OUT_LTV,
            value,
            lien,
            fha_limit,
            "County limit, 1-unit",
            eligible=True,
            # Not a per-client judgement: FHA's MIP runs for the life of the
            # loan at these LTVs, which is why it loses to conventional at the
            # same 80%. Fixed copy, not a calculation.
            advice="not advised",
        ),
    ]
    if not has_va_lien:
        # Dropped rather than shown ineligible: without a VA lien there is no
        # IRRRL-style streamline to compare, and an empty 100% row invites the
        # rep to quote it.
        rows = [r for r in rows if r["program"] != "VA cash-out"]

    priced = [r for r in rows if r["cash_out"] is not None and r["eligible"]]
    best = max(priced, key=lambda r: r["cash_out"])["program"] if priced else None
    return {
        "address": primary.get("street") or primary.get("address"),
        "locality": primary.get("locality"),
        "value": value,
        "lien": lien,
        "rows": rows,
        "best": best,
        "limits_unavailable": fha_limit is None and conventional_limit is None,
    }


# --------------------------------------------------------------------------- #
# DSCR scenarios (EXSTNGIMPL-303)
#
# The structures a rep can talk through on the call, priced side by side. Three
# of the rows the projection already builds; the rate-and-term row is the same
# pricing at the balance the doors already owe.
#
# "Binding constraint" is the column that makes the table worth reading: which
# ceiling stops the loan growing, and how much room the other one had.
# --------------------------------------------------------------------------- #


def _loan_supported_by_rent(gross_rent, escrow, rate, min_coverage, term_months=360):
    """The largest loan the rent services at the coverage floor.

    Inverts the annuity: the floor fixes the most PITIA the rent can carry,
    escrow is fixed, and what is left is the P&I a loan has to fit inside.

    None when any input is missing, so the constraint column says nothing
    rather than implying the DSCR had room it may not have.
    """
    if None in (gross_rent, escrow, rate, min_coverage):
        return None
    if not min_coverage or not rate:
        return None
    max_pitia = _dec(gross_rent) / _dec(min_coverage)
    max_pi = max_pitia - _dec(escrow)
    if max_pi <= 0:
        return ZERO
    monthly = _dec(rate) / 12
    return _quantize(max_pi * (1 - (1 + monthly) ** -term_months) / monthly)


def _binding_constraint(new_loan, ltv_loan, dscr_loan, cap, door_value):
    """Which ceiling stopped this loan, in the words the table prints."""
    if new_loan is None:
        return None
    cap_pct = _quantize(cap * 100, "1") if cap is not None else None

    # EXSTNGIMPL-303 review: this only ever said "LTV cap" or "Nothing binds",
    # so a loan sized past what the rent services was still labelled as held
    # back by leverage. At $9,770 rent against $1.6M of doors the 80% cap
    # lends $1.28M, which prices at 0.94x -- under the floor, and it is the
    # floor that binds, not the cap.
    #
    # Second round: the first pass read that as "the lower ceiling binds",
    # which is not the same thing. Rate & term sits below both ceilings, so
    # it was labelled "DSCR floor" on a row nothing holds back. A ceiling
    # binds only when the row's loan actually reaches it -- the same
    # within-a-dollar test the LTV branch below uses.
    at_dscr = (
        dscr_loan is not None
        and ltv_loan is not None
        and dscr_loan < ltv_loan
        and new_loan >= dscr_loan - 1
    )
    if at_dscr:
        detail = f"caps the loan at ${dscr_loan:,.0f}"
        if door_value:
            detail += f" ({_quantize(dscr_loan / door_value * 100, '1')}% LTV)"
        if new_loan > dscr_loan:
            detail += " \u2014 this structure prices below the floor"
        return {"binds": "DSCR floor", "detail": detail}

    # Within a dollar of the cap counts as at it -- the cap is the product of
    # two rounded figures, so an exact equality test misses.
    at_ltv = ltv_loan is not None and new_loan >= ltv_loan - 1
    if at_ltv:
        detail = f"binds at {cap_pct}%" if cap_pct is not None else "binds"
        if dscr_loan is not None and dscr_loan > ltv_loan:
            detail += f" — DSCR alone would support ${dscr_loan:,.0f}"
            if door_value:
                detail += f" ({_quantize(dscr_loan / door_value * 100, '1')}% LTV)"
        return {"binds": "LTV cap", "detail": detail}
    where = (
        f" at {_quantize(new_loan / door_value * 100, '1')}% LTV" if door_value else ""
    )
    return {"binds": None, "detail": f"Nothing binds{where}"}


def _priced_at(projection, new_loan):
    """One more loan amount, on the projection's own rate and escrow."""
    from sales_app import dscr_projection

    rate = projection.get("rate")
    escrow = projection.get("escrow")
    gross_rent = projection.get("gross_rent")
    if None in (rate, escrow, gross_rent, new_loan):
        return None
    pitia = dscr_projection.monthly_payment(_dec(new_loan), _dec(rate)) + _dec(escrow)
    if not pitia:
        return None
    return {
        "door_service": _quantize(pitia),
        "coverage": _quantize(_dec(gross_rent) / pitia, "0.01"),
    }


def scenarios_context(projection, verdict):
    """The scenario table: what each structure costs and what limits it.

    None when the projection could not be priced -- the dashboard's own reason
    says more than a table of em dashes.

    The design's single-door row is NOT here. Pricing one door needs its own
    lien, rent and escrow against a portfolio-level current, which is a
    different shape from the routes the projection builds, and it is the one
    row that changes no decision the others do not already cover.
    """
    if not projection or not projection.get("available") or not verdict:
        return None

    cap = _dec(projection.get("ltv_cap"))
    door_value = _dec(projection.get("door_value"))
    liens = _dec(projection.get("liens"))
    min_coverage = _dec(verdict.get("min_coverage"))
    debt = _dec((projection.get("debt_to_clear") or {}).get("balance"))
    debt_payment = _dec((projection.get("debt_to_clear") or {}).get("payment"))

    ltv_loan = _quantize(door_value * cap) if None not in (door_value, cap) else None
    dscr_loan = _loan_supported_by_rent(
        _dec(projection.get("gross_rent")),
        _dec(projection.get("escrow")),
        projection.get("rate"),
        min_coverage,
    )

    current = projection.get("current") or {}
    max_cash = projection.get("max_cash") or {}
    # The debt-payoff alternative (projection["cash_flow"] is the plan itself).
    flow = projection.get("debt_payoff") or projection.get("cash_flow") or {}

    def row(label, note, data, *, new_loan, cash_out, recommended=False):
        coverage = _dec((data or {}).get("coverage"))
        # Review catch: max_cash is sized on the LTV cap alone, so it can come
        # back under the coverage floor. A structure a lender would not write
        # is not the recommendation, whatever the cap allows.
        below_floor = (
            coverage is not None
            and min_coverage is not None
            and coverage < min_coverage
        )
        return {
            "label": label,
            "note": note,
            "new_loan": new_loan,
            "cash_out": cash_out,
            "pitia": _dec((data or {}).get("door_service")),
            "dscr": coverage,
            "below_floor": below_floor,
            # Per-property plans say what each door does; the binding
            # constraint is a single-loan idea.
            "constraint": (
                {"binds": None, "detail": data["summary"]}
                if (data or {}).get("summary")
                else _binding_constraint(new_loan, ltv_loan, dscr_loan, cap, door_value)
            ),
            "properties": (data or {}).get("properties"),
            "recommended": recommended and not below_floor,
        }

    doors = projection.get("door_count")
    rows = [
        {
            "label": "Current",
            "note": f"Leave the {doors} door{'' if doors == 1 else 's'} as they are",
            "new_loan": None,
            "cash_out": ZERO,
            "pitia": _dec(current.get("door_service")),
            "dscr": _dec(verdict.get("ratio")),
            # The Current row prints the verdict's own ratio, so it inherits the
            # verdict's caveat: partial coverage is not a pass or a fail.
            "ratio_is_partial": bool(verdict.get("doors_unrated")),
            "doors_rated": verdict.get("door_count") is not None
            and verdict.get("doors_unrated") is not None
            and verdict["door_count"] - verdict["doors_unrated"],
            "door_count": verdict.get("door_count"),
            "below_floor": (
                not verdict.get("doors_unrated")
                and _dec(verdict.get("ratio")) is not None
                and min_coverage is not None
                and _dec(verdict["ratio"]) < min_coverage
            ),
            "constraint": (
                {
                    "binds": None,
                    "detail": f"Consumer layer keeps costing ${debt_payment:,.0f}/mo",
                }
                if debt_payment
                else None
            ),
            "recommended": False,
        }
    ]

    # What the rate alone costs, before any cash is taken: the projection's
    # own lowest-payment plan when it has one (per-property pricing).
    rate_term = projection.get("rate_term")
    if rate_term:
        rows.append(
            row(
                "Rate & term",
                "Lowest payment, no cash out",
                rate_term,
                new_loan=_dec(rate_term.get("new_loan")),
                cash_out=_dec(rate_term.get("cash_available")),
            )
        )
    elif liens is not None:
        rows.append(
            row(
                "Rate & term",
                f"Refinance the ${liens:,.0f}, no cash out",
                _priced_at(projection, liens),
                new_loan=liens,
                cash_out=ZERO,
            )
        )

    rows.append(
        row(
            "Cash-out · the plan",
            "Each door its own loan, the best combination",
            max_cash,
            new_loan=_dec(max_cash.get("new_loan")),
            cash_out=_dec(max_cash.get("cash_available")),
            recommended=True,
        )
    )

    # Only a row when there IS debt to clear; otherwise it is the rate-and-term
    # row under another name, because that is exactly how flow_loan is sized.
    if debt:
        rows.append(
            row(
                "Cash-out · debt payoff only",
                f"Sized to clear the ${debt:,.0f}",
                flow,
                new_loan=_dec(flow.get("new_loan")),
                cash_out=_dec(flow.get("cash_available")),
            )
        )

    cleared = _dec((max_cash.get("cleared") or {}).get("balance"))
    return {
        "cap_pct": _quantize(cap * 100, "1") if cap is not None else None,
        "min_coverage": min_coverage,
        "rate_pct": projection.get("rate_pct"),
        "rate_note": projection.get("rate_note"),
        "term_years": (projection.get("term_months") or 0) // 12,
        "rows": rows,
        "cleared": cleared,
        "left_after_payoff": _add_or_none(
            _dec(max_cash.get("cash_at_closing")),
            None if cleared is None else -cleared,
        ),
        "payment_now": _dec(current.get("total_payment")),
        "payment_new": _dec(max_cash.get("total_payment")),
    }


# --------------------------------------------------------------------------- #
# Eligibility and pricing (EXSTNGIMPL-303)
#
# What the file clears and on what terms. Every figure here is a rule the code
# already enforces -- coverage_verdict's routes, MIN_COVERAGE, MAX_LTV,
# NO_RATIO_MAX_LTV -- stated back to the rep rather than a second copy of them.
#
# The record mock also shows a DSCR tier band ("Top band (>=1.25x)"), reserves
# verified, and prepayment-penalty pricing. None of those exist: the coverage
# rule is binary at MIN_COVERAGE rather than banded, and nothing in the schema
# records reserves or prepayment terms. They are left out rather than invented,
# because a number a rep quotes on a call has to come from somewhere.
# --------------------------------------------------------------------------- #

# How each route reads on the page, in the rule's own terms.
_ROUTE_COPY = {
    "qualifies": (
        "Qualifies",
        "Rent covers PITIA at the floor, so cash-out " "runs to the {cap}% cap.",
    ),
    "provisional": (
        "Provisional",
        "Clears the floor on P&I alone. Escrow "
        "figures can only lower it, so this is a "
        "pass that may be taken back.",
    ),
    "no_ratio": (
        "No-ratio route",
        "Coverage is short or not computed, but "
        "leverage is at or under {cap}%, which is "
        "its own route.",
    ),
    "declined": (
        "No route open",
        "Coverage is short and leverage is over "
        "{no_ratio}%, so neither route is open.",
    ),
    "unknown": (
        "Unknown",
        "Leverage cannot be computed, so neither route can "
        "be confirmed or ruled out.",
    ),
}

#: `unknown` has two causes. Keyed by verdict["unknown_reason"].
_UNKNOWN_COPY = {
    "leverage": _ROUTE_COPY["unknown"][1],
    "coverage": (
        "{gaps}, so coverage cannot be measured, and leverage is over "
        "{no_ratio}%. A door we cannot rate is not a door earning nothing."
    ),
}


def eligibility_context(verdict, projection=None, fico=None):
    """The eligibility and pricing card.

    None without a verdict -- there are no doors to rule on.
    """
    if not verdict:
        return None

    status = verdict.get("status")
    cap = _dec(verdict.get("max_ltv"))
    no_ratio = _dec(verdict.get("no_ratio_max_ltv"))
    pct = lambda v: _quantize(v * 100, "1") if v is not None else None

    title, detail = _ROUTE_COPY.get(status, _ROUTE_COPY["unknown"])
    if status == "unknown":
        detail = _UNKNOWN_COPY.get(
            verdict.get("unknown_reason"), _ROUTE_COPY["unknown"][1]
        )
    unrated = verdict.get("doors_unrated")
    detail = detail.format(
        cap=pct(cap),
        no_ratio=pct(no_ratio),
        unrated=unrated,
        missing_rent=verdict.get("doors_missing_rent"),
        # Derived when the verdict does not carry it, so a verdict dict built
        # anywhere else cannot render the sentence as "None, so coverage...".
        gaps=verdict.get("gaps_note")
        or gaps_note(
            verdict.get("doors_missing_rent"),
            verdict.get("doors_missing_payment"),
            verdict.get("door_count"),
        ),
        doors=verdict.get("door_count"),
    )

    return {
        "ratio": verdict.get("ratio"),
        "min_coverage": _dec(verdict.get("min_coverage")),
        "route": status,
        "route_title": title,
        "route_detail": detail,
        # Today's leverage against the cap this route allows.
        "ltv_now_pct": pct(_dec(verdict.get("ltv"))),
        "ltv_max_pct": pct(cap),
        "no_ratio_pct": pct(no_ratio),
        "fico": fico,
        # dscr_pricing (2026-10-21): no FICO on file prices at 640 and is
        # flagged; a FICO under the DSCR rate sheets' floor is not priced and
        # the projection's reason says so. rate_note says what pricing did.
        "fico_missing_assumed_640": bool(
            (projection or {}).get("fico_missing_assumed_640")
        ),
        "rate_pct": (projection or {}).get("rate_pct"),
        "rate_note": (projection or {}).get("rate_note"),
        "basis_note": verdict.get("basis_note"),
        # The sub-floor path, which is a real rule: short coverage at or under
        # NO_RATIO_MAX_LTV still finances, capped there.
        "below_floor": (
            verdict.get("ratio") is not None
            and _dec(verdict.get("min_coverage")) is not None
            and _dec(verdict["ratio"]) < _dec(verdict["min_coverage"])
        ),
        # EXSTNGIMPL-303 review, third round: 1.43x over one of two doors
        # rendered green beside copy saying coverage cannot be measured. It is
        # not a pass, so it does not get the pass colour, and the card says
        # what it covers.
        "ratio_is_partial": bool(verdict.get("doors_unrated")),
        "doors_unrated": verdict.get("doors_unrated"),
        # Counted here, not in the template: Django's |add: is
        # int(value) + int(arg) and cannot subtract.
        "doors_rated": (
            verdict["door_count"] - verdict["doors_unrated"]
            if verdict.get("door_count") is not None
            and verdict.get("doors_unrated") is not None
            else None
        ),
        "doors_missing_rent": verdict.get("doors_missing_rent"),
        "gaps_note": verdict.get("gaps_note"),
        "door_count": verdict.get("door_count"),
    }
