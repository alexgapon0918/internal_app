"""Campaign scoreboard figures (BR-10, EXSTNGIMPL-526); V3 only renders them.

Per targeted loan officer and in total: submissions, locks and fundings of
the campaign's product inside its area, from the campaign start to today (or
its end), against the goal, with the days left, a pace status and BR-8's
comparison column.

Pace: expected = goal x days elapsed / days in the campaign. Actual / expected
of 1.10 or more is "ahead", under 0.90 "behind", otherwise "on_track". The
goal is the volume goal when set, else the unit goal; no goal, no status.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sales_app.models import CampaignTarget, ClosedLoan
from sales_app.routing.lift import in_campaign_area, lift_report

AHEAD, BEHIND = Decimal("1.10"), Decimal("0.90")
CENT = Decimal("0.01")


def pace(goal, actual, days_elapsed, days_total):
    """{"expected", "actual", "pct_of_goal", "status"} for a goal, or None."""
    if not goal:
        return None
    goal, actual = Decimal(goal), Decimal(actual)
    if days_elapsed <= 0:
        status, expected = "not_started", Decimal("0")
    else:
        expected = goal * days_elapsed / days_total
        ratio = actual / expected
        status = (
            "ahead" if ratio >= AHEAD else "behind" if ratio < BEHIND else "on_track"
        )
    return {
        "goal": str(goal.quantize(CENT, ROUND_HALF_UP)),
        "expected": str(expected.quantize(CENT, ROUND_HALF_UP)),
        "actual": str(actual.quantize(CENT, ROUND_HALF_UP)),
        "pct_of_goal": str(
            (actual / goal * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
        ),
        "status": status,
    }


def scoreboard(campaign, as_of=None):
    as_of = as_of or date.today()
    start, end = campaign.start_date, campaign.end_date
    window_end = min(end, as_of)
    days_total = (end - start).days + 1
    days_elapsed = max(0, min(days_total, (window_end - start).days + 1))
    days_left = max(0, (end - as_of).days)

    targets = list(
        campaign.targets.filter(group=CampaignTarget.TARGETED)
        .select_related("broker_rep")
        .order_by("broker_rep__full_name", "broker_rep__username")
    )
    rep_ids = [t.broker_rep_id for t in targets]
    loans = in_campaign_area(
        campaign,
        ClosedLoan.objects.filter(broker_rep_id__in=rep_ids, product=campaign.product),
    )

    def within(d):
        return d is not None and start <= d <= window_end

    lift = lift_report(campaign, as_of) if rep_ids else None
    lift_rows = {r["rep_id"]: r for r in (lift["per_lo"] if lift else [])}
    rows = []
    for t in targets:
        mine = [ln for ln in loans if ln.broker_rep_id == t.broker_rep_id]
        funded = [
            ln
            for ln in mine
            if ln.outcome == ClosedLoan.FUNDED and within(ln.funded_on)
        ]
        rows.append(
            {
                "rep_id": t.broker_rep_id,
                "name": t.broker_rep.display_name,
                "submissions": sum(1 for ln in mine if within(ln.submitted_on)),
                "locks": sum(1 for ln in mine if within(ln.locked_on)),
                "fundings": len(funded),
                "funded_volume": str(
                    sum((ln.amount for ln in funded), Decimal("0.00"))
                ),
                "comparison": lift_rows.get(t.broker_rep_id, {}).get("lift"),
            }
        )
    total = {
        "submissions": sum(r["submissions"] for r in rows),
        "locks": sum(r["locks"] for r in rows),
        "fundings": sum(r["fundings"] for r in rows),
        "funded_volume": str(
            sum((Decimal(r["funded_volume"]) for r in rows), Decimal("0.00"))
        ),
        "comparison": lift["total"].get("lift") if lift else None,
    }
    if campaign.goal_volume:
        goal_pace = pace(
            campaign.goal_volume, total["funded_volume"], days_elapsed, days_total
        )
        goal_kind = "volume"
    elif campaign.goal_units:
        goal_pace = pace(
            campaign.goal_units, total["fundings"], days_elapsed, days_total
        )
        goal_kind = "units"
    else:
        goal_pace, goal_kind = None, None
    return {
        "campaign_id": campaign.pk,
        "as_of": as_of.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "days_total": days_total,
        "days_elapsed": days_elapsed,
        "days_left": days_left,
        "goal_kind": goal_kind,
        "pace": goal_pace,
        "comparison_method": lift["method"] if lift else None,
        "comparison_mode": lift["mode"] if lift else None,
        "per_lo": rows,
        "total": total,
    }
