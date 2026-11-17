"""Fit score: six weighted dimensions with top-three reasons (BR-5, EXSTNGIMPL-521).

``score_campaign(campaign)`` works out each eligible loan officer's six
dimension scores (0-100) and the numbers behind them once, and stores them in
CampaignScore. ``rank(campaign, weights)`` only combines stored scores with
weights, so moving a weight re-ranks without recomputing any input.

| Dimension      | Score (0-100)                                                      |
|----------------|--------------------------------------------------------------------|
| track_record   | target-product units (recency-weighted) and volume, last 12 months,|
|                | relative to the best eligible LO                                   |
| specialty      | the product's share of the LO's funded units                       |
| geography      | share of the LO's 24-month closings in the target states/counties  |
| execution      | pull-through, and speed against the company median                 |
| channel_fit    | DTC fits a refinance push; relationship fits a purchase push       |
| momentum       | last 90 days' units against the 90 days before                     |

A dimension with nothing to measure (no geography on the campaign, no
resolved loans) is left out and the weights of the rest are rescaled.

An LO with fewer than BUILDING_UNITS target-product closings in 12 months is
"building": listed after the ranked LOs, never ranked among them.

Inputs are production figures (ProductionProfile), licensed states and the
channel label only. No demographic, protected-class or proxy data is read
here; BR-11 has a test that fails if any reaches scoring.
"""

from dataclasses import dataclass, field

from django.db import transaction

from sales_app.models import (
    PRODUCT_LABELS,
    CampaignScore,
    ProductionProfile,
    RoutingWeightChange,
)
from sales_app.routing.licensing import campaign_candidates, target_states

DEFAULT_WEIGHTS = {
    "track_record": 30,
    "specialty": 15,
    "geography": 20,
    "execution": 15,
    "channel_fit": 10,
    "momentum": 10,
}
DIMENSIONS = tuple(DEFAULT_WEIGHTS)
BUILDING_UNITS = 5
#: Products that are refinances: a refinance push favours DTC loan officers.
REFINANCE_PRODUCTS = {
    "va_cash_out",
    "fha_cash_out",
    "va_irrrl",
    "conventional_cash_out",
    "second_lien",
}
CHANNEL_FIT = {
    True: {"dtc": 100, "hybrid": 70, "relationship": 40, "unclear": 50},
    False: {"dtc": 40, "hybrid": 70, "relationship": 100, "unclear": 50},
}
CHANNEL_WORDS = {
    "dtc": "Direct-to-consumer",
    "relationship": "Relationship",
    "hybrid": "Hybrid",
}


class WeightError(ValueError):
    pass


def current_default_weights():
    """The newest admin-applied weights (BR-12), else DEFAULT_WEIGHTS."""
    latest = RoutingWeightChange.objects.first()
    return dict(latest.new_weights) if latest else dict(DEFAULT_WEIGHTS)


def normalize_weights(weights=None):
    """Current defaults overlaid with ``weights``; refuses unknown keys or bad values."""
    merged = current_default_weights()
    for key, value in (weights or {}).items():
        if key not in DEFAULT_WEIGHTS:
            raise WeightError(f"Unknown dimension {key!r}.")
        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise WeightError(f"Weight for {key} is not a number.") from exc
        if value < 0:
            raise WeightError(f"Weight for {key} is negative.")
        merged[key] = value
    if sum(merged.values()) <= 0:
        raise WeightError("At least one weight must be above zero.")
    return merged


def _f(text):
    return float(text) if text is not None else None


def _clamp(value):
    return max(0.0, min(100.0, value))


def _recency_units(m):
    last, prior = m.get("units_last_90d", 0), m.get("units_prior_90d", 0)
    rest = max(0, m.get("units_12m", 0) - last - prior)
    return last * 1.0 + prior * 0.75 + rest * 0.5


def _facts(campaign, product_metrics, all_metrics, channel_type):
    """The numbers one LO's scores and reasons are built from."""
    states = target_states(campaign)
    counties = list(campaign.counties or [])
    if counties:
        spread = all_metrics.get("counties", {})
        in_target = sum(spread.get(c, 0) for c in counties)
        area = ", ".join(c.split(":", 1)[1] for c in counties[:3])
    elif states:
        spread = all_metrics.get("states", {})
        in_target = sum(spread.get(s, 0) for s in states)
        area = "/".join(states)
    else:
        spread, in_target, area = {}, 0, ""
    total = sum(spread.values()) if spread else 0
    m = product_metrics
    return {
        "product": campaign.product,
        "units_12m": m.get("units_12m", 0),
        "volume_12m": m.get("volume_12m", "0.00"),
        "recency_units": _recency_units(m),
        "specialty_share": _f(m.get("specialty_share")),
        "geo_area": area,
        "geo_share": (
            (in_target / total) if (area and total) else (0.0 if area else None)
        ),
        "pull_through": _f(m.get("pull_through")),
        "company_pull_through": _f(m.get("company_pull_through")),
        "days": m.get("median_submit_to_fund_days"),
        "company_days": m.get("company_median_submit_to_fund_days"),
        "channel_type": channel_type,
        "units_last_90d": m.get("units_last_90d", 0),
        "units_prior_90d": m.get("units_prior_90d", 0),
        "last_funded_on": all_metrics.get("last_funded_on"),
    }


def _dimensions(facts, best_units, best_volume, refinance):
    """Six 0-100 scores, or None where there is nothing to measure."""
    volume = float(facts["volume_12m"])
    track = 100 * (
        0.5 * (facts["recency_units"] / best_units if best_units else 0)
        + 0.5 * (volume / best_volume if best_volume else 0)
    )
    parts = []
    if facts["pull_through"] is not None:
        parts.append(100 * facts["pull_through"])
    if facts["days"] and facts["company_days"]:
        parts.append(_clamp(100 * facts["company_days"] / facts["days"]))
    last, prior = facts["units_last_90d"], facts["units_prior_90d"]
    return {
        "track_record": round(_clamp(track), 1),
        "specialty": round(100 * (facts["specialty_share"] or 0), 1),
        "geography": (
            None if facts["geo_share"] is None else round(100 * facts["geo_share"], 1)
        ),
        "execution": round(sum(parts) / len(parts), 1) if parts else None,
        "channel_fit": float(CHANNEL_FIT[refinance].get(facts["channel_type"], 50)),
        "momentum": round(_clamp(50 + 50 * (last - prior) / max(last, prior, 1)), 1),
    }


def score_campaign(campaign):
    """Compute and store every eligible LO's dimension scores; return the count."""
    eligible, _excluded = campaign_candidates(campaign)
    profiles = {
        (p.broker_rep_id, p.product): p.metrics
        for p in ProductionProfile.objects.filter(
            broker_rep__in=eligible, product__in=[campaign.product, "all"]
        )
    }
    facts = {
        rep.pk: _facts(
            campaign,
            profiles.get((rep.pk, campaign.product), {}),
            profiles.get((rep.pk, "all"), {}),
            rep.channel_type,
        )
        for rep in eligible
    }
    best_units = max((f["recency_units"] for f in facts.values()), default=0)
    best_volume = max((float(f["volume_12m"]) for f in facts.values()), default=0)
    refinance = campaign.product in REFINANCE_PRODUCTS
    rows = [
        CampaignScore(
            campaign=campaign,
            broker_rep=rep,
            dimensions=_dimensions(facts[rep.pk], best_units, best_volume, refinance),
            facts=facts[rep.pk],
            building=facts[rep.pk]["units_12m"] < BUILDING_UNITS,
        )
        for rep in eligible
    ]
    with transaction.atomic():
        CampaignScore.objects.filter(campaign=campaign).delete()
        CampaignScore.objects.bulk_create(rows)
    return len(rows)


def fit_score(dimensions, weights):
    """Weighted average of the dimensions that apply, 0-100, one decimal."""
    used = {k: w for k, w in weights.items() if dimensions.get(k) is not None and w > 0}
    total = sum(used.values())
    if not total:
        return 0.0
    return round(sum(dimensions[k] * w for k, w in used.items()) / total, 1)


def _pct(x):
    return f"{round(100 * x)}%"


def reason_text(dimension, facts, company_short):
    label = PRODUCT_LABELS.get(facts["product"], facts["product"])
    if not label.split()[0].isupper():  # "Second lien" -> "second lien"; "FHA" stays
        label = label[0].lower() + label[1:]
    if dimension == "track_record":
        units = facts["units_12m"]
        return f"{units} {label}{'' if units == 1 else 's'} in 12 months"
    if dimension == "specialty":
        return f"{_pct(facts['specialty_share'] or 0)} of closings are {label}"
    if dimension == "geography":
        return f"{_pct(facts['geo_share'] or 0)} of closings in {facts['geo_area']}"
    if dimension == "execution":
        if (
            facts["pull_through"] is not None
            and facts["company_pull_through"] is not None
        ):
            return (
                f"pull-through {_pct(facts['pull_through'])} vs "
                f"{_pct(facts['company_pull_through'])} {company_short} median"
            )
        if facts["pull_through"] is not None:
            return f"pull-through {_pct(facts['pull_through'])}"
        return f"{facts['days']:g} days submit to fund vs {facts['company_days']:g} {company_short} median"
    if dimension == "channel_fit":
        if (
            facts["channel_type"] not in CHANNEL_WORDS
            or facts["channel_type"] == "unclear"
        ):
            return "channel type not classified yet"
        push = "refinance" if facts["product"] in REFINANCE_PRODUCTS else "purchase"
        return f"{CHANNEL_WORDS[facts['channel_type']]} loan officer, {push} push"
    return (
        f"{facts['units_last_90d']} closings in the last 90 days vs "
        f"{facts['units_prior_90d']} the 90 before"
    )


def _informative(dimension, facts):
    if dimension == "channel_fit":
        return (
            facts["channel_type"] in CHANNEL_WORDS
            and facts["channel_type"] != "unclear"
        )
    if dimension == "momentum":
        return bool(facts["units_last_90d"] or facts["units_prior_90d"])
    return True


@dataclass
class RankedRow:
    rep_id: int
    name: str
    nmls_id: str
    fit_score: float
    rank: int | None
    building: bool
    reasons: list
    dimensions: dict
    channel_type: str
    last_funded_on: str | None
    licensed_states: list = field(default_factory=list)


@dataclass
class Ranking:
    weights: dict
    ranked: list  # proven LOs first (rank 1..n), then building LOs (rank None)
    excluded: list  # [{"rep_id", "name", "reason"}]


def rank(campaign, weights=None):
    """Rank a campaign's eligible LOs with ``weights`` (default: the campaign's).

    Reads stored scores; scores the campaign first only if it never was.
    Deterministic: ties break on track record, then name, then id.
    """
    weights = normalize_weights(weights if weights is not None else campaign.weights)
    scores = list(
        CampaignScore.objects.filter(campaign=campaign).select_related("broker_rep")
    )
    if not scores:
        score_campaign(campaign)
        scores = list(
            CampaignScore.objects.filter(campaign=campaign).select_related("broker_rep")
        )
    company_short = (
        campaign.broker_company.name.split()[0]
        if campaign.broker_company_id
        else "company"
    )
    rows = []
    for s in scores:
        rep = s.broker_rep
        contributions = sorted(
            (
                (-(weights[d] * s.dimensions[d]), DIMENSIONS.index(d), d)
                for d in DIMENSIONS
                if s.dimensions.get(d) is not None
            )
        )
        # Strongest contributions first, but an unclassified channel or a
        # quiet 180 days only fills a slot when nothing more telling is left.
        order = [d for _c, _i, d in contributions]
        order = [d for d in order if _informative(d, s.facts)] + [
            d for d in order if not _informative(d, s.facts)
        ]
        reasons = [reason_text(d, s.facts, company_short) for d in order[:3]]
        rows.append(
            RankedRow(
                rep_id=rep.pk,
                name=rep.display_name,
                nmls_id=rep.nmls_id,
                fit_score=fit_score(s.dimensions, weights),
                rank=None,
                building=s.building,
                reasons=reasons,
                dimensions=s.dimensions,
                channel_type=rep.channel_type,
                last_funded_on=s.facts.get("last_funded_on"),
                licensed_states=list(rep.licensed_states),
            )
        )
    rows.sort(
        key=lambda r: (
            r.building,
            -r.fit_score,
            -r.dimensions.get("track_record", 0),
            r.name,
            r.rep_id,
        )
    )
    for i, row in enumerate(r for r in rows if not r.building):
        row.rank = i + 1
    _eligible, excluded = campaign_candidates(campaign)
    return Ranking(
        weights=weights,
        ranked=rows,
        excluded=[
            {
                "rep_id": e.unit.pk,
                "name": str(e.unit),
                "nmls_id": e.unit.nmls_id,
                "reason": e.reason,
            }
            for e in excluded
        ],
    )
