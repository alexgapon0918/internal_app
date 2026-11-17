"""Campaign lift: baseline comparison or holdout group (BR-8, EXSTNGIMPL-524).

The mode follows the number of eligible loan officers (BR-4's candidates):

- **Baseline** (under HOLDOUT_THRESHOLD): each targeted LO's target-product
  fundings during the campaign against their own prior 90 days, both
  normalised per 30 days.
- **Holdout** (HOLDOUT_THRESHOLD or more): HOLDOUT_SHARE of the eligible LOs
  are held back at random. The seed is stored on the campaign, so the same
  draw can be reproduced. Lift is the targeted LOs' average fundings per LO
  per 30 days against the holdout's.

Fundings count when the product is the campaign's and, if the campaign names
states or counties, the loan is inside them. Units and volume are reported
absolute and in %, with the method stated. All math is here; V3 only shows it.
"""

import random
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from sales_app.models import CampaignTarget, ClosedLoan
from sales_app.routing.licensing import campaign_candidates

HOLDOUT_THRESHOLD = 10
HOLDOUT_SHARE = Decimal("0.20")
BASELINE_DAYS = 90
CENT = Decimal("0.01")


def measurement_mode(eligible_count):
    return "holdout" if eligible_count >= HOLDOUT_THRESHOLD else "baseline"


def holdout_sample(rep_ids, seed):
    """The held-out LO ids for ``seed``: the same seed always gives the same draw."""
    ids = sorted(rep_ids)
    size = max(
        1, int((Decimal(len(ids)) * HOLDOUT_SHARE).to_integral_value(ROUND_HALF_UP))
    )
    return sorted(random.Random(seed).sample(ids, size))


def draw_holdout(campaign, seed=None):
    """Fix the campaign's measurement mode and, in holdout mode, its holdout.

    Runs once: a campaign that already has a mode keeps it and its draw.
    Returns the held-out rep ids (empty in baseline mode).
    """
    if campaign.measurement_mode:
        return sorted(
            campaign.targets.filter(group=CampaignTarget.HOLDOUT).values_list(
                "broker_rep_id", flat=True
            )
        )
    eligible, _excluded = campaign_candidates(campaign)
    mode = measurement_mode(len(eligible))
    held = []
    with transaction.atomic():
        if mode == "holdout":
            seed = (
                seed if seed is not None else random.SystemRandom().randrange(1, 2**31)
            )
            held = holdout_sample([r.pk for r in eligible], seed)
            for rep_id in held:
                CampaignTarget.objects.update_or_create(
                    campaign=campaign,
                    broker_rep_id=rep_id,
                    defaults={"group": CampaignTarget.HOLDOUT},
                )
            campaign.holdout_seed = seed
        campaign.measurement_mode = mode
        campaign.measurement_fixed_at = timezone.now()
        campaign.save(
            update_fields=["measurement_mode", "holdout_seed", "measurement_fixed_at"]
        )
    return held


def in_campaign_area(campaign, qs):
    """The loans of ``qs`` inside the campaign's counties, else states, else all."""
    if campaign.counties:
        pairs = [c.split(":", 1) for c in campaign.counties if ":" in c]
        return [ln for ln in qs if [ln.state, ln.county] in pairs]
    if campaign.states:
        return list(qs.filter(state__in=[s.upper() for s in campaign.states]))
    return list(qs)


def _target_fundings(campaign, rep_ids, start, end):
    loans = in_campaign_area(
        campaign,
        ClosedLoan.objects.filter(
            broker_rep_id__in=rep_ids,
            product=campaign.product,
            outcome=ClosedLoan.FUNDED,
            funded_on__gte=start,
            funded_on__lte=end,
        ),
    )
    by_rep = {rep_id: [0, Decimal("0.00")] for rep_id in rep_ids}
    for ln in loans:
        by_rep[ln.broker_rep_id][0] += 1
        by_rep[ln.broker_rep_id][1] += ln.amount
    return by_rep


def _per30(value, days):
    return (Decimal(value) * 30 / Decimal(days)).quantize(CENT, ROUND_HALF_UP)


def _lift(during, before):
    absolute = (during - before).quantize(CENT, ROUND_HALF_UP)
    pct = (
        (absolute / before * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
        if before
        else None
    )
    return absolute, pct


def lift_report(campaign, as_of=None):
    """The lift report for a campaign, as plain data (Decimals as strings)."""
    as_of = as_of or date.today()
    start = campaign.start_date
    end = min(campaign.end_date, as_of)
    days = max(1, (end - start).days + 1)
    mode = campaign.measurement_mode or "baseline"
    targeted = sorted(
        campaign.targets.filter(group=CampaignTarget.TARGETED).values_list(
            "broker_rep_id", flat=True
        )
    )
    during = _target_fundings(campaign, targeted, start, end)

    def side(units, volume, span):
        return {"units": _per30(units, span), "volume": _per30(volume, span)}

    rows = []
    if mode == "baseline":
        prior = _target_fundings(
            campaign,
            targeted,
            start - timedelta(days=BASELINE_DAYS),
            start - timedelta(days=1),
        )
        totals = {"during": [0, Decimal("0")], "compare": [0, Decimal("0")]}
        for rep_id in targeted:
            d, p = during[rep_id], prior[rep_id]
            totals["during"][0] += d[0]
            totals["during"][1] += d[1]
            totals["compare"][0] += p[0]
            totals["compare"][1] += p[1]
            rows.append(
                _row(rep_id, side(d[0], d[1], days), side(p[0], p[1], BASELINE_DAYS))
            )
        total = _row(
            None,
            side(*totals["during"], days),
            side(*totals["compare"], BASELINE_DAYS),
        )
        method = (
            "Baseline: each targeted loan officer's target-product fundings during "
            f"the campaign vs their own prior {BASELINE_DAYS} days, per 30 days."
        )
    else:
        held = sorted(
            campaign.targets.filter(group=CampaignTarget.HOLDOUT).values_list(
                "broker_rep_id", flat=True
            )
        )
        hold = _target_fundings(campaign, held, start, end)
        for rep_id in targeted:
            rows.append(_row(rep_id, side(*during[rep_id], days), None))

        def avg(group):
            n = max(1, len(group))
            return (
                Decimal(sum(v[0] for v in group.values())) / n,
                sum((v[1] for v in group.values()), Decimal("0")) / n,
            )

        total = _row(None, side(*avg(during), days), side(*avg(hold), days))
        method = (
            f"Holdout: {len(held)} of {len(held) + len(targeted)} comparable loan officers "
            f"held back at random (seed {campaign.holdout_seed}); average target-product "
            "fundings per loan officer per 30 days, targeted vs holdout."
        )
    return {
        "mode": mode,
        "method": method,
        "window": {"start": start.isoformat(), "end": end.isoformat(), "days": days},
        "per_lo": rows,
        "total": total,
    }


def _row(rep_id, during, compare):
    row = {"rep_id": rep_id, "during": _strs(during)}
    if compare is not None:
        units_abs, units_pct = _lift(during["units"], compare["units"])
        vol_abs, vol_pct = _lift(during["volume"], compare["volume"])
        row.update(
            compare=_strs(compare),
            lift={
                "units": str(units_abs),
                "units_pct": None if units_pct is None else str(units_pct),
                "volume": str(vol_abs),
                "volume_pct": None if vol_pct is None else str(vol_pct),
            },
        )
    return row


def _strs(d):
    return {k: str(v) for k, v in d.items()}
