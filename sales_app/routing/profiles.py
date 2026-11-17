"""Production profile per loan officer and product (BR-3, EXSTNGIMPL-518).

Pilot: one profile per OM loan officer per product, plus an "all" row, built
from ClosedLoan. Stored in ProductionProfile and rebuilt for the whole
company after every import, so the ranking reads stored inputs.

Definitions (all relative to ``as_of``):
- units / volume: funded loans with a fund date in the last 12 or 24 months.
- trend: funded units in the last 90 days minus the 90 days before.
- specialty: the product's share of the LO's funded units, last 12 months.
- pull-through: funded / (funded + withdrawn + denied) among loans submitted
  in the last 12 months. Loans still in process are left out.
- speed: median days from submit to fund, funded loans in the last 12 months.
- company figures: the same pull-through and speed pooled over every loan of
  the company for that product: the "OM median" the ticket compares against.
- footprint: funded loans in the last 24 months by state and by county, plus
  the LO's licensed states.
"""

import statistics
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction

from sales_app.models import (
    PRODUCT_CHOICES,
    BrokerRep,
    ClosedLoan,
    ProductionProfile,
)

ALL = "all"
PRODUCTS = [code for code, _label in PRODUCT_CHOICES]
RESOLVED = (ClosedLoan.FUNDED, "withdrawn", "denied")


def _ratio(num, den):
    return (
        str((Decimal(num) / Decimal(den)).quantize(Decimal("0.0001"))) if den else None
    )


def _speed(loans):
    days = [
        (ln.funded_on - ln.submitted_on).days
        for ln in loans
        if ln.submitted_on and ln.funded_on and ln.funded_on >= ln.submitted_on
    ]
    return statistics.median(days) if days else None


def _pull_through(loans, start):
    submitted = [ln for ln in loans if ln.submitted_on and ln.submitted_on > start]
    resolved = [ln for ln in submitted if ln.outcome in RESOLVED]
    funded = [ln for ln in resolved if ln.outcome == ClosedLoan.FUNDED]
    return len(resolved), len(funded), _ratio(len(funded), len(resolved))


def build_metrics(loans, all_loans, company_loans, licensed_states, as_of):
    """Metrics for one LO and one product.

    ``loans``: the LO's loans for this product. ``all_loans``: every loan of
    the LO (for specialty). ``company_loans``: the company's loans for this
    product (for the company comparison).
    """
    d12, d24 = as_of - timedelta(days=365), as_of - timedelta(days=730)
    d90, d180 = as_of - timedelta(days=90), as_of - timedelta(days=180)

    def funded_between(rows, start, end=as_of):
        return [
            ln
            for ln in rows
            if ln.outcome == ClosedLoan.FUNDED
            and ln.funded_on
            and start < ln.funded_on <= end
        ]

    f12, f24 = funded_between(loans, d12), funded_between(loans, d24)
    resolved, funded, pull = _pull_through(loans, d12)
    _cr, _cf, company_pull = _pull_through(company_loans, d12)
    states, counties = {}, {}
    for ln in f24:
        states[ln.state] = states.get(ln.state, 0) + 1
        if ln.county:
            key = f"{ln.state}:{ln.county}"
            counties[key] = counties.get(key, 0) + 1
    last = max((ln.funded_on for ln in f24), default=None)
    return {
        "units_12m": len(f12),
        "volume_12m": str(sum((ln.amount for ln in f12), Decimal("0.00"))),
        "units_24m": len(f24),
        "volume_24m": str(sum((ln.amount for ln in f24), Decimal("0.00"))),
        "units_last_90d": len(funded_between(loans, d90)),
        "units_prior_90d": len(funded_between(loans, d180, d90)),
        "specialty_share": _ratio(len(f12), len(funded_between(all_loans, d12))),
        "resolved_12m": resolved,
        "funded_of_submitted_12m": funded,
        "pull_through": pull,
        "median_submit_to_fund_days": _speed(f12),
        "company_pull_through": company_pull,
        "company_median_submit_to_fund_days": _speed(
            funded_between(company_loans, d12)
        ),
        "states": dict(sorted(states.items())),
        "counties": dict(sorted(counties.items())),
        "licensed_states": list(licensed_states),
        "last_funded_on": last.isoformat() if last else None,
    }


def recompute_profiles(broker_company, as_of=None):
    """Rebuild every stored profile of the company's loan officers; return the count."""
    as_of = as_of or date.today()
    loans = list(
        ClosedLoan.objects.filter(
            broker_company=broker_company, broker_rep__isnull=False
        )
    )
    by_rep, by_product = {}, {}
    for ln in loans:
        by_rep.setdefault(ln.broker_rep_id, []).append(ln)
        by_product.setdefault(ln.product, []).append(ln)
    rows = []
    for rep in BrokerRep.objects.filter(broker_company=broker_company):
        mine = by_rep.get(rep.pk, [])
        for product in [ALL] + PRODUCTS:
            subset = (
                mine if product == ALL else [ln for ln in mine if ln.product == product]
            )
            if product != ALL and not subset:
                continue
            company = loans if product == ALL else by_product.get(product, [])
            rows.append(
                ProductionProfile(
                    broker_company=broker_company,
                    broker_rep=rep,
                    product=product,
                    as_of=as_of,
                    metrics=build_metrics(
                        subset, mine, company, rep.licensed_states, as_of
                    ),
                )
            )
    with transaction.atomic():
        ProductionProfile.objects.filter(broker_company=broker_company).delete()
        ProductionProfile.objects.bulk_create(rows)
    return len(rows)


def profile_for(rep, product):
    """The stored profile for one LO and product, or None."""
    return ProductionProfile.objects.filter(broker_rep=rep, product=product).first()
