"""Where each figure on a client's page came from, and how to show it.

EXSTNGIMPL-315. Every recurring defect on that ticket was a figure displayed
with total confidence that turned out to be wrong -- a lender of ``0``, a
rate of ``-1``, a purchase date of ``"0"``, a savings number computed from a
rate we invented. A reader could not tell any of those apart from a fact.
This module is the answer: each figure carries a dot saying how much to
trust it.

Three colours, not two (George Kartozia, EXSTNGIMPL-315 comment 17036).
Two would have been wrong because most of the page is neither the property
API nor our estimate -- it is what the credit bureau reported.

THE LABELS MUST NOT NAME THE SOURCE (comment 17035): "protect our IP and not
reveal the source of data. Keep the source info private, just label it
sourced (or something equivalent), we (internally) will know the meaning."

So the COLOUR carries the meaning and the WORD does not. Green and blue both
read "Sourced" to any viewer; internally green is a county deed record and
blue is the credit file. That is deliberate, and it is why RECORD and FILE
are separate constants with the same public label rather than one constant --
we still need to tell them apart in code, reports and the census.

Anything rendered to a person comes from ``label``. Nothing outside this
module should describe a source in user-facing text.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Provenance:
    """One trust level: a key, a dot colour, and the words a person sees."""

    key: str
    colour: str
    label: str
    #: What it actually means. Internal only -- never rendered, never sent to
    #: a client, never put in a PDF. See the module docstring.
    meaning: str
    #: Ranking for inherited provenance. A computed figure takes the WEAKEST
    #: of its inputs, so a savings number built on an estimated rate is
    #: itself estimated. Lower is weaker.
    rank: int


# Colours sampled from the design supplied 2026-08-18 ("colour change.png").
RECORD = Provenance(
    key="record",
    colour="#70C0A1",
    label="Sourced",
    meaning="county property record (deed), via the property API",
    rank=3,
)
FILE = Provenance(
    key="file",
    colour="#4294F7",
    label="Sourced",
    meaning="the client's credit file, as reported to us",
    rank=2,
)
ESTIMATED = Provenance(
    key="estimated",
    colour="#E6B24C",
    label="Estimated",
    meaning="we did not receive it, so the system filled in a modelled value",
    rank=1,
)
UNAVAILABLE = Provenance(
    key="unavailable",
    colour="#B8BEC7",
    label="Not available",
    meaning="we hold nothing for this field",
    rank=0,
)

ALL = (RECORD, FILE, ESTIMATED, UNAVAILABLE)
BY_KEY = {p.key: p for p in ALL}


def weakest(*provenances):
    """The least trustworthy of several, for a figure computed from them.

    George's decision (comment 17036): "modeled figures should take the
    color". A savings figure built on an estimated rate is an estimate, and
    saying otherwise is the exact failure this ticket exists to stop. The
    alternative -- marking everything computed as estimated -- would paint
    all 225,472 savings figures yellow forever, and reps would stop seeing
    the colour at all.

    Ignores None so a caller can pass a field that simply is not in play.
    With nothing to go on, returns UNAVAILABLE rather than guessing upward.
    """
    known = [p for p in provenances if p is not None]
    if not known:
        return UNAVAILABLE
    return min(known, key=lambda p: p.rank)


# --- Which figure came from where ------------------------------------------
#
# Keyed by the name the template renders (calculated_data.financialData.X).
#
# THREE OF THESE ARE ESTIMATES THE REGISTRY CALLS "bureau". The model's own
# help_text gives them away: property_taxes is "Estimated annual property
# taxes (calculation based on the region/state)", homeowners_insurance_annual
# is "Estimated annual homeowners insurance", and
# installment_estimated_monthly_payment is modelled at 10% over 180 months for
# 122,500 clients. Showing those as received data is precisely the false
# confidence EXSTNGIMPL-315 exists to remove, so they are ESTIMATED here
# regardless of what registry.py says about them.
FIELD_PROVENANCE = {
    # The client's credit file.
    "lender": FILE,
    "mortgageCurrentRate": FILE,
    "mortgageOverallBalance": FILE,
    "mortgageMonthlyPayment": FILE,
    "mortgageHighestBalance": FILE,
    "primaryMortgageBalance": FILE,
    "primaryMortgagePayment": FILE,
    "helocSecondMortgageBalance": FILE,
    "helocSecondMortgageMonthlyPayment": FILE,
    # investmentMortgageBalance/Payment were removed in EXSTNGIMPL-313: they
    # were copies of mortgageHighestBalance/Payment, not a second loan.
    "revolvingDebt": FILE,
    "revolvingDebtMonthlyPayment": FILE,
    "studentLoanBalance": FILE,
    "studentLoanPayment": FILE,
    "installmentDebtWoStudentDebt": FILE,
    "installmentTotalMonthlyPayment": FILE,
    "originalLoanDate": FILE,
    "spouseName": FILE,
    "homeMarketValue": FILE,
    "purchasePrice": FILE,
    # Modelled by us, whatever the registry says.
    "propertyTaxes": ESTIMATED,
    "homeownersInsuranceAnnual": ESTIMATED,
    "installmentEstimatedMonthlyPayment": ESTIMATED,
}

#: Figures the engine computes. Each takes the WEAKEST provenance of the
#: fields it is built from, per George's decision -- not a blanket ESTIMATED.
#:
#: These keys live in calculated_data["calculatedData"], NOT in
#: financialData, while their inputs live in financialData. resolve() takes
#: both for that reason: look the VALUE up in one, the INPUTS in the other.
COMPUTED_FROM = {
    # Rate-driven. For the ~8,043 clients whose rate we filled in, every one
    # of these is our arithmetic on our own assumption.
    "currentBlendedRate": ("mortgageCurrentRate", "mortgageOverallBalance"),
    "effectiveRateWithGoodLoan": ("mortgageCurrentRate",),
    "paymentReduction": ("mortgageCurrentRate", "mortgageMonthlyPayment"),
    # EXSTNGIMPL-377 changed what this figure MEANS, so it changed what it is
    # built from. It was the new loan's own payment -- rate on balance -- and
    # is now that PLUS the debt the loan could not absorb, so the inputs
    # leftoverPayment is built from belong here too. Listing only the first
    # two would let the dot report the total as Sourced while half of it rests
    # on an Estimated input, which is the one thing the dot exists to prevent.
    #
    # No dot moves today: all four are FILE by default and mortgageCurrentRate
    # is the only field with recorded exceptions (8,043 clients, the "-1" rate
    # repair), and it was already listed. This is correct for the day an
    # exception is written against one of the others.
    "newTotalPaymentGoodLoan": (
        "mortgageCurrentRate",
        "mortgageOverallBalance",
        "mortgageMonthlyPayment",
        "installmentTotalMonthlyPayment",
    ),
    # The same total plus the unticked accounts' payments, which come from the
    # same soft-pull rows as totalMonthlyPayment.
    "newTotalMonthlyPayment": (
        "mortgageCurrentRate",
        "mortgageOverallBalance",
        "mortgageMonthlyPayment",
        "installmentTotalMonthlyPayment",
    ),
    # The mortgage-only figure keeps the inputs the total used to have. It is
    # rendered without a dot today; tracked so that stays true if one is added.
    "newMortgagePaymentGoodLoan": ("mortgageCurrentRate", "mortgageOverallBalance"),
    "totalMonthlyPayment": ("mortgageMonthlyPayment", "revolvingDebtMonthlyPayment"),
    "leftoverPayment": ("mortgageMonthlyPayment", "installmentTotalMonthlyPayment"),
    # Tax-driven: property taxes are modelled for every client, so these are
    # estimates for the whole book, not just the repaired cohort.
    "currentYearlyTaxBenefit": ("mortgageCurrentRate", "propertyTaxes"),
    "potentialTaxBenefitsStartingFirstYear": ("mortgageCurrentRate", "propertyTaxes"),
    "monthlyTaxSavings": ("mortgageCurrentRate", "propertyTaxes"),
    "totalMonthlySavingsWithTaxes": (
        "mortgageCurrentRate",
        "mortgageOverallBalance",
        "propertyTaxes",
    ),
    # Projections built on the savings figure inherit from it in turn.
    "savingsInvestedSNP15y": ("mortgageCurrentRate", "mortgageOverallBalance"),
    "savingsInvestedSNP20y": ("mortgageCurrentRate", "mortgageOverallBalance"),
    "savingsInvestedSNP30y": ("mortgageCurrentRate", "mortgageOverallBalance"),
}

#: Computed figures that are an estimate no matter what fed them -- the name
#: says so and the engine models them outright.
ALWAYS_ESTIMATED = ("estimatedAnnualSalary",)


def _is_blank(value):
    """Nothing to show. Note 0 is NOT blank -- a real zero balance is a fact."""
    if value is None:
        return True
    return str(value).strip() in ("", "None", "-")


def resolve(field, financial_data, exceptions=None, calculated=None):
    """The provenance of one rendered field, or None if we do not track it.

    ``exceptions`` maps a field name to a Provenance for THIS client, and
    beats the default. It is how the ~8,043 clients whose mortgage rate we
    filled in ourselves (the "-1" repair) show as Estimated while every other
    client's rate stays Sourced -- same column, different truth per client.

    ``calculated`` is the engine's calculatedData block. Computed figures
    live there while their inputs live in financialData, so a computed
    field's VALUE is looked up in one dict and its INPUTS in the other.

    Returns None for a field this module says nothing about, so a template
    renders no dot at all rather than a confident grey one.
    """
    if financial_data is None:
        return None

    computed = field in COMPUTED_FROM or field in ALWAYS_ESTIMATED
    if field not in FIELD_PROVENANCE and not computed:
        return None

    source_dict = (calculated or {}) if computed else financial_data
    if _is_blank(source_dict.get(field)):
        return UNAVAILABLE

    exceptions = exceptions or {}
    if field in exceptions:
        return exceptions[field]

    if field in ALWAYS_ESTIMATED:
        return ESTIMATED

    if field in COMPUTED_FROM:
        return weakest(
            *(
                resolve(source, financial_data, exceptions, calculated)
                for source in COMPUTED_FROM[field]
            )
        )

    # A deed-filled value outranks the default. financialData carries the
    # marker already: _restore_text_display_fields sets lenderSource="deed"
    # when the bureau had no lender and a name-confirmed record did.
    if field == "lender" and financial_data.get("lenderSource") == "deed":
        return RECORD

    # EXSTNGIMPL-160 part A. The field renders as "Recording Date", and for
    # these clients it no longer holds one. Either we substituted the
    # originated date because the client's balance said the recorded one was
    # wrong, or we hold two dates years apart and cannot tell which is right.
    # Neither is plain sourced data. Derived from the marker rather than a
    # stored exception on purpose: the verdict is recomputed from live figures
    # every time the page is built, so a FieldProvenance row would be stale the
    # moment the balance or the amount changed.
    if field == "originalLoanDate" and financial_data.get("loanDateVerdict") not in (
        None,
        "agree",
    ):
        return ESTIMATED

    return FIELD_PROVENANCE[field]


def exceptions_for(user_id, financial_status_id=None):
    """This client's stored exceptions, as ``{field: Provenance}``.

    Touches the database, unlike the rest of this module. Kept here anyway so
    there is one place to look for "how is provenance decided", with the
    import done locally to keep models out of the import graph.

    Degrades to no exceptions if the table is absent -- the same
    fail-open the ledger uses. A missing table must not take a client's
    profile down; it only means everyone shows their default provenance.
    """
    from django.db.models import Q

    from sales_app.models import FieldProvenance

    try:
        query = Q(user_id=user_id)
        if financial_status_id is not None:
            # A row-scoped exception describes ONE financial_status row. A
            # client can have several and the profile renders only the newest,
            # so an exception written against an older row must not colour the
            # row actually on screen. NULL still means "any row": that is how
            # the original 8,043 were written, and honouring it keeps this a
            # no-op until they are backfilled.
            query &= Q(financial_status_id__isnull=True) | Q(
                financial_status_id=financial_status_id
            )
        rows = FieldProvenance.objects.filter(query).values_list("field_key", "source")
        return {field: BY_KEY[source] for field, source in rows if source in BY_KEY}
    except Exception:  # pragma: no cover -- table missing, see docstring
        return {}


def map_for(
    financial_data,
    calculated=None,
    user_id=None,
    exceptions=None,
    financial_status_id=None,
):
    """Every tracked field's provenance, ready for a template.

    Returns ``{field: Provenance}``, omitting fields this module says nothing
    about so the template can simply test for presence. Pass ``exceptions``
    to skip the query (the census and tests do); pass ``user_id`` to have
    them loaded.

    Pass ``financial_status_id`` as well -- the id of the row being rendered.
    A client can have several rows and the page shows only the newest, so an
    exception recorded against an older row must not colour the newer one.
    """
    if not financial_data:
        return {}
    if exceptions is None:
        exceptions = (
            exceptions_for(user_id, financial_status_id) if user_id is not None else {}
        )

    result = {}
    tracked = list(FIELD_PROVENANCE) + list(COMPUTED_FROM) + list(ALWAYS_ESTIMATED)
    for field in tracked:
        found = resolve(field, financial_data, exceptions, calculated)
        if found is not None:
            result[field] = found
    return result
