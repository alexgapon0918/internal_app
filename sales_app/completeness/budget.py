"""How much of the monthly RealEstateAPI allowance backfill and live traffic may each spend.

The allowance is shared: the portal calls PropertyDetail the first time a rep
opens a client's profile. A bulk run that claimed all 30,000 would leave reps unable to open a
property page for the rest of the month, so a reserve is held back for live
traffic; a backfill may only spend down to that reserve, while live traffic may
draw on the full allowance, reserve included.

Callers pass ``now`` rather than this module reading a clock, so month
boundaries are testable.
"""

from django.utils import timezone

from sales_app.models import ApiCallLedger

MONTHLY_ALLOWANCE = 30_000
LIVE_TRAFFIC_RESERVE = 3_000
ENDPOINT = "PropertyDetail"


def month_start(now=None):
    now = now or timezone.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def calls_this_month(now=None):
    """Every call against the endpoint this calendar month, whoever made it."""
    now = now or timezone.now()
    return ApiCallLedger.objects.filter(
        endpoint=ENDPOINT, called_at__gte=month_start(now), called_at__lte=now
    ).count()


def remaining_for_backfill(now=None):
    """Calls a bulk run may make right now, never below zero."""
    now = now or timezone.now()
    left = MONTHLY_ALLOWANCE - calls_this_month(now) - LIVE_TRAFFIC_RESERVE
    return max(0, left)


def remaining_for_live(now=None):
    """Calls live rep traffic may make right now, never below zero.

    Unlike remaining_for_backfill this does NOT subtract LIVE_TRAFFIC_RESERVE:
    the reserve exists for exactly this traffic. A rep who has opened a client
    on the phone is the reason the reserve is held back at all.
    """
    now = now or timezone.now()
    return max(0, MONTHLY_ALLOWANCE - calls_this_month(now))
