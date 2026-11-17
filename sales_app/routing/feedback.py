""" "Rank wrong" feedback and the quarterly weight review (BR-12, EXSTNGIMPL-528).

- Jason and George mark any ranked row "rank wrong" with a reason from a short
  list plus free text; BR-7 overrides are captured the same way (kind
  "override"). A mark snapshots the row's rank, fit score and dimensions.
- ``weight_review(start, end)`` is the admin's quarterly report: marks by
  dimension, results by rank decile against actual fundings, and suggested
  weight changes, each with its evidence.
- Weights change only when an admin applies them (``apply_weights``), which
  is logged with who and when. Nothing here changes a weight by itself.

Marks are attributed to a dimension: "capacity" to momentum, "licensing" to
geography; "weaker" (ranked too high) to the dimension that lifted the row
most; "stronger" (ranked too low) to the applicable dimension that lifted it
least; "other" to none.
"""

import statistics
from decimal import Decimal

from django.db import transaction

from sales_app.models import (
    Campaign,
    CampaignTarget,
    ClosedLoan,
    PlatformRole,
    RankFeedback,
    RoutingWeightChange,
)
from sales_app.org_scope import can_see_scores
from sales_app.routing.scoring import DIMENSIONS, normalize_weights, rank

REASON_DIMENSION = {"capacity": "momentum", "licensing": "geography"}
STEP = 5  # suggested change per dimension, in weight points
MIN_LOS = 5  # fewer ranked LOs than this: no correlation-based suggestion


def record_mark(campaign, rep_id, user, reason, text="", kind=RankFeedback.RANK_WRONG):
    """Store a mark on one ranked row. A reason is required; "other" needs text."""
    if reason not in dict(RankFeedback.REASON_CHOICES):
        raise ValueError("Choose a reason for the mark.")
    text = (text or "").strip()
    if reason == "other" and not text:
        raise ValueError('"Other" needs a few words of explanation.')
    if not can_see_scores(user):
        raise PermissionError("Only managers and AEs can mark a ranking.")
    row = next((r for r in rank(campaign).ranked if r.rep_id == rep_id), None)
    return RankFeedback.objects.create(
        campaign=campaign,
        broker_rep_id=rep_id,
        kind=kind,
        reason=reason,
        text=text,
        rank_at_mark=row.rank if row else None,
        fit_score_at_mark=Decimal(str(row.fit_score)) if row else None,
        dimensions_at_mark=row.dimensions if row else {},
        weights_at_mark=normalize_weights(campaign.weights),
        actor_user_id=user.pk,
        actor_username=user.get_username(),
    )


def attributed_dimension(mark):
    if mark.reason in REASON_DIMENSION:
        return REASON_DIMENSION[mark.reason]
    dims = {k: v for k, v in (mark.dimensions_at_mark or {}).items() if v is not None}
    weights = mark.weights_at_mark or {}
    if not dims or mark.reason not in ("weaker", "stronger"):
        return None
    contribution = {k: v * float(weights.get(k, 0)) for k, v in dims.items()}
    pick = max if mark.reason == "weaker" else min
    return pick(sorted(contribution), key=lambda k: contribution[k])


def _fundings(campaign, rep_id):
    return ClosedLoan.objects.filter(
        broker_rep_id=rep_id,
        product=campaign.product,
        outcome=ClosedLoan.FUNDED,
        funded_on__gte=campaign.start_date,
        funded_on__lte=campaign.end_date,
    ).count()


def weight_review(start, end):
    """The weight-review report for campaigns that started in [start, end]."""
    campaigns = list(
        Campaign.objects.filter(start_date__gte=start, start_date__lte=end)
    )
    marks = list(RankFeedback.objects.filter(campaign__in=campaigns))

    by_dimension = {d: {"weaker": 0, "stronger": 0, "other": 0} for d in DIMENSIONS}
    unattributed = 0
    for mark in marks:
        dim = attributed_dimension(mark)
        if dim is None:
            unattributed += 1
            continue
        key = mark.reason if mark.reason in ("weaker", "stronger") else "other"
        by_dimension[dim][key] += 1

    deciles = {d: {"los": 0, "fundings": 0} for d in range(1, 11)}
    pairs = {d: [] for d in DIMENSIONS}  # (dimension score, fundings) per ranked LO
    for campaign in campaigns:
        ranked = [r for r in rank(campaign).ranked if r.rank is not None]
        targeted = set(
            campaign.targets.filter(group=CampaignTarget.TARGETED).values_list(
                "broker_rep_id", flat=True
            )
        )
        n = len(ranked)
        for row in ranked:
            fundings = _fundings(campaign, row.rep_id)
            decile = (row.rank - 1) * 10 // n + 1  # rank 1 is always decile 1
            deciles[decile]["los"] += 1
            deciles[decile]["fundings"] += fundings
            if row.rep_id in targeted or not targeted:
                for d in DIMENSIONS:
                    if row.dimensions.get(d) is not None:
                        pairs[d].append((row.dimensions[d], fundings))
    for entry in deciles.values():
        entry["fundings_per_lo"] = (
            str((Decimal(entry["fundings"]) / entry["los"]).quantize(Decimal("0.01")))
            if entry["los"]
            else None
        )

    current = normalize_weights(None)
    suggestions = []
    for d in DIMENSIONS:
        evidence = []
        change = 0
        xs = [p[0] for p in pairs[d]]
        ys = [p[1] for p in pairs[d]]
        corr = None
        if len(xs) >= MIN_LOS and len(set(xs)) > 1 and len(set(ys)) > 1:
            corr = statistics.correlation(xs, ys)
            evidence.append(
                f"correlation {corr:+.2f} with fundings across {len(xs)} LOs"
            )
            if corr >= 0.3:
                change += STEP
            elif corr <= 0:
                change -= STEP
        weaker, stronger = by_dimension[d]["weaker"], by_dimension[d]["stronger"]
        if weaker >= 3 and weaker > stronger:
            change -= STEP
            evidence.append(f"{weaker} 'ranked too high' marks")
        elif stronger >= 3 and stronger > weaker:
            change += STEP
            evidence.append(f"{stronger} 'ranked too low' marks")
        change = max(-current[d], change)
        if change:
            suggestions.append(
                {
                    "dimension": d,
                    "current": current[d],
                    "suggested": current[d] + change,
                    "change": change,
                    "evidence": "; ".join(evidence),
                    "correlation": None if corr is None else round(corr, 2),
                }
            )
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "campaigns": len(campaigns),
        "marks": len(marks),
        "marks_by_dimension": by_dimension,
        "unattributed_marks": unattributed,
        "deciles": deciles,
        "current_weights": current,
        "suggestions": suggestions,
    }


def is_admin(user):
    """True only with an admin PlatformRole. is_superuser alone grants
    nothing (Salvador, 2026-10-23)."""
    return PlatformRole.objects.filter(
        user_id=getattr(user, "pk", None), role=PlatformRole.ADMIN
    ).exists()


def apply_weights(user, weights, note=""):
    """An admin sets new default weights; logged with who and when."""
    if not is_admin(user):
        raise PermissionError("Only an admin can change the default weights.")
    new = normalize_weights(weights)
    with transaction.atomic():
        return RoutingWeightChange.objects.create(
            old_weights=normalize_weights(None),
            new_weights=new,
            note=(note or "").strip(),
            applied_by_user_id=user.pk,
            applied_by_username=user.get_username(),
        )
