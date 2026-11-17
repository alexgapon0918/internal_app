"""What a DSCR recapitalisation would do to the portfolio (EXSTNGIMPL-299 / 288).

`sales_app.dscr` describes the portfolio as it stands. This module projects it:
each investment door priced as ITS OWN loan (dscr_pricing.door_options: DSCR
at 5-point LTV steps, hard money where no DSCR lender takes it, or kept as
is), and the best combination chosen by one objective (dscr_pricing.objective;
product owner, 2026-10-21). The hero, the "Fully Unlocked" tabs, the Existing
Plan / Benefits / GoodLoan comparison, the portal panels and the DSCR book
(book_terms) all render this one model (Zaur, EXSTNGIMPL-299 comment 17302:
"Build it once, then render it").

THREE PLANS, BECAUSE THE CLIENT HAS TO CHOOSE
---------------------------------------------

jane's email copy puts the question to the client directly: "What's more
important, the cash flow you keep every month or the number of doors you own?"

    max_cash    the plan: the requested cash at the lowest payment, or the
                most cash with none requested, cash flow kept >= 0.
    debt_payoff enough cash to clear the consumer debt, lowest payment.
    rate_term   no cash out, lowest payment.

Every surface prints the plan -- dashboard, client page, both books, the
portal (parity check, 2026-10-22). projection["cash_flow"] is the same plan
under the name the templates use; the other two appear only as labelled
alternatives in the portal's scenario table.

THE RULES, AND WHO AGREED THEM
------------------------------

Zaur accepted the sizing rules for the internal page on EXSTNGIMPL-299
(2026-10-08); Salvador set the purchase, capacity and tax rules there after.
They are also listed on the page:

* Rates, loans, payments and closing costs: dscr_pricing (DSCR base rate +
  average DSCR rate-sheet LLPA per door, no state adjustment, the sheets' FICO
  floor, a missing FICO priced at 640 and flagged; hard money off base_rates'
  hard_money row; 4% closing costs). 30-year DSCR term.
* Debt cleared: every included non-lien debt (personal and business), highest
  rate first while the cash lasts. Real-estate liens on the soft pull
  (mortgage, second mortgage, HELOC) are never cleared: the rentals' loans are
  refinanced through the doors' liens, and the home's loan stays.
* Taxes, insurance and HOA carry over unchanged. They are added to the new
  payment only where the current figure has them, so current and proposed are
  always on the same basis.
* Purchases: 15% down, "the minimum for purchases" (Salvador). That drives
  buying power and Ten More Doors. Cash-out is still capped at 80% LTV; the two
  are different products and need not match.
* Financing capacity: available equity on ALL real estate at 80% LTV, the
  primary home included, as 15% down: equity / 0.15 (Salvador's "x 6.66",
  2026-10-09, restated 2026-10-19 after a doors-only detour). The home's
  equity is reachable, just not through a DSCR loan, so the page calls it
  "financing", not "DSCR financing" -- the client book's reasoning too.
  Shown as the exact figure. Not the same number as buying power, which
  spends the cash at closing; this one spends the equity.
* Tax deduction, annual, before and after (Salvador):
    personal  mortgage interest on the HOME's loan, up to $750,000 of
              principal, plus property taxes on the primary;
    business  100% of interest: the door loans, the business debts, and
              after, the new loan.
  Both real-estate figures come from the property rows through
  dscr.split_mortgage_by_use, never from soft-pull mortgage rows, which list
  the rentals beside the home and would count them twice. Cards, personal
  loans and autos deduct nothing until the new loan clears them. Interest is
  balance x rate, a first-year figure. Property rows carry no rate, so the
  home's and the doors' loans are estimated at 7% (Salvador's default), as is
  any other rate nobody recorded; the page says how many were. This is a
  deduction, not tax saved; it is labelled that way.

Closing costs: dscr_pricing.DSCR_CLOSING_COST_SHARE of the new loan, paid from
the proceeds, so every cash figure is net of them -- the same constant the book
uses.

ABSENT IS NOT ZERO, AGAIN
-------------------------

`sales_app.dscr` set the rule and it holds here: a door without a value makes
the loan unsizeable and the projection says so rather than leaving that door
out. No rent means no cash-flow figure, not a cash flow computed against $0.
"""

import logging
from decimal import ROUND_FLOOR, Decimal

from sales_app import dscr, dscr_pricing
from sales_app.client_types import LEVEL_DSCR
from sales_app.models import SoftPullEntry

logger = logging.getLogger(__name__)

ZERO = Decimal("0")
TERM_MONTHS = dscr_pricing.DSCR_TERM_MONTHS

# Real-estate liens as the credit report lists them. On a DSCR client's report
# these are the home loan AND the rental mortgages, flat, with nothing saying
# which is which -- and personal/business ownership does not say it either.
# The property rows are the authority on real-estate debt (see
# dscr.split_mortgage_by_use), so soft-pull rows in these categories are never
# cleared and never counted for interest: the rentals are refinanced through
# the doors' liens, and the home's loan comes from the primary property row.
REAL_ESTATE_LIEN_CATEGORIES = (
    SoftPullEntry.Category.MORTGAGE,
    SoftPullEntry.Category.SECOND_MORTGAGE,
    SoftPullEntry.Category.HELOC,
)

# Salvador: 15% is the minimum down payment on a purchase. Buying power,
# Ten More Doors and financing capacity all use it.
DOWN_PAYMENT = dscr.PURCHASE_DOWN_PAYMENT
EXPANSION_TARGET_DOORS = 10

# Mortgage interest on a personal residence deducts on up to this much
# principal.
MORTGAGE_INTEREST_PRINCIPAL_CAP = Decimal("750000")

# Salvador's default for a rate nobody recorded. Door loans never carry one:
# PropertyEntry stores a balance and a payment, not a rate.
ESTIMATED_RATE = Decimal("0.07")


def _q(value, places="1"):
    return dscr._quantize(value, places)


def monthly_payment(principal, annual_rate, term_months=TERM_MONTHS):
    """Principal and interest on a fully amortising loan, as a Decimal.

    dscr_pricing.monthly_payment, the engine's own PMT; kept under this name
    because dscr.scenarios_context prices its extra rows through it.
    """
    return dscr_pricing.monthly_payment(principal, annual_rate, term_months)


def clearable_debts(debts):
    """Included debts the new loan can pay off, highest rate first.

    Real-estate liens are left out whoever the rep marked as holding them
    (REAL_ESTATE_LIEN_CATEGORIES): a rental mortgage is already paid off
    through the doors' liens, and clearing its soft-pull row too would pay it
    twice. The home's loan stays where it is.

    Unknown rates sort last. A row with no balance is skipped: it cannot be
    paid off by a number nobody recorded.
    """
    rows = [
        r
        for r in debts["personal"]["rows"] + debts["business"]["rows"]
        if r.category not in REAL_ESTATE_LIEN_CATEGORIES
        and dscr._dec(r.balance_amount) is not None
        and dscr._dec(r.balance_amount) > ZERO
    ]
    return sorted(
        rows,
        key=lambda r: (
            r.interest_rate is None,
            -(dscr._dec(r.interest_rate) or ZERO),
        ),
    )


def _clear(rows, budget):
    """Pay whole debts in order while `budget` lasts. Returns (cleared, left)."""
    cleared, left = [], []
    remaining = budget
    for row in rows:
        balance = dscr._dec(row.balance_amount)
        if balance <= remaining:
            cleared.append(row)
            remaining -= balance
        else:
            left.append(row)
    return cleared, left


def _bucket(rows):
    return {
        "rows": rows,
        "count": len(rows),
        "balance": dscr._sum(r.balance_amount for r in rows) or ZERO,
        "payment": dscr._sum(r.payment_amount for r in rows) or ZERO,
        "personal_balance": dscr._sum(
            r.balance_amount for r in rows if not dscr.is_business_debt(r)
        )
        or ZERO,
    }


def _escrow(doors):
    """Taxes, insurance and dues on the doors already counted in PITIA."""
    return (
        dscr._sum(
            (d["debt_service"] or ZERO) - (d["open_loan_payment"] or ZERO)
            for d in doors
            if d["debt_service_basis"] == "pitia"
        )
        or ZERO
    )


def _payments(rows):
    return dscr._sum(r.payment_amount for r in rows) or ZERO


def _scenario(doors, choice, clearable, all_debt_payment, gross_rent, current):
    """The portfolio after one combination of per-property choices."""
    picked = [d["options"][j] for d, j in zip(doors, choice)]
    financed = [o for o in picked if o["kind"] != "keep"]
    new_loan = sum((o["loan"] for o in financed), ZERO)
    closing = sum((o["closing_costs"] for o in financed), ZERO)
    points = sum((o["points"] for o in financed), ZERO)
    cash_available = sum((o["net_cash"] for o in picked), ZERO)
    cleared_rows, left_rows = _clear(clearable, cash_available)
    cleared = _bucket(cleared_rows)
    left = _bucket(left_rows)

    principal_interest = sum((o["payment"] for o in picked), ZERO)
    escrow = sum((d["escrow"] for d in doors), ZERO)
    door_service = principal_interest + escrow
    # Every debt payment today, less what the cash clears: kept / unticked
    # debts and anything the cash does not reach stay (debt rule).
    debt_payment = all_debt_payment - cleared["payment"]
    kept_liens = sum(
        (d["lien"] for d, o in zip(doors, picked) if o["kind"] == "keep"), ZERO
    )

    cash_flow = None
    if gross_rent is not None:
        cash_flow = gross_rent - door_service - debt_payment
    new_interest = sum((o["loan"] * o["rate"] for o in financed), ZERO)
    rate = new_interest / new_loan if new_loan else None
    financed_value = sum(
        (d["value"] for d, o in zip(doors, picked) if o["kind"] != "keep"), ZERO
    )
    properties = [
        {
            "address": d["address"],
            "value": _q(d["value"]) if d["value"] is not None else None,
            "lien": _q(d["lien"]),
            "rent": d["rent"],
            "units": d["units"],
            "ltv_cap": d["ltv_cap"],
            "note": d["note"],
            "kind": o["kind"],
            "label": o["label"],
            "hard_money": o["kind"] == dscr_pricing.HARD_MONEY,
            "ltv": o["ltv"],
            "loan": _q(o["loan"]),
            "rate": o["rate"],
            "rate_pct": (
                dscr._quantize(o["rate"] * 100, "0.001")
                if o["rate"] is not None
                else None
            ),
            "payment": _q(o["payment"]),
            "closing_costs": _q(o["closing_costs"]),
            "points": _q(o["points"]),
            "net_cash": _q(o["net_cash"]),
            "dscr_ratio": (
                dscr._quantize(o["dscr_ratio"]) if o["dscr_ratio"] is not None else None
            ),
            "ratio_assumed": o["ratio_assumed"],
            "interest_only": o["interest_only"],
            "term_months": o["term_months"],
        }
        for d, o in zip(doors, picked)
    ]
    counts = {
        kind: sum(1 for o in picked if o["kind"] == kind)
        for kind in ("dscr", dscr_pricing.HARD_MONEY, "keep")
    }
    summary = ", ".join(
        f"{n} {label}"
        for n, label in (
            (counts["dscr"], "DSCR"),
            (counts[dscr_pricing.HARD_MONEY], "hard money"),
            (counts["keep"], "kept as is"),
        )
        if n
    )

    return {
        "properties": properties,
        "summary": summary,
        "dscr_count": counts["dscr"],
        "hard_money_count": counts[dscr_pricing.HARD_MONEY],
        "kept_count": counts["keep"],
        "new_loan": _q(new_loan),
        "closing_costs": _q(closing),
        "points": _q(points),
        "rate": rate,
        "rate_pct": dscr._quantize(rate * 100, "0.001") if rate is not None else None,
        "ltv": (new_loan / financed_value) if financed_value else None,
        "new_interest": new_interest,
        "new_loan_payment": _q(sum((o["payment"] for o in financed), ZERO)),
        "cash_available": _q(cash_available),
        "cleared": cleared,
        "left": left,
        "kept_liens": [d["lien"] for d, o in zip(doors, picked) if o["kind"] == "keep"],
        "cash_at_closing": _q(cash_available - cleared["balance"]),
        "principal_interest": _q(principal_interest),
        "door_service": _q(door_service),
        "debt_payment": _q(debt_payment),
        "total_payment": _q(door_service + debt_payment),
        "total_balance": _q(new_loan + kept_liens + left["balance"]),
        "cash_flow": _q(cash_flow),
        "cash_flow_change": (
            _q(cash_flow - current["cash_flow"])
            if cash_flow is not None and current["cash_flow"] is not None
            else None
        ),
        "payment_change": _q(current["total_payment"] - (door_service + debt_payment)),
        "coverage": (
            dscr._quantize(gross_rent / door_service)
            if gross_rent is not None and door_service > ZERO
            else None
        ),
    }


def _annual_interest(balance, rate_pct):
    """First-year interest as (amount, estimated).

    `rate_pct` is a percent, as SoftPullEntry.interest_rate stores it. None is
    estimated at ESTIMATED_RATE and reported as such, never read as 0%.
    """
    balance = dscr._dec(balance)
    if balance is None or balance <= ZERO:
        return ZERO, False
    rate_pct = dscr._dec(rate_pct)
    if rate_pct is None:
        return balance * ESTIMATED_RATE, True
    return balance * rate_pct / 100, False


def _interest_on(rows):
    """Summed first-year interest on debt rows, and how many were estimated."""
    total, estimated = ZERO, 0
    for row in rows:
        amount, guessed = _annual_interest(row.balance_amount, row.interest_rate)
        total += amount
        estimated += guessed
    return total, estimated


def _tax_deduction(book, debts, new_interest, kept_liens, left_rows, home_loan):
    """Annual deductible interest and taxes, today and with the new loan.

    Salvador's rule (EXSTNGIMPL-299). Personal: mortgage interest on up to
    $750,000 of principal, plus property taxes on the primary. Business: 100%
    of interest. The personal side does not change -- the new loan is on the
    doors -- so the difference is the business side, where cards, personal
    loans and autos start to count once the new loan has cleared them.

    Real-estate debt comes from the property rows only, never from soft-pull
    mortgage / 2nd / HELOC rows. Those rows list the rentals beside the home,
    so reading them as the home's lien counted every rental mortgage twice --
    once as "personal mortgage interest", again as door interest (#482
    review). `home_loan` is the primary half of dscr.split_mortgage_by_use;
    the door liens are the other half, read here from the same rows. Neither
    property row records a rate, so both are estimated at ESTIMATED_RATE.
    """
    estimated = 0

    home_balance = home_loan["balance"]
    capped = False
    mortgage_interest = ZERO
    if home_balance is not None and home_balance > ZERO:
        mortgage_interest, guessed = _annual_interest(home_balance, None)
        estimated += guessed
        capped = home_balance > MORTGAGE_INTEREST_PRINCIPAL_CAP
        if capped:
            mortgage_interest *= MORTGAGE_INTEREST_PRINCIPAL_CAP / home_balance

    primary = book.get("primary")
    monthly_taxes = primary["monthly_taxes"] if primary else None
    primary_taxes = monthly_taxes * 12 if monthly_taxes is not None else None
    personal = mortgage_interest + (primary_taxes or ZERO)

    # Door loans never record a rate, so every one of them is estimated.
    door_liens = [d["open_loan_balance"] for d in book["doors"]]
    door_interest = sum((_annual_interest(b, None)[0] for b in door_liens), ZERO)
    estimated += sum(1 for b in door_liens if b and b > ZERO)

    # Business debt other than real estate: the same rows clearable_debts
    # considers, so a row counts on both sides of the comparison or neither.
    business_rows = [
        r
        for r in debts["business"]["rows"]
        if r.category not in REAL_ESTATE_LIEN_CATEGORIES
    ]
    business_interest, guessed = _interest_on(business_rows)
    estimated += guessed
    business_before = door_interest + business_interest

    # After: interest on the new loans, on the liens of the doors left as they
    # are (estimated, like today), and on business debt the cash did not clear.
    left_business = [r for r in left_rows if dscr.is_business_debt(r)]
    business_after = (
        new_interest
        + sum((_annual_interest(b, None)[0] for b in kept_liens), ZERO)
        + _interest_on(left_business)[0]
    )

    before = personal + business_before
    after = personal + business_after
    return {
        "before": _q(before),
        "after": _q(after),
        "change": _q(after - before),
        "personal": _q(personal),
        "business_before": _q(business_before),
        "business_after": _q(business_after),
        "mortgage_interest_capped": capped,
        # A home on file whose loan nobody captured: its interest is absent,
        # not $0, and the page says so.
        "home_loan_missing": primary is not None and home_balance is None,
        "primary_taxes_missing": primary_taxes is None,
        "estimated_rates": estimated,
    }


def _entity_held(doors):
    """True when at least one door is held by an entity; None while unknown.

    The hero's "Held in your entity" card is only true for some DSCR clients
    -- many hold their doors in their own name -- so it must not show for
    everyone. Pre-Fi's OwnerNames (`PropertyEntry.owner_names`) is the only
    candidate source, and it has not been confirmed on a real investor
    payload (design doc, follow-on 2). Until there is a field we trust, this
    answers "unknown" and the card stays hidden rather than guess.
    """
    return None


def _financing_capacity(book):
    """The shared dscr.financing_capacity over every property, rounded.

    All real estate, the primary home included: the client book reads the
    same function, so the two print the same figure.
    """
    capacity = dscr.financing_capacity(book.get("all") or book["doors"])
    if capacity is None:
        return None
    return {
        "equity": _q(capacity["equity"]),
        "down_payment_rate": capacity["down_payment_rate"],
        "financing": _q(capacity["financing"]),
    }


def _expansion(cash, doors):
    values = [d["estimated_value"] for d in doors if d["estimated_value"] is not None]
    if not values:
        return None
    average_value = sum(values, ZERO) / len(values)
    per_door = average_value * DOWN_PAYMENT
    if per_door <= ZERO:
        return None
    affordable = int((cash / per_door).to_integral_value(rounding=ROUND_FLOOR))
    target_cash = per_door * EXPANSION_TARGET_DOORS
    return {
        "average_door_value": _q(average_value),
        "down_payment_rate": DOWN_PAYMENT,
        "cash_per_door": _q(per_door),
        "doors_affordable": affordable,
        "reserves": _q(cash - per_door * affordable),
        # The purchase volume the cash supports at 15% down.
        "buying_power": _q(cash / DOWN_PAYMENT),
        "target_doors": EXPANSION_TARGET_DOORS,
        "target_cash": _q(target_cash),
        "target_shortfall": _q(max(ZERO, target_cash - cash)),
    }


OBJECTIVE_COPY = {
    None: "Most cash out while the portfolio still cash-flows",
    "requested": "The requested cash at the lowest monthly payment",
}

UNMET_COPY = {
    "requested_cash": (
        "No combination reaches the requested cash while the portfolio still "
        "cash-flows; this is the most cash that does."
    ),
    "cash_flow": (
        "No combination keeps portfolio cash flow at or above $0; this is the "
        "one that comes closest."
    ),
}


def project(
    book,
    debts,
    coverage,
    verdict,
    *,
    base_rate,
    fico=None,
    hard_money_rate=None,
    requested_cash=None,
    total_non_mortgage_payment=None,
):
    """The recapitalisation, property by property, or a reason there is none.

    Each door is priced as its own loan (dscr_pricing.door_options) and the
    plan is the best combination (dscr_pricing.choose). Three combinations are
    built, all by the same objective:

        max_cash    the plan: the requested cash (financial_status.
                    requested_cash_out) at the lowest payment, or with none
                    requested the most cash. Every surface prints it, also
                    as projection["cash_flow"].
        debt_payoff just enough cash to clear the clearable debt, at the
                    lowest payment: an alternative row in the portal table.
        rate_term   no cash out, lowest payment: likewise.

    Always returns a dict when the client has doors, so the page can say WHY a
    figure is missing.
    """
    if not book or not book["doors"] or not verdict:
        return None

    result = {"available": False, "unavailable_reason": None}
    if base_rate is None:
        # No DSCR row in base_rates and no rate for this file: nothing to
        # price the new loans at, and no rate is invented (Salvador, 2026-10-19).
        result["unavailable_reason"] = NO_BASE_RATE
        return result

    doors = book["doors"]
    liens = book["door_loan_balance"] or ZERO
    gross_rent = book["gross_rent"]
    # Rent we do not have is not rent of zero (EXSTNGIMPL-303 review rounds
    # three and four): a door missing rent or a payment makes the portfolio's
    # cash flow and coverage unmeasurable, on both sides.
    doors_missing_rent = len(book["doors_missing_rent"])
    doors_missing_payment = len(book["doors_missing_payment"])
    if doors_missing_rent or doors_missing_payment:
        gross_rent = None
    escrow = _escrow(doors)
    clearable = clearable_debts(debts)
    clearable_total = _bucket(clearable)
    # Today's debt payments: ALL of them. The engine's
    # calculatedData.totalNonMortgagePayment (the debt rule) covers consumer
    # debt and leaves out the DSCR-only business categories a rep types on the
    # dashboard (SoftPullEntry.BUSINESS_CATEGORIES), so their payments are
    # added. Without the engine figure, every non-lien row on file, ticked or
    # not. The cash clears from the same set, so "after" never goes negative.
    all_debt_payment = dscr._dec(total_non_mortgage_payment)
    if all_debt_payment is None:
        all_debt_payment = clearable_total["payment"] + _payments(
            r
            for r in debts.get("excluded") or []
            if r.category not in REAL_ESTATE_LIEN_CATEGORIES
        )
    else:
        all_debt_payment += _payments(
            r for r in clearable if r.category in SoftPullEntry.BUSINESS_CATEGORIES
        )

    current_door_service = dscr._sum(d["debt_service"] for d in doors) or ZERO
    current = {
        "door_service": _q(current_door_service),
        "debt_payment": _q(all_debt_payment),
        "total_payment": _q(current_door_service + all_debt_payment),
        "total_balance": _q(liens + clearable_total["balance"]),
        "cash_flow": (
            _q(gross_rent - current_door_service - all_debt_payment)
            if gross_rent is not None
            else None
        ),
        "weighted_rate": dscr._weighted_rate(clearable),
    }

    fico_on_file, fico_used, fico_missing = dscr_pricing.fico_terms(fico)
    options = [
        dscr_pricing.door_options(
            d,
            base_rate=dscr._dec(base_rate),
            fico=fico_used,
            hard_money_rate=hard_money_rate,
        )
        for d in doors
    ]

    def cash_flow_of(cash, payment):
        if gross_rent is None:
            return None
        cleared, _left = _clear(clearable, cash)
        return gross_rent - payment - escrow - (all_debt_payment - _payments(cleared))

    requested = dscr._dec(requested_cash)
    requested = requested if requested and requested > ZERO else None
    plans = {}
    for key, wanted in (
        ("max_cash", requested),
        ("debt_payoff", clearable_total["balance"]),
        ("rate_term", ZERO),
    ):
        plans[key] = dscr_pricing.choose(options, cash_flow_of, requested_cash=wanted)

    home_loan, _rentals = dscr.split_mortgage_by_use({}, book)
    scenarios = {}
    for key, (choice, search, unmet) in plans.items():
        s = _scenario(options, choice, clearable, all_debt_payment, gross_rent, current)
        s["search"] = search
        s["unmet"] = unmet
        s["unmet_note"] = UNMET_COPY.get(unmet)
        s["tax_deduction"] = _tax_deduction(
            book,
            debts,
            s["new_interest"],
            s["kept_liens"],
            s["left"]["rows"],
            home_loan,
        )
        scenarios[key] = s

    plan = scenarios["max_cash"]
    notes = []
    if fico_missing:
        notes.append(dscr_pricing.FICO_MISSING_NOTE)
    if any(p["ratio_assumed"] for p in plan["properties"]):
        notes.append("No rent on some doors; priced at the 1.00x ratio tier.")
    if plan["hard_money_count"]:
        notes.append(
            f"{plan['hard_money_count']} door{'' if plan['hard_money_count'] == 1 else 's'} "
            "no DSCR lender takes, set up as hard money: interest-only, "
            f"{dscr_pricing.HARD_MONEY_TERM_MONTHS} months, "
            f"{dscr_pricing.HARD_MONEY_POINTS} points."
        )
    if any(d["note"] == dscr_pricing.HARD_MONEY_NO_RATE for d in options):
        notes.append(dscr_pricing.HARD_MONEY_NO_RATE)
    if plan["search"] == "approximate":
        notes.append(
            f"More than {dscr_pricing.EXACT_SEARCH_MAX_PROPERTIES} doors: the "
            "plan is the best of a narrowed search, not every combination."
        )
    if plan["unmet_note"]:
        notes.append(plan["unmet_note"])

    rate = plan["rate"]
    result.update(
        {
            "available": True,
            "route": verdict["status"],
            # The blended LTV of the financed doors (each has its own).
            "ltv_cap": plan["ltv"],
            "fico": int(fico_on_file) if fico_on_file is not None else None,
            "fico_used": int(fico_used),
            "fico_missing_assumed_640": fico_missing,
            "dscr_ratio_assumed": any(p["ratio_assumed"] for p in plan["properties"]),
            "hard_money_rate": dscr._dec(hard_money_rate),
            "hard_money_term_months": dscr_pricing.HARD_MONEY_TERM_MONTHS,
            "hard_money_points": dscr_pricing.HARD_MONEY_POINTS,
            "requested_cash": requested,
            "objective": OBJECTIVE_COPY["requested" if requested else None],
            "base_rate": dscr._dec(base_rate),
            "closing_cost_share": dscr_pricing.DSCR_CLOSING_COST_SHARE,
            # Loan-weighted across the plan's new loans; each door has its own.
            "rate": rate,
            "rate_pct": plan["rate_pct"],
            "rate_note": " ".join(notes) or None,
            "term_months": TERM_MONTHS,
            "door_count": len(doors),
            "door_value": (
                _q(book["door_value"]) if book["door_value"] is not None else None
            ),
            "liens": _q(liens),
            "gross_rent": gross_rent,
            "doors_missing_rent": doors_missing_rent,
            "doors_missing_payment": doors_missing_payment,
            "escrow": _q(escrow),
            "escrow_basis": (coverage or {}).get("basis"),
            "debt_to_clear": clearable_total,
            "current": current,
            # ONE plan on every surface; "cash_flow" is the templates' name.
            "cash_flow": plan,
            "max_cash": plan,
            "debt_payoff": scenarios["debt_payoff"],
            "rate_term": scenarios["rate_term"],
            "properties": plan["properties"],
            "expansion": _expansion(plan["cash_at_closing"], doors),
            "capacity": _financing_capacity(book),
            "entity_held": _entity_held(doors),
        }
    )
    return result


def book_terms(projection):
    """The DSCR book's figures, read off this projection's plan (max_cash).

    The book quotes the dashboard's plan -- the per-property combination, its
    loans, payments, closing costs and cash flows -- so the book, the
    dashboard and the portal's DSCR panels print one set of figures for a
    client. When the projection could not be priced, the book's new-loan
    figures are absent too, with the same reason, never re-derived.
    """
    projection = projection or {}
    terms = {
        "available": bool(projection.get("available")),
        "unavailable_reason": projection.get("unavailable_reason"),
        "fico_missing_assumed_640": bool(projection.get("fico_missing_assumed_640")),
        "fico_used": projection.get("fico_used"),
        "rate_note": projection.get("rate_note"),
    }
    if not terms["available"]:
        return terms
    scenario = projection["max_cash"]
    current = projection["current"]
    terms.update(
        {
            "door_value": projection["door_value"],
            "liens": projection["liens"],
            "ltv": projection["ltv_cap"],
            "properties": scenario["properties"],
            "summary": scenario["summary"],
            "hard_money_count": scenario["hard_money_count"],
            "new_loan_payment": scenario["new_loan_payment"],
            "points": scenario["points"],
            "rate": projection["rate"],
            "rate_pct": projection["rate_pct"],
            "term_months": projection["term_months"],
            "new_loan": scenario["new_loan"],
            "principal_interest": scenario["principal_interest"],
            "door_service": scenario["door_service"],
            "closing_costs": scenario["closing_costs"],
            "cash_available": scenario["cash_available"],
            "cleared_balance": scenario["cleared"]["balance"],
            "cash_at_closing": scenario["cash_at_closing"],
            "debt_payment": scenario["debt_payment"],
            "cash_flow": scenario["cash_flow"],
            "coverage": scenario["coverage"],
            "gross_rent": projection["gross_rent"],
            "current_door_service": current["door_service"],
            "current_debt_payment": current["debt_payment"],
            "current_cash_flow": current["cash_flow"],
        }
    )
    return terms


NO_BASE_RATE = (
    "No base rate for product DSCR, so the new loan cannot be priced. Set it "
    "on the Base Rates page, or set this client's own base rate."
)

PROJECTION_FAILED = (
    "The projection could not be computed. The portfolio and debt figures "
    "above are unaffected."
)


def for_user(user_id, book, debts, coverage, verdict, total_non_mortgage_payment=None):
    """`project` with the client's rates, FICO and requested cash looked up.

    The dashboard renders this on every load and every save, alongside the
    debt and property editors. A failure in pricing or the FICO lookup must
    not take those editors down with it, so it becomes an unavailable
    projection with a reason, and the traceback goes to the log.
    """
    from sales_app.models import FinancialStatus, Users
    from sales_app.services import get_client_base_rate

    try:
        fico = (
            Users.objects.filter(user_id=user_id).values_list("fico", flat=True).first()
        )
        requested = (
            FinancialStatus.objects.filter(user_id=user_id)
            .order_by("-created_at", "-financial_status_id")
            .values_list("requested_cash_out", flat=True)
            .first()
        )
        return project(
            book,
            debts,
            coverage,
            verdict,
            base_rate=get_client_base_rate(user_id, LEVEL_DSCR),
            fico=fico,
            hard_money_rate=dscr_pricing.hard_money_base_rate(),
            requested_cash=requested,
            total_non_mortgage_payment=total_non_mortgage_payment,
        )
    except Exception:
        logger.exception("DSCR projection failed for user %s", user_id)
        return {"available": False, "unavailable_reason": PROJECTION_FAILED}
