"""How many DataMoon calls we allow ourselves per day.

THE CAP BELOW IS OURS, NOT THE VENDOR'S. DataMoon publishes no quota, no price
and no credits endpoint -- probed on 2026-09-28, everything except the two
GetDataBy* endpoints 404s. So this is a self-imposed ceiling chosen to make a
runaway loop cheap, not a limit anyone has confirmed.

Why one is needed at all: 220,196 clients have a usable phone number. At an
unknown per-call price an unguarded backfill is an unbounded invoice -- roughly
$2,200 at a penny a call, $22,000 at a dime. Nobody has agreed to either.

Replace DAILY_CALL_CAP once the vendor answers on pricing. Counting is by
ledger row rather than a process counter so it survives a restart and covers
every caller, the way completeness/budget.py does for RealEstateAPI.
"""

from django.utils import timezone

from sales_app.models import ApiCallLedger

DAILY_CALL_CAP = 1_000

# Both Enrichment API endpoints. Other vendors' rows must not consume our cap.
ENDPOINTS = ("GetDataByPhone", "GetDataByEmail")


def day_start(now=None):
    now = now or timezone.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def calls_today(now=None):
    """Every DataMoon call today, whoever made it."""
    now = now or timezone.now()
    return ApiCallLedger.objects.filter(
        endpoint__in=ENDPOINTS, called_at__gte=day_start(now), called_at__lte=now
    ).count()


def remaining_today(now=None):
    """Calls we may still make right now, never below zero."""
    return max(0, DAILY_CALL_CAP - calls_today(now))
