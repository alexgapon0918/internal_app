"""DTC / relationship / hybrid classifier for loan officers (BR-6, EXSTNGIMPL-522).

Rules first, from production signals in the LO's last 24 months of loans:

| Signal                         | Points toward DTC (+) or relationship (-)      |
|--------------------------------|-----------------------------------------------|
| Refinance share of fundings    | >= 80%: +2, >= 60%: +1, <= 40%: -2, else 0     |
| Spread of closings             | 3+ states: +1; one county holds 60%+: -1       |
| Licensed states                | 4+: +1; exactly 1: -1                          |
| Repeat referral partners       | not on OM's tape yet: no points                |

+2 or more is DTC, -2 or less is relationship, and anything between is
hybrid when there are at least 10 fundings, unclear otherwise. Confidence
grows with the size of the lean and the amount of data; below
CONFIDENCE_FLOOR the label is stored as "unclear", never guessed.

Only unclear cases go to Jev, and only when settings.ROUTING_JEV_ENABLED is
true and a TYPESAFE_API_KEY is configured (neither is, tonight). Jev answers
one Choice question (dtc / relationship / hybrid / unclear) from a
production summary, server-side. A Jev answer below the floor stays unclear.

An override by the broker owner, an AE or an admin always wins, and rules or
Jev never replace it. Every change, whatever its source, is logged in
ChannelLabelLog with who, when, the old and new label.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction

from sales_app.models import BrokerRep, ChannelLabelLog, ClosedLoan

logger = logging.getLogger(__name__)

CONFIDENCE_FLOOR = Decimal("0.60")
JEV_URL = "https://api.typesafe.ai/v1/systemone"
JEV_MODEL = "jev-latest"
LABELS = ("dtc", "relationship", "hybrid", "unclear")
REFINANCE_PURPOSES = {"rate_term", "cash_out"}
REFINANCE_PRODUCTS = {
    "va_cash_out",
    "fha_cash_out",
    "va_irrrl",
    "conventional_cash_out",
}


def production_signals(rep, as_of=None):
    """The numbers the rules use, from the LO's funded loans in 24 months."""
    as_of = as_of or date.today()
    loans = list(
        ClosedLoan.objects.filter(
            broker_rep=rep,
            outcome=ClosedLoan.FUNDED,
            funded_on__gt=as_of - timedelta(days=730),
            funded_on__lte=as_of,
        )
    )
    n = len(loans)
    refi = sum(
        1
        for ln in loans
        if ln.purpose in REFINANCE_PURPOSES or ln.product in REFINANCE_PRODUCTS
    )
    counties = {}
    for ln in loans:
        key = f"{ln.state}:{ln.county}"
        counties[key] = counties.get(key, 0) + 1
    return {
        "fundings_24m": n,
        "refinance_share": round(refi / n, 4) if n else None,
        "states_closed": len({ln.state for ln in loans}),
        "top_county_share": round(max(counties.values()) / n, 4) if n else None,
        "licensed_states": len(rep.licensed_states or []),
    }


def classify_by_rules(signals):
    """(label, confidence as Decimal, points) from production signals."""
    n = signals["fundings_24m"]
    if n < 5:
        return "unclear", Decimal("0.00"), 0
    points = 0
    refi = signals["refinance_share"]
    if refi >= 0.8:
        points += 2
    elif refi >= 0.6:
        points += 1
    elif refi <= 0.4:
        points -= 2
    if signals["states_closed"] >= 3:
        points += 1
    if signals["top_county_share"] >= 0.6:
        points -= 1
    if signals["licensed_states"] >= 4:
        points += 1
    elif signals["licensed_states"] == 1:
        points -= 1

    data = min(Decimal("0.15"), Decimal(n) / Decimal(200))
    if points >= 2:
        label = "dtc"
    elif points <= -2:
        label = "relationship"
    else:
        label = "hybrid" if n >= 10 else "unclear"
    lean = Decimal(min(abs(points), 4)) * Decimal("0.08")
    confidence = (Decimal("0.45") + lean + data).quantize(Decimal("0.001"))
    if label == "hybrid":
        confidence = (Decimal("0.55") + data).quantize(Decimal("0.001"))
    confidence = min(confidence, Decimal("0.95"))
    if confidence < CONFIDENCE_FLOOR:
        label = "unclear"
    return label, confidence, points


def jev_enabled():
    return bool(getattr(settings, "ROUTING_JEV_ENABLED", False)) and bool(
        getattr(settings, "TYPESAFE_API_KEY", "")
    )


def jev_classify(summary_text):
    """Ask Jev one Choice question; return (label, confidence) or None on failure.

    Server-side only. The API key goes in the Authorization header and is never
    logged or returned; a failure is logged by type only.
    """
    body = {
        "model": JEV_MODEL,
        "state": summary_text,
        "questions": {
            "channel": {
                "type": "choice",
                "instructions": (
                    "How does this mortgage loan officer mainly win business, "
                    "judging from the production summary?"
                ),
                "criteria": {
                    "dtc": "Direct to consumer: mostly refinances from leads, "
                    "online or call-center, spread across many states.",
                    "relationship": "Referral relationships with realtors and "
                    "builders: mostly purchases, close to a home market.",
                    "hybrid": "A real mix of both.",
                    "unclear": "The summary does not show which.",
                },
            }
        },
    }
    try:
        response = requests.post(
            JEV_URL,
            json=body,
            headers={"Authorization": f"Bearer {settings.TYPESAFE_API_KEY}"},
            timeout=10,
        )
        response.raise_for_status()
        answer = response.json()["answers"]["channel"]
        label = answer["choice"]
        confidence = Decimal(str(answer["confidence"])).quantize(Decimal("0.001"))
    except Exception as exc:  # noqa: BLE001 - any failure leaves the label unclear
        logger.warning("Jev channel classification failed: %s", type(exc).__name__)
        return None
    if label not in LABELS:
        return None
    return label, confidence


def summary_text(rep, signals):
    """The production summary Jev reads. No borrower data; the LO by role only."""
    refi = signals["refinance_share"]
    return (
        f"Loan officer production, last 24 months: {signals['fundings_24m']} funded "
        f"loans; {round(100 * refi) if refi is not None else 'unknown'}% refinances; "
        f"closings in {signals['states_closed']} state(s); the busiest county holds "
        f"{round(100 * (signals['top_county_share'] or 0))}% of closings; licensed in "
        f"{signals['licensed_states']} state(s)."
    )


def _apply(
    unit, label, source, confidence, actor_user_id=None, actor_username="", note=""
):
    """Set the label and log the change (only when something changed)."""
    fields = ["channel_type", "channel_source", "channel_confidence"]
    unit.refresh_from_db(fields=fields)  # log the stored label, not a stale copy
    old = (unit.channel_type, unit.channel_source, unit.channel_confidence)
    new = (label, source, confidence)
    if old == new:
        return False
    with transaction.atomic():
        unit.channel_type, unit.channel_source, unit.channel_confidence = new
        unit.save(update_fields=fields)
        ChannelLabelLog.objects.create(
            broker_rep=unit if isinstance(unit, BrokerRep) else None,
            broker_company=None if isinstance(unit, BrokerRep) else unit,
            old_type=old[0],
            old_source=old[1],
            old_confidence=old[2],
            new_type=label,
            new_source=source,
            new_confidence=confidence,
            actor_user_id=actor_user_id,
            actor_username=actor_username,
            note=note,
        )
    return True


def classify_rep(rep, as_of=None):
    """Classify one LO by rules, then Jev if still unclear. Overrides are kept."""
    rep.refresh_from_db(fields=["channel_type", "channel_source"])
    if rep.channel_source == "override":
        return rep.channel_type
    signals = production_signals(rep, as_of)
    label, confidence, _points = classify_by_rules(signals)
    source = "rules"
    if label == "unclear" and jev_enabled() and signals["fundings_24m"] > 0:
        answer = jev_classify(summary_text(rep, signals))
        if answer is not None:
            jev_label, jev_confidence = answer
            source, confidence = "jev", jev_confidence
            label = jev_label if jev_confidence >= CONFIDENCE_FLOOR else "unclear"
    _apply(rep, label, source, confidence)
    return label


def classify_company(broker_company, as_of=None):
    """Classify every active LO of a company; return {rep_id: label}."""
    return {
        rep.pk: classify_rep(rep, as_of)
        for rep in BrokerRep.objects.filter(broker_company=broker_company, active=True)
    }


def override_label(unit, label, user, note=""):
    """Record a manager's override (always confidence 1, source "override")."""
    if label not in LABELS:
        raise ValueError(f"Unknown channel type {label!r}.")
    return _apply(
        unit,
        label,
        "override",
        Decimal("1.000"),
        actor_user_id=user.pk,
        actor_username=user.get_username(),
        note=note,
    )
