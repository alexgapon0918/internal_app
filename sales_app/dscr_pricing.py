"""DSCR loan terms: the ONE place every DSCR surface prices with.

The DSCR dashboard, the portal's DSCR panels and the DSCR book used to size,
price and cost the new loan three ways. Now dscr_projection.project prices
through this module and the book reads the projection, so every surface quotes
one set of terms by construction.

THE RULES (product owner, 2026-10-21)
-------------------------------------

"You have the rate sheets to create LLPAs, no state limit, FICO floor as per
rate sheets, when FICO missing price at 640 and flag the missing FICO." Then,
answering the open questions the same day:

* EACH PROPERTY IS ITS OWN LOAN (`door_options`): its own value, rent / DSCR
  ratio, units, LTV cap and rate-sheet lookup. The portfolio plan is the best
  combination of per-property choices (`choose`), by `objective`.
* DSCR rate = the DSCR base rate (base_rates, product dscr, or this client's
  own) + the average LLPA of the lenders' DSCR rate sheets (sheets/*_dscr_*),
  rounded to 1/8. No state adjustment and no conforming / AK-HI limit.
* FICO floor = the sheets' own (620). A missing FICO prices at 640, flagged
  (`fico_missing_assumed_640`), and the rep is prompted to enter one.
* LTV cap per property, jane's routes applied door by door: 80%
  (dscr.MAX_LTV) when its rent covers today's payments, else 70%
  (dscr.NO_RATIO_MAX_LTV, the no-ratio route). Every 5-point step
  down to 50% is an option; a step no sheet prices (an NA cell) is not.
* DSCR ratio for the tier = rent / PITIA on the property's NEW loan, solved
  with the rate. An option whose ratio does not settle in the tier it was
  priced at is dropped. No rent: priced at the 1.00x tier, flagged.
* No DSCR lender at any LTV (a FICO under the floor, a ratio no sheet takes):
  the property can be set up as HARD MONEY at up to 70% LTV, interest-only,
  priced off the base_rates row `hard_money`. No row: the property says so;
  no rate is ever invented.
* Payments: services.calculate_payment_without_escrow (the engine's PMT) for
  DSCR; balance x rate / 12 for hard money. Closing costs:
  DSCR_CLOSING_COST_SHARE (4%) on every new loan, hard money also pays
  HARD_MONEY_POINTS. Cash out is net of both.

Pricing assumptions the sheets need and no field records: investment, 30-year
fixed fully amortising, escrowed, 30-day lock, U.S. borrower, 0x30 housing, a
3-year prepayment penalty (DSCR_PREPAY_YEARS), units from the property type.
"""

from decimal import ROUND_FLOOR, Decimal

from sales_app.rate_sheets import dscr_fico_floor, dscr_llpa

ZERO = Decimal("0")

# The new loans' own term, 30 years, on every surface.
DSCR_TERM_MONTHS = 360

# Closing costs as a share of each new loan, the ONE figure the book, the
# dashboard and the portal subtract (product owner, 2026-10-21: 4%).
DSCR_CLOSING_COST_SHARE = Decimal("0.04")

# Product rule 2026-10-21: no FICO on file prices at 640, flagged.
MISSING_FICO_ASSUMED = 640

# No rent on file: the ratio tier is priced at 1.00x (neither a credit nor a
# hit on either sheet) and flagged.
ASSUMED_DSCR_RATIO = Decimal("1.00")

# The prepayment-penalty term priced. HomeXpress's zero row ("3 Year or 5 Yr
# Tiered"), LoanStream's "36 Months PPP*". Nothing records the client's choice.
DSCR_PREPAY_YEARS = 3

# The sheets' LTV columns are 5 points wide, so a loan steps down in 5s.
LTV_STEP = Decimal("0.05")
LTV_FLOOR = Decimal("0.50")

# Hard money: a property no DSCR lender takes (product owner, 2026-10-21).
# Rate from base_rates (client_type "hard_money"), never seeded: the product
# owner sets it, and until then a door says HARD_MONEY_NO_RATE. Term, points
# and interest-only confirmed by the product owner, 2026-10-22.
HARD_MONEY = "hard_money"
HARD_MONEY_MAX_LTV = Decimal("0.70")
HARD_MONEY_TERM_MONTHS = 12
HARD_MONEY_POINTS = Decimal("2.0")  # percent of the loan, paid at closing
HARD_MONEY_NO_RATE = "Unavailable \u2014 set the hard money base rate."

# Exhaustive search up to this many properties; past it the search keeps only
# BEAM_WIDTH candidate combinations per step and says the plan is approximate.
EXACT_SEARCH_MAX_PROPERTIES = 8
BEAM_WIDTH = 400

FICO_MISSING_NOTE = (
    "FICO not on file; priced at 640 per the DSCR rate sheets. Enter the "
    "client's FICO to price the real score."
)


def _dec(value):
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return None


def monthly_payment(principal, annual_rate, term_months=DSCR_TERM_MONTHS):
    """Principal and interest, through the engine's own PMT, as a Decimal.

    $0 for no loan (the engine raises on a zero amount; a DSCR scenario with
    no loan has no payment, not an error).
    """
    from sales_app.services import calculate_payment_without_escrow

    principal = _dec(principal)
    annual_rate = _dec(annual_rate)
    if principal is None or principal <= ZERO or annual_rate is None:
        return ZERO
    return Decimal(
        str(
            calculate_payment_without_escrow(
                float(annual_rate), float(principal), int(term_months)
            )
        )
    )


def closing_costs(new_loan):
    new_loan = _dec(new_loan)
    if new_loan is None:
        return None
    return new_loan * DSCR_CLOSING_COST_SHARE


_UNIT_WORDS = (
    ("FOURPLEX", 4),
    ("QUADRUPLEX", 4),
    ("QUADPLEX", 4),
    ("TRIPLEX", 3),
    ("DUPLEX", 2),
)


def door_units(property_types):
    """Units the loan is priced as: the most on any door (1 unless a type says more).

    PropertyEntry.property_type is the vendor's free text ("Single Family",
    "Duplex (2 units, any combination)" ...). A portfolio loan prices once, so
    one 2-4 unit door prices the whole loan at that hit -- the conservative
    reading; nothing records which door a lender would split out.
    """
    units = 1
    for text in property_types or ():
        t = str(text or "").upper()
        for word, n in _UNIT_WORDS:
            if word in t:
                units = max(units, n)
        if any(k in t for k in ("2-4", "MULTI", "2 TO 4")):
            units = max(units, 4 if "4" in t else 2)
    return units


def _coverage(gross_rent, payment, escrow):
    if gross_rent is None:
        return None
    pitia = payment + (escrow or ZERO)
    if pitia <= ZERO:
        return None
    return gross_rent / pitia


def _price_dscr(*, base_rate, fico, ltv, value, gross_rent, escrow, units):
    """One DSCR loan at one LTV, or None when no sheet prices it there.

    Rate and ratio depend on each other (the tier sets the rate, the rate sets
    the payment the ratio divides by), so this iterates to a fixed point. One
    that does not settle -- the ratio the rate produces is in a different tier
    from the one it was priced at -- is not offered (the rule: every financed
    property's DSCR stays in its priced tier).
    """
    loan = value * ltv
    common = dict(
        ltv=ltv,
        loan_amount=loan,
        fico=fico,
        units=units,
        prepay_years=DSCR_PREPAY_YEARS,
    )
    if gross_rent is None:
        llpa = dscr_llpa(dscr_ratio=ASSUMED_DSCR_RATIO, **common)
        if llpa is None:
            return None
        rate = base_rate + Decimal(str(llpa.adjustment))
        return rate, llpa, ASSUMED_DSCR_RATIO, True
    rate, previous = base_rate, None
    for _ in range(5):
        ratio = _coverage(gross_rent, monthly_payment(loan, rate), escrow)
        llpa = dscr_llpa(dscr_ratio=ratio, **common)
        if llpa is None:
            return None
        priced = base_rate + Decimal(str(llpa.adjustment))
        if priced == previous:
            return priced, llpa, ratio, False
        previous = rate = priced
    return None


def hard_money_base_rate():
    """base_rates' hard_money row as a Decimal, or None: never a default."""
    from sales_app.models import BaseRate

    rate = (
        BaseRate.objects.filter(client_type=HARD_MONEY)
        .values_list("base_rate", flat=True)
        .first()
    )
    return rate if rate is not None and rate > 0 else None


def ltv_steps(cap):
    """The cap, then each 5-point column edge below it, down to 50%."""
    ltv = cap
    while ltv >= LTV_FLOOR:
        yield ltv
        ltv = ((ltv - Decimal("0.0001")) / LTV_STEP).to_integral_value(
            rounding=ROUND_FLOOR
        ) * LTV_STEP


def fico_terms(fico):
    """(fico on file or None, fico priced, missing flag)."""
    on_file = _dec(fico)
    if on_file is not None and on_file <= ZERO:
        on_file = None  # a NULL read as 0 is a missing score, not a 0 score
    used = Decimal(MISSING_FICO_ASSUMED) if on_file is None else on_file
    return on_file, used, on_file is None


def door_options(door, *, base_rate, fico, hard_money_rate=None):
    """Every way one property can be financed, "keep" first.

    ``door`` is a dscr.portfolio() door. ``fico`` is the score priced (640 for a
    missing one; see fico_terms). An option is offered only when it releases
    cash or none (net cash >= 0): a refinance that needs cash in is not one.
    """
    from sales_app import dscr

    value = _dec(door.get("estimated_value"))
    lien = _dec(door.get("open_loan_balance")) or ZERO
    payment_now = _dec(door.get("open_loan_payment")) or ZERO
    rent = _dec(door.get("monthly_rent"))
    escrow = ZERO
    if door.get("debt_service_basis") == "pitia":
        escrow = _dec(door["debt_service"]) - payment_now
    units = door_units([door.get("property_type")])
    # jane's routes (EXSTNGIMPL-299), per door: rent that covers today's
    # payments (or a free-and-clear door with rent) reaches 80%; short or
    # unmeasurable coverage is the no-ratio route, 70%.
    service = _dec(door.get("debt_service"))
    covers = (
        rent is not None
        and service is not None
        and (service <= ZERO or rent / service >= dscr.MIN_COVERAGE)
    )
    cap = dscr.MAX_LTV if covers else dscr.NO_RATIO_MAX_LTV
    result = {
        "door": door,
        "address": door.get("address"),
        "value": value,
        "lien": lien,
        "rent": rent,
        "escrow": escrow,
        "units": units,
        "ltv_cap": cap,
        "dscr_declined": False,
        "note": None,
        "options": [
            {
                "kind": "keep",
                "label": "Keep as is",
                "ltv": None,
                "loan": ZERO,
                "rate": None,
                "payment": payment_now,
                "closing_costs": ZERO,
                "points": ZERO,
                "net_cash": ZERO,
                "dscr_ratio": _coverage(rent, payment_now, escrow),
                "ratio_assumed": False,
                "interest_only": False,
                "term_months": None,
            }
        ],
    }
    if value is None or value <= ZERO:
        result["note"] = "No value on file, so it cannot be financed."
        return result

    priced_any = False
    floor = dscr_fico_floor()
    if base_rate is not None and (floor is None or fico >= floor):
        for ltv in ltv_steps(cap):
            priced = _price_dscr(
                base_rate=base_rate,
                fico=fico,
                ltv=ltv,
                value=value,
                gross_rent=rent,
                escrow=escrow,
                units=units,
            )
            if priced is None:
                continue
            priced_any = True
            rate, llpa, ratio, assumed = priced
            loan = value * ltv
            closing = loan * DSCR_CLOSING_COST_SHARE
            net = loan - lien - closing
            if net < ZERO:
                continue
            result["options"].append(
                {
                    "kind": "dscr",
                    "label": "DSCR",
                    "ltv": ltv,
                    "loan": loan,
                    "rate": rate,
                    "llpa": Decimal(str(llpa.adjustment)),
                    "lenders": llpa.lenders,
                    "payment": monthly_payment(loan, rate),
                    "closing_costs": closing,
                    "points": ZERO,
                    "net_cash": net,
                    "dscr_ratio": ratio,
                    "ratio_assumed": assumed,
                    "interest_only": False,
                    "term_months": DSCR_TERM_MONTHS,
                }
            )
    if priced_any or base_rate is None:
        return result

    # No DSCR lender takes it at any LTV: hard money (product owner, 2026-10-21).
    result["dscr_declined"] = True
    hm_rate = _dec(hard_money_rate)
    if hm_rate is None:
        result["note"] = HARD_MONEY_NO_RATE
        return result
    for ltv in ltv_steps(HARD_MONEY_MAX_LTV):
        loan = value * ltv
        closing = loan * DSCR_CLOSING_COST_SHARE
        points = loan * HARD_MONEY_POINTS / 100
        net = loan - lien - closing - points
        if net < ZERO:
            continue
        payment = loan * hm_rate / 12
        result["options"].append(
            {
                "kind": HARD_MONEY,
                "label": "Hard money",
                "ltv": ltv,
                "loan": loan,
                "rate": hm_rate,
                "payment": payment,
                "closing_costs": closing,
                "points": points,
                "net_cash": net,
                "dscr_ratio": _coverage(rent, payment, escrow),
                "ratio_assumed": False,
                "interest_only": True,
                "term_months": HARD_MONEY_TERM_MONTHS,
            }
        )
    if len(result["options"]) == 1:
        result["note"] = "Not even hard money at 70% releases cash over the lien."
    return result


def objective(cash, payment, cash_flow, *, requested_cash):
    """How good one portfolio combination is: a sort key (lower wins), or None.

    The product owner's rule (2026-10-21), in one place so it can change:

    * A requested cash amount (financial_status.requested_cash_out): meet it
      with the lowest total monthly payment; tie-break the highest cash flow.
      A request of 0 is the lowest payment with no cash required.
    * None: the most total net cash out; tie-break the lowest payment.
    * Either way, portfolio cash flow after every payment (doors and the debts
      the cash does not clear) stays >= 0 where rent lets us measure it.

    `choose` keeps only combinations no other beats on BOTH cash and payment,
    so an objective must prefer more cash and a lower payment, other things
    equal -- which any of these do.
    """
    if cash_flow is not None and cash_flow < ZERO:
        return None
    if requested_cash is not None:  # 0 asks for no cash: the lowest payment
        if cash < requested_cash:
            return None
        return (payment, -(cash_flow or ZERO))
    return (-cash, payment)


def _pareto(points, limit=None):
    """Points no other point beats on both cash (more) and payment (less)."""
    points.sort(key=lambda p: (-p[0], p[1]))
    kept, best_payment = [], None
    for point in points:
        if best_payment is None or point[1] < best_payment:
            kept.append(point)
            best_payment = point[1]
    if limit and len(kept) > limit:
        step = len(kept) / limit
        kept = [kept[int(i * step)] for i in range(limit)]
    return kept


def choose(doors, cash_flow_of, *, requested_cash=None):
    """The best combination of per-property options, by `objective`.

    ``doors`` are door_options() results; ``cash_flow_of(cash, payment)`` is the
    portfolio cash flow after a combination (None when unmeasurable). Returns
    (choice, search, unmet): the option index per door, "exact" or
    "approximate", and which part of the objective could not be met
    (None, "requested_cash" or "cash_flow").

    Exhaustive: every combination is reached, pruned only of ones another
    combination beats on both cash and payment (which no objective prefers).
    Past EXACT_SEARCH_MAX_PROPERTIES properties the candidates are thinned to
    BEAM_WIDTH per step, so the plan may not be the best and says so.
    """
    exact = len(doors) <= EXACT_SEARCH_MAX_PROPERTIES
    frontier = [(ZERO, ZERO, ())]
    for door in doors:
        frontier = _pareto(
            [
                (cash + o["net_cash"], payment + o["payment"], choice + (j,))
                for cash, payment, choice in frontier
                for j, o in enumerate(door["options"])
            ],
            limit=None if exact else BEAM_WIDTH,
        )
    search = "exact" if exact else "approximate"

    def best(requested):
        scored = [
            (key, p)
            for p in frontier
            if (
                key := objective(
                    p[0], p[1], cash_flow_of(p[0], p[1]), requested_cash=requested
                )
            )
            is not None
        ]
        return min(scored, key=lambda t: t[0])[1] if scored else None

    point = best(requested_cash)
    if point is not None:
        return point[2], search, None
    if requested_cash:
        point = best(None)
        if point is not None:
            return point[2], search, "requested_cash"

    # Nothing keeps cash flow >= 0: the combination that comes closest.
    def flow(p):
        value = cash_flow_of(p[0], p[1])
        return (value if value is not None else ZERO, p[0])

    return max(frontier, key=flow)[2], search, "cash_flow"
