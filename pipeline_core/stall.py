"""GV-10: is a file stalled? Days in its stage against that stage's limit.

The limit is, first found: an admin's StageStallLimit row for the file's
lender, an admin's row for every lender, then stages.STALL_LIMITS (only the
dashboard and CAM defaults are confirmed). Closed and Ended have no limit, so
they are never stalled. A file is stalled once its days in stage EXCEED the
limit: 3 days in Dashboard opened is fine, a 4th is not.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from pipeline_core.models import StageStallLimit
from pipeline_core.stages import STALL_LIMITS, StallLimit


def business_days_between(start, end):
    """Weekdays after `start`, up to and including `end` (dates)."""
    days = (end - start).days
    if days <= 0:
        return 0
    weeks, extra = divmod(days, 7)
    count = weeks * 5
    for offset in range(1, extra + 1):
        if (start + timedelta(days=weeks * 7 + offset)).weekday() < 5:
            count += 1
    return count


@dataclass(frozen=True)
class StallStatus:
    days_in_stage: int
    limit: StallLimit | None
    stalled: bool


class StallRules:
    """Every admin limit, loaded once per request."""

    def __init__(self):
        self._rows = {
            (row.stage, row.lender_id): StallLimit(row.days, row.business_days, True)
            for row in StageStallLimit.objects.all()
        }

    def limit(self, stage, lender_id):
        return (
            self._rows.get((stage, lender_id))
            or self._rows.get((stage, None))
            or STALL_LIMITS.get(stage)
        )

    def status(self, stage, lender_id, entered_at, now=None):
        today = timezone.localdate(now or timezone.now())
        entered = timezone.localdate(entered_at)
        limit = self.limit(stage, lender_id)
        if limit is not None and limit.business_days:
            days = business_days_between(entered, today)
        else:
            days = max((today - entered).days, 0)
        return StallStatus(days, limit, limit is not None and days > limit.days)
