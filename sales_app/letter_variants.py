"""Which headline the second letter's page 3 carries, per VA client.

EXSTNGIMPL-401. The design gives eight headline/subhead pairs, one per pain
point, and the client reads the one matching their PRIMARY pain point --
Pain Point Impact 1 from EXSTNGIMPL-385, which the shared engine ranks and
``painpoint_profiles`` stores.

VA CASH-OUT ONLY (level 1). jane on EXSTNGIMPL-290: "Variables stay only for
VA for now." The caller gates on the level, NOT on second_letter.html's
`else` branch: that branch routes IRRRL and DSCR away but still catches FHA,
HELOC, Conventional, Purchase, the general cash-out and every client with no
level at all. Reading it as "VA" shipped these headlines to all of them
(Salvador, review of #604). Anyone else gets no variant, and the template
prints the headline they had before this ticket.

TWO THINGS THE TICKET ASSUMES THAT THE ENGINE DOES NOT DO
---------------------------------------------------------

**Variant 8, "Term Reduction Opportunity", is unreachable.** There is no such
pain point. Term reduction is a PLAN in the engine (``plans.term_reduction``),
chosen when no economic pain point leads -- a different question from "what
hurts this client most". Nothing here can select it, so it is absent below
rather than written out and left dead. Raised on the ticket 2026-10-26.

**Six ranked pain points have no variant.** Rules ``2026.10.23-v12`` ranks
every pain point scoring 50 or more, wording ones included, so a client's
Impact 1 may be Location or Very Low FICO Score -- real facts about them, with
no headline written for either. The ticket's AC covers "no Impact 1" and is
silent on "an Impact 1 we have no words for", which is the commoner case:
six of thirteen.

So selection FALLS THROUGH: the highest-ranked pain point that has a variant
wins, and variant 1 is used only when none of the client's pain points map.
A client ranked (Location, High Utilization) reads the utilization headline
rather than the generic one, because utilization is something we can actually
say a sentence about. Stated as a decision, not a default, and flagged on the
ticket for Salvador to overrule.

FIGURES COME FROM THE PAGE, NOT THE ENGINE. Selection is the engine's job;
the numbers printed are ``calculated_data.display``, the same ones the rest of
the letter uses. The engine holds its own ``monthly_saving`` and would be
within rounding of ours, which is exactly the problem: two figures for one
fact on one page, differing in the last digit, is how a rep loses an argument
in front of a client.

A VARIANT WITH A MISSING FIGURE IS NOT USED. The AC: "A variant whose figure
is missing or not positive falls back to variant 1 instead of printing a
blank, zero or negative number." Enforced here rather than in the template,
so no surface can forget it.
"""

from dataclasses import dataclass

#: Variant 1, the ticket's fallback: every VA client has a monthly payment,
#: and the overpayment figure is already gated on being a benefit upstream.
FALLBACK = "high_monthly_payments"

#: Full US retirement age. The near_retirement headline claims the client will
#: still be paying their mortgage in retirement, so it is only shown when the
#: debt outlasts this. Salvador, review of #604.
RETIREMENT_AGE = 67


@dataclass(frozen=True)
class Variant:
    """One headline/subhead pair, and what it needs to be printable."""

    #: The template's own name for this variant.
    slug: str
    #: The engine's pain point name, exactly as rules 2026.10.23-v12 spells
    #: it. A typo here silently disables a variant, so the test suite asserts
    #: every one of these exists in the rules file.
    pain_point: str
    #: display keys that must be present AND positive for the copy to read
    #: correctly. "Managing 0 Due Dates Is A Job In Itself" is why.
    figures: tuple = ()
    #: (key, minimum) pairs the copy's CLAIM depends on, not just its
    #: arithmetic. Separate from ``figures`` because the bar is not zero:
    #: see near_retirement, where the engine ranks on age alone and the
    #: headline asserts something about the mortgage (Salvador, review of
    #: #604). Checked with > , so the minimum is exclusive.
    thresholds: tuple = ()


#: Seven variants, in the ticket's order. Variant 8 is absent: see the module
#: docstring.
VARIANTS = (
    Variant(
        slug="high_monthly_payments",
        pain_point="High Monthly Payments",
        # "You're Overpaying By {x} Every Month" / "where your {y}/mo goes"
        figures=("totalMonthlySavingsWithTaxes", "totalMonthlyPayment"),
    ),
    Variant(
        slug="high_card_debt",
        pain_point="High Credit Card Debt",
        # The copy names no figure: "Your Cards Cost More Than The Statements
        # Say" / "We ran the interest due across all of them for a year."
        figures=(),
    ),
    Variant(
        slug="too_many_accounts",
        pain_point="Too Many Open Accounts",
        # "Managing {n} Due Dates Is A Job In Itself", and twice more below.
        figures=("openAccountsCount",),
    ),
    Variant(
        slug="high_payment_to_income",
        pain_point="High Payment-to-Income Ratio",
        # "Over {pti}% Of Your Paycheck Is Spoken For". The engine's own
        # evidence line for this pain point reads "{payment_to_income:%} of
        # income goes to debt", so the all-debt ratio is the right one, and
        # debtToIncome is the page's figure for it.
        figures=("debtToIncome",),
    ),
    Variant(
        slug="near_retirement",
        pain_point="Close To Retirement",
        # "You'll Still Be Making Mortgage Payments In Retirement." No figure
        # in the copy -- deliberately, per the engine's own avoid line for
        # this pain point: the wording never names an age.
        figures=(),
        # BUT THE CLAIM HAS TO BE TRUE. The engine ranks Close To Retirement
        # on AGE alone, from 56. A 58-year-old whose mortgage ends at 60
        # ranks for it and would read that they will still be paying in
        # retirement, which is false for them. The headline is about the
        # MORTGAGE, so it needs the mortgage fact: the debt must outlast
        # retirement age. Salvador, review of #604.
        thresholds=(("ageWhenCurrentDebtPaid", RETIREMENT_AGE),),
    ),
    Variant(
        slug="high_utilization",
        pain_point="High Utilization",
        figures=(),
    ),
    Variant(
        slug="mortgage_imbalance",
        pain_point="Mortgage to Non-Mortgage Imbalance",
        figures=(),
    ),
)

VARIANT_BY_PAIN = {v.pain_point: v for v in VARIANTS}
VARIANT_BY_SLUG = {v.slug: v for v in VARIANTS}


def _usable(display, key) -> bool:
    """Is this figure present and positive?

    Zero and negative are refused, not just missing: the copy claims a
    problem exists, and "Over 0% Of Your Paycheck Is Spoken For" claims the
    opposite of what it says.
    """
    if not display:
        return False
    value = display.get(key)
    if value is None or value == "":
        return False
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _above(display, key, minimum) -> bool:
    """Is this figure present and above ``minimum``?

    Unlike :func:`_usable` the bar is not zero: the copy makes a claim that
    is only true past a threshold, and a figure we do not hold is not
    evidence that the claim holds.
    """
    if not display:
        return False
    value = display.get(key)
    if value is None or value == "":
        return False
    try:
        return float(value) > float(minimum)
    except (TypeError, ValueError):
        return False


def variant_for(impact, display) -> str:
    """The slug of the headline this client should read.

    ``impact`` is :func:`sales_app.pain_points.pain_point_impact` output --
    ranked dicts carrying ``key`` -- or anything falsy when the client has
    not been scored. ``display`` is ``calculated_data["display"]``.

    Never raises and never returns None: page 3 always has a headline.
    """
    for ranked in impact or ():
        name = ranked.get("key") if hasattr(ranked, "get") else None
        variant = VARIANT_BY_PAIN.get(name)
        if variant is None:
            # Either a pain point with no variant written (six of them), or
            # one the engine added after this file was last read. Both mean
            # "nothing to say about this one", so try the next rank down.
            continue
        printable = all(_usable(display, key) for key in variant.figures)
        truthful = all(
            _above(display, key, minimum) for key, minimum in variant.thresholds
        )
        if printable and truthful:
            return variant.slug
        # Ranked highest but unprintable, or printable and not true of this
        # client. Keep going rather than falling straight to variant 1 --
        # their second pain point is still a truer headline than the generic
        # one.
    return FALLBACK


def variant_figures(slug, display) -> dict:
    """The figures that variant needs, or {} when it needs none.

    Returned for tests and for the PDF's debug view; the template reads
    ``calculated_data.display`` directly so the copy stays beside the numbers
    a reviewer is checking.
    """
    variant = VARIANT_BY_SLUG.get(slug)
    if variant is None:
        return {}
    return {key: (display or {}).get(key) for key in variant.figures}
