"""A client's property tax, from the county record rather than our estimate.

EXSTNGIMPL-312. The ticket asks for three things: how much a client's
property tax has already gone up, whether another rise is coming, and when.
Only the groundwork for the first is buildable today, and this module is
deliberately shaped around what the data actually supports.

WHAT WE HAVE, MEASURED 2026-09-24 against the live database
-----------------------------------------------------------
The Portal already shows every client a "Property taxes" figure. That number
is ``financial_status.property_taxes``, whose own help_text calls it
"Estimated annual property taxes (calculation based on the region/state)" --
a model output, which is why provenance.py marks it ESTIMATED regardless of
what the completeness registry says. It has no year attached and nothing to
compare against.

Separately, every PropertyDetail response we buy carries a ``taxInfo`` block
with twelve fields, of which we previously stored none as columns. The raw
payload was kept whole (PropertyRecord.payload, "so a new field is a
migration, not a re-fetch"), so this module is reading data we already paid
for -- it costs no new vendor calls.

    property_records rows              1,083
      taxInfo.taxAmount present        1,039
      taxInfo.year present             1,069
      taxInfo.assessedValue present    1,066

THE TAX YEAR IS NOT ALWAYS THIS YEAR. Across those rows: 2026 x95,
2025 x792, 2024 x140, 2023 x32, 2022 x1, 2019 x9. Nine clients' most recent
county reading is seven years old. A figure shown without its year would be
presented as current for all of them, so ``tax_snapshot`` refuses to return
an amount it cannot date -- see ``TaxSnapshot.available``.

WHAT WE DO NOT HAVE: THE INCREASE, AND THE FORECAST
---------------------------------------------------
Each report is a single snapshot of one year. There is no history in it, and
nothing anyone sends us carries a next-reassessment date; counties reassess
on schedules that differ by jurisdiction. Zaur, on the ticket: "Any timing or
dollar amount we showed would be made up... I'd rather not show a client
'your tax may go up in 6 months' when we'd be guessing, that's a number
they'd plan their budget around."

So ``tax_increase`` below is written, tested, and returns None for every
client we currently hold -- because two readings in two different tax years
is what it requires and nobody has two. That is the honest state, and the
function exists now so that the day the second reading lands (see
PropertyTaxReading in models.py) the answer appears without new logic.

Two tempting comparisons are wrong and are NOT made here:

* report minus estimate. The estimate is a regional model, not last year's
  bill. Subtracting them yields a "$0 increase" for most clients and a
  meaningless one for the rest; it measures our model's error, not the
  county's assessment.
* one financial_status row minus an older one. ~3,271 clients have more than
  one row, but those are re-imports of the same estimate, not annual
  readings -- Zaur measured a third of them going DOWN, which county tax
  bills do not do. Re-import noise, not a trend.

REUSE
-----
Nothing here imports Django views, templates or request objects, so the
Dashboard and the Book (follow-up tickets named in the AC) call the same
functions the Portal does. The only Django dependency is the model import
inside ``readings_for``, which the pure-calculation entry points avoid.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MONTHS_IN_YEAR = 12

#: Relative to payload["data"], matching the deed_path convention in
#: sales_app/completeness/deed.py and completeness/registry.py.
TAX_INFO_PATH = "taxInfo"

#: taxInfo key -> what we call it. The vendor sends twelve fields; these are
#: the ones with a defined meaning for this feature. The rest stay in
#: PropertyRecord.payload and are one dict lookup away if a later ticket
#: wants them.
TAX_FIELDS = {
    "taxAmount": "annual_amount",
    "year": "tax_year",
    "assessedValue": "assessed_value",
    "assessmentYear": "assessment_year",
    "marketValue": "market_value",
    "taxDelinquentYear": "delinquent_year",
}


def _clean_decimal(value):
    """A money figure, or None. Never raises on vendor junk."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite():
        return None
    return amount


def _clean_year(value):
    """A four-digit year, or None.

    Range-checked rather than merely int-parsed: taxInfo.year has been seen
    as 0 on empty parcels, and a year of 0 would sort as the oldest reading
    forever and silently win the "most recent" comparison in trend().
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        year = int(Decimal(text))
    except (InvalidOperation, ValueError):
        return None
    if not 1900 <= year <= 2200:
        return None
    return year


def _root_data(payload):
    if not isinstance(payload, dict):
        return None
    return payload.get("data")


def read_tax_info(payload):
    """The taxInfo block of one PropertyDetail payload, or None.

    Fails closed on every shape the vendor could hand back -- not a dict, no
    "data", no "taxInfo", taxInfo not a dict -- because a caller reading a
    vendor payload cannot assume any of it is shaped the way it expects.
    This mirrors deed.read_path's behaviour on purpose.
    """
    data = _root_data(payload)
    if not isinstance(data, dict):
        return None
    info = data.get(TAX_INFO_PATH)
    return info if isinstance(info, dict) else None


def extract_tax(payload):
    """Every declared tax field out of one payload, coerced.

    Always returns every declared key, even when absent, so a caller can
    never mistake "never attempted" for "the vendor had no value" -- the
    same contract extract_deed() keeps.
    """
    info = read_tax_info(payload) or {}
    result = {}
    for vendor_key, column in TAX_FIELDS.items():
        raw = info.get(vendor_key)
        if column in ("tax_year", "assessment_year", "delinquent_year"):
            result[column] = _clean_year(raw)
        else:
            result[column] = _clean_decimal(raw)
    return result


def monthly(annual):
    """The monthly share of an annual tax bill, to the cent.

    ROUND_HALF_UP rather than Decimal's banker's default, because this is
    money shown to a client beside an annual figure they can divide
    themselves.
    """
    amount = _clean_decimal(annual)
    if amount is None:
        return None
    return (amount / MONTHS_IN_YEAR).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class TaxSnapshot:
    """One county tax reading, ready to render.

    ``available`` is the single thing a template needs to ask. It is False
    unless we have BOTH an amount and the year it belongs to: an undated
    figure reads as this year's bill, and for the clients whose latest
    county reading is from 2019 that would be wrong by six assessments.
    """

    annual_amount: Decimal = None
    monthly_amount: Decimal = None
    tax_year: int = None
    assessed_value: Decimal = None
    assessment_year: int = None
    market_value: Decimal = None
    #: Only ever populated by tax_snapshot(), which reads a payload.
    #: tax_for_client() leaves it None because PropertyTaxReading does not
    #: store it -- nothing renders delinquency yet, and a field that is
    #: silently None on one of two paths is how a future reader concludes
    #: "not delinquent" from "not recorded".
    delinquent_year: int = None

    @property
    def available(self):
        return self.annual_amount is not None and self.tax_year is not None


def tax_snapshot(payload):
    """The client's current county tax reading from a stored payload.

    Returns a TaxSnapshot whose ``available`` is False rather than None, so
    a caller that forgets to check gets an empty render instead of an
    AttributeError.
    """
    fields = extract_tax(payload)
    annual = fields["annual_amount"]
    # A zero bill is a real fact (exemptions exist) and is kept; only a
    # missing one is dropped. Negative is vendor junk.
    if annual is not None and annual < 0:
        annual = None
    return TaxSnapshot(
        annual_amount=annual,
        monthly_amount=monthly(annual),
        tax_year=fields["tax_year"],
        assessed_value=fields["assessed_value"],
        assessment_year=fields["assessment_year"],
        market_value=fields["market_value"],
        delinquent_year=fields["delinquent_year"],
    )


@dataclass(frozen=True)
class TaxIncrease:
    """How much a client's property tax rose between two county readings."""

    annual_change: Decimal
    monthly_change: Decimal
    from_year: int
    to_year: int
    from_amount: Decimal
    to_amount: Decimal

    @property
    def years_apart(self):
        return self.to_year - self.from_year

    @property
    def rose(self):
        return self.annual_change > 0

    @property
    def unchanged(self):
        """The county reassessed and the bill did not move.

        A real and reportable outcome, and distinct from "we do not know":
        the template said "Down $0.00" for it (review of #405).
        """
        return self.annual_change == 0

    @property
    def monthly_size(self):
        """The monthly change as a magnitude. `rose` carries the direction,
        so the figure must not carry a second minus sign -- the template
        rendered a fall as "Down $-25.00/mo"."""
        return abs(self.monthly_change)

    @property
    def annual_size(self):
        return abs(self.annual_change)


def tax_increase(readings):
    """The change between a client's two most recent county tax years.

    ``readings`` is any iterable of objects carrying ``tax_year`` and
    ``annual_amount`` -- PropertyTaxReading rows, or plain tuples in a test.

    Returns None, not a zero, when there is nothing to compare. THIS IS THE
    ANSWER FOR EVERY CLIENT TODAY: we hold exactly one county reading per
    client, because PropertyRecord keeps one row per client and overwrites
    it in place on every refresh. PropertyTaxReading was added by this ticket
    to stop that erasure; the first real comparison becomes possible roughly
    a year from the first reading, which is the fastest honest path Zaur
    identified that costs nothing.

    Readings are keyed by tax year, and two readings from the SAME tax year
    are one fact observed twice, never a change -- that is precisely the
    re-import noise that made the financial_status comparison unusable.
    """
    dated = []
    for reading in readings or ():
        year = _clean_year(getattr(reading, "tax_year", None))
        amount = _clean_decimal(getattr(reading, "annual_amount", None))
        if year is not None and amount is not None:
            dated.append((year, amount))
    if len(dated) < 2:
        return None

    # Collapse to one amount per year. PropertyTaxReading is UNIQUE on
    # (user_id, tax_year), so the database cannot produce a duplicate year --
    # only a caller passing raw tuples can, and for those the highest amount
    # for a year wins by sort order. Collapsing FIRST is what makes two
    # readings of the same year a non-event rather than a change.
    by_year = dict(sorted(dated))
    if len(by_year) < 2:
        return None

    years = sorted(by_year)
    from_year, to_year = years[-2], years[-1]
    from_amount, to_amount = by_year[from_year], by_year[to_year]
    change = to_amount - from_amount
    return TaxIncrease(
        annual_change=change,
        monthly_change=monthly(change),
        from_year=from_year,
        to_year=to_year,
        from_amount=from_amount,
        to_amount=to_amount,
    )


# --- Database-facing helpers ------------------------------------------------
#
# Everything above is pure. These two touch the ORM and are what the Portal,
# the Dashboard and the Book call.


#: Outcomes whose payload describes the client's actual parcel. ERROR is a
#: failed call, not an answer; NOT_FOUND has no parcel to read a figure off.
#: NO_MORTGAGE counts: a client who owns outright still pays property tax.
TAXABLE_OUTCOMES = ("hit", "no_mortgage")


def record_reading(record, observed_at=None):
    """Persist the county tax reading in one PropertyRecord, if it has one.

    Keyed on (user_id, tax_year, address_used), so re-fetching a client whose
    county has not reassessed updates the existing row instead of
    manufacturing a second data point. That idempotency is the whole design:
    without it, every rep who opens a property page would add a "reading" and
    the trend would be an artefact of how often a client got looked at.

    Takes the RECORD rather than (user_id, payload) so the gate below cannot
    be applied on one call path and forgotten on the other -- the store hook
    and the backfill command both reach the county's figure through here
    (review of #405).

    Refuses to save unless the record is one we would show the client:

    * the outcome describes their actual parcel, and
    * ``name_confirmed`` -- the same gate that stops one household's deed
      data landing on another's profile. A tax figure is an attribute of a
      PARCEL, so an unconfirmed name means we are not sure the parcel is
      theirs, and a neighbour's bill stored today is a fake increase next
      year.

    Returns the row, or None when the record is not one to trust or the
    payload carries no dated amount.
    """
    from django.utils import timezone

    from sales_app.models import PropertyTaxReading

    outcome = getattr(record, "outcome", None)
    if outcome not in TAXABLE_OUTCOMES:
        return None
    if not getattr(record, "name_confirmed", False):
        return None
    address_used = (getattr(record, "address_used", "") or "").strip()
    if not address_used:
        # Without the address the reading cannot be tied to a house, and an
        # untied reading is exactly what produces a fake increase later.
        return None

    snapshot = tax_snapshot(getattr(record, "payload", None))
    if not snapshot.available:
        return None

    reading, _created = PropertyTaxReading.objects.update_or_create(
        user_id=record.user_id,
        tax_year=snapshot.tax_year,
        address_used=address_used,
        defaults={
            "annual_amount": snapshot.annual_amount,
            "assessed_value": snapshot.assessed_value,
            "assessment_year": snapshot.assessment_year,
            "market_value": snapshot.market_value,
            "observed_at": observed_at or timezone.now(),
        },
    )
    return reading


def current_address_for(user_id):
    """The address the client's current PropertyRecord was read from.

    One row per client, overwritten on every refresh, so this is "the house
    we believe they live in now". None when there is no usable record.
    """
    from sales_app.models import PropertyRecord

    return (
        PropertyRecord.objects.filter(
            user_id=user_id,
            name_confirmed=True,
            outcome__in=TAXABLE_OUTCOMES,
        )
        .values_list("address_used", flat=True)
        .first()
    )


def readings_for(user_id, address_used=None):
    """County tax readings for ONE house, oldest year first.

    Scoped to the client's current property (review of #405). A client who
    moved has readings for two houses, and comparing across them would report
    a tax "increase" that is really a change of address -- the move is
    invisible in the figures, so the number looks ordinary and wrong.

    Returns an empty list when we cannot say which house is theirs, rather
    than falling back to every reading: no answer beats a confident one built
    from two parcels.
    """
    from sales_app.models import PropertyTaxReading

    address = address_used if address_used is not None else current_address_for(user_id)
    if not address:
        return []
    return list(
        PropertyTaxReading.objects.filter(
            user_id=user_id, address_used=address
        ).order_by("tax_year")
    )


def tax_for_client(user_id):
    """The Portal/Dashboard/Book entry point: current reading and any trend.

    ``increase`` is None for every client today and the template must treat
    that as "we do not know", never as "it did not go up".

    ``forecast`` is deliberately absent. The ticket asks for "whether another
    increase is expected" with an estimated date and amount; no source we
    hold or can buy from the current provider carries a reassessment
    schedule, so any value here would be invented. It is left out rather
    than stubbed so that nothing downstream can start rendering a placeholder
    as a fact.
    """
    readings = readings_for(user_id)
    current = readings[-1] if readings else None
    return {
        "snapshot": TaxSnapshot(
            annual_amount=current.annual_amount if current else None,
            monthly_amount=monthly(current.annual_amount) if current else None,
            tax_year=current.tax_year if current else None,
            assessed_value=current.assessed_value if current else None,
            assessment_year=current.assessment_year if current else None,
            market_value=current.market_value if current else None,
        ),
        "increase": tax_increase(readings),
        "readings": readings,
    }
