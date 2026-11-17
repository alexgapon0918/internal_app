"""Who to fetch, and how many of them the allowance permits.

Kept out of the command so it is testable without a vendor, and so the cap
arithmetic -- the part that decides how much money gets spent -- is covered by
plain unit tests.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from sales_app.models import PropertyRecord

COOLDOWN_DAYS = 180
NOT_FOUND_COOLDOWN_DAYS = 365


def needs_fetch(record, now, refresh=False):
    """Would a call for this client tell us anything new.

    An address that did not resolve does not start resolving, so a miss is held
    for a full year rather than the standard cooldown. An error is retried
    immediately -- it means we never got an answer, not that there is none.
    """
    if refresh or record is None:
        return True
    if record.outcome == PropertyRecord.Outcome.ERROR:
        return True
    if record.outcome == PropertyRecord.Outcome.NOT_FOUND:
        cooldown = NOT_FOUND_COOLDOWN_DAYS
    else:
        cooldown = COOLDOWN_DAYS
    return record.fetched_at <= now - timedelta(days=cooldown)


@dataclass
class FetchPlan:
    to_call: list = field(default_factory=list)
    skipped_for_cooldown: int = 0
    skipped_for_budget: int = 0


def plan_fetch(user_ids, remaining, max_calls, now, refresh=False):
    """Decide exactly which user ids this run will spend a call on."""
    user_ids = list(user_ids)
    records = {
        record.user_id: record
        for record in PropertyRecord.objects.filter(user_id__in=user_ids)
    }
    eligible = []
    skipped_cooldown = 0
    for user_id in user_ids:
        if needs_fetch(records.get(user_id), now, refresh=refresh):
            eligible.append(user_id)
        else:
            skipped_cooldown += 1

    cap = remaining if max_calls is None else min(remaining, max_calls)
    return FetchPlan(
        to_call=eligible[:cap],
        skipped_for_cooldown=skipped_cooldown,
        skipped_for_budget=max(0, len(eligible) - cap),
    )
