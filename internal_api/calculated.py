"""GET /internal/clients/<id>/calculated/: the engine's figures for one client.

The same figures the portal shows, from the same code, so the app has one set
of numbers (ADR 0008 in the app repo):

- A client on their own: the client page's. get_user_financial_data() is what
  user_detail renders (the newest financial_status row, services.py), and the
  15-year panel is _fifteen_year_option(), the page's own (scenario_15yr.py).
- A client in a household (two linked files): the Household page's figures,
  _household_benefits_for(), because the household is the dominant profile
  once two clients are linked (owner, 2026-10-21). That is the soft-pull
  calculation on the mortgage holder's file with both spouses' included debts.
  The person's own file's figures come alongside, under "ownFile".

Read-only, and unlike the client page it never pulls the title record, so
opening a client in the app spends no vendor call.

One deliberate difference from the page's dict: effectiveRateWithGoodLoan is a
fraction (0.0562), not the page's "5.62%" text, and null where the page says
"N/A". It is the page's rounded value, so the two always agree.
"""

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import Household, Users
from sales_app.views import (
    _fifteen_year_option,
    _household_benefits_for,
    _household_partner,
    _rate_reduction_pct_from_context,
    get_user_financial_data,
)

from .serializers import jsonable


def _effective_rate_fraction(shown):
    """The page's "5.62%" as 0.0562; None for "N/A" or anything unreadable."""
    if shown is None or isinstance(shown, (int, float)):
        return shown
    text = str(shown).strip().rstrip("%").strip()
    try:
        return round(float(text) / 100, 6)
    except ValueError:
        return None


def _fifteen_year_json(panel):
    """The 15-year panel as JSON: Decimals to numbers, dates to ISO."""
    if not panel.get("available"):
        return {"available": False, "reason": panel.get("reason")}
    c = panel["comparison"]

    def option(o):
        return {
            "months": o.months,
            "ratePct": o.rate_pct,
            "monthlyPI": o.monthly_pi,
            "monthlyTotal": o.monthly_total,
            "totalInterest": o.total_interest,
            # P&I paid over the term (scenario_15yr dropped its own total_paid).
            "totalPaid": o.loan_amount + o.total_interest,
            "payoffDate": o.payoff_date,
            "aprPct": o.apr_pct,
        }

    a = c.affordability
    return jsonable(
        {
            "available": True,
            "loanAmount": c.loan_amount,
            "homeValue": c.home_value,
            "monthlyEscrow": c.monthly_escrow,
            "firstPaymentDate": c.first_payment_date,
            "offer": option(c.offer),
            "fifteen": option(c.fifteen),
            "rateAdjustmentPct": c.rate_adjustment_pct,
            "interestSaved": c.interest_saved,
            "extraPerMonth": c.extra_per_month,
            "yearsSooner": c.years_sooner,
            "affordability": {
                "state": a.state,
                "message": a.message,
                "limitPct": a.limit_pct,
                "dtiOfferPct": a.dti_offer_pct,
                "dtiFifteenPct": a.dti_15_pct,
            },
            "milestones": [
                {
                    "year": r.year,
                    "offerBalance": r.offer_balance,
                    "fifteenBalance": r.fifteen_balance,
                    "offerEquity": r.offer_equity,
                    "fifteenEquity": r.fifteen_equity,
                }
                for r in panel["milestones"]
            ],
            "isFha": panel["is_fha"],
        }
    )


def _figure_set(calculated, financial_status, rate_difference):
    """One file's figures: financialData, calculatedData, the 15-year panel."""
    level = financial_status.level
    financial_data = jsonable(calculated.get("financialData") or {})
    # The engine's financialStatusId slot holds the prefetch cache, not an id
    # (the positional contract puts _prefetched_objects_cache there; see
    # _user_positional_data). Report the row's real id.
    financial_data["financialStatusId"] = financial_status.financial_status_id
    calculated_data = jsonable(calculated.get("calculatedData") or {})
    if "effectiveRateWithGoodLoan" in calculated_data:
        calculated_data["effectiveRateWithGoodLoan"] = _effective_rate_fraction(
            (calculated.get("calculatedData") or {}).get("effectiveRateWithGoodLoan")
        )
    return {
        "level": level,
        "financialStatusId": financial_status.financial_status_id,
        "financialData": financial_data,
        "calculatedData": calculated_data,
        "fifteenYear": _fifteen_year_json(
            _fifteen_year_option(financial_status.user_id, calculated, level)
        ),
        "rateDifference": jsonable(rate_difference),
    }


def _household_figures(user_id):
    """(household block, figure set) for a linked client, or (None, None)."""
    household_id, _partner = _household_partner(user_id)
    if household_id is None:
        return None, None
    household = Household.objects.filter(pk=household_id).first()
    if household is None:
        return None, None
    benefits = _household_benefits_for(household)
    if not benefits or not benefits.get("calculated_data"):
        return None, None
    anchor = benefits["anchor"]
    anchor_file = latest_financial_status(
        Users.objects.prefetch_related("financialstatus_set").get(pk=anchor.user_id)
    )
    block = {
        "householdId": household.id,
        "memberUserIds": [m.user_id for m in household.active_members],
        # The member whose loan the household figures are priced on: the
        # file with the larger mortgage balance.
        "anchorUserId": anchor.user_id,
        "bothPulled": bool(benefits.get("both_pulled")),
    }
    return block, _figure_set(
        benefits["calculated_data"], anchor_file, benefits.get("rate_difference")
    )


def calculated_for(user_id):
    """The /calculated payload. Raises Http404 for an unknown client."""
    context = get_user_financial_data(user_id)
    calculated = context["calculated_data"]
    financial_status = context["financial_status"]
    if calculated is None or financial_status is None:
        return {
            "userId": user_id,
            "available": False,
            "reason": context.get("error")
            or "No financial data available for this user.",
        }

    own = _figure_set(
        calculated, financial_status, _rate_reduction_pct_from_context(context)
    )
    household, household_figures = _household_figures(user_id)
    figures = household_figures or own
    return {
        "userId": user_id,
        "available": True,
        "scope": "household" if household_figures else "client",
        # The person: logins and contact details stay per person even when
        # the figures are the household's.
        "userData": jsonable(calculated.get("userData") or {}),
        **figures,
        "household": household,
        "ownFile": own if household_figures else None,
    }
