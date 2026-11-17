"""Resolve a CallTools screen pop to exactly one client.

CallTools fires a Connector from the agent's browser when a call starts,
passing whatever identifiers the contact record carries. `goodloan_user_id`
is exact; `phone_number` is the fallback for contacts uploaded before the
backfill and for inbound calls from numbers we have never dialled.

Kept free of HTTP and templates so the matching rules -- which is the part
that can silently show the wrong person's finances -- are directly testable.
"""

import re
from dataclasses import dataclass, field

from sales_app.utils.dedupe import live_users
from sales_app.utils.phone_utils import format_phone_for_storage

_PHONE_RE = re.compile(r"\+1\d{10}")

# users.user_id is models.AutoField -- Postgres `integer` (int4), not the
# BigAutoField/bigint used elsewhere in this codebase. goodloan_user_id comes
# from vendor/CSV data (Task 4's backfill), so an oversized value is plausible.
#
# This check is defence-in-depth, NOT a crash fix: the ORM already handles it.
# Django folds IntegerFieldOverflow into IntegerFieldExact, so an out-of-range
# `pk=` raises EmptyResultSet internally and no SQL is ever sent -- verified by
# probing up to 10**30 without an exception. Keep the check so a future
# refactor to raw SQL, where Postgres WOULD raise, degrades to the phone
# fallback instead of 500ing an agent mid-call.
_PG_INTEGER_RANGE = range(-2147483648, 2147483648)


@dataclass(frozen=True)
class PopResult:
    kind: str  # "match" | "ambiguous" | "unknown"
    user_id: int | None = None
    candidates: list = field(default_factory=list)
    phone: str | None = None


def _live_users():
    """Users excluding merged duplicates.

    Delegates to the shared helper. This filter used to live here and ONLY
    here, which is why the screen pop landed on the right record while the
    client list a rep browses rendered both halves of every merged pair
    (EXSTNGIMPL-325 category 6). One implementation now, so the two cannot
    drift again.
    """
    return live_users()


def resolve_screen_pop(user_id=None, phone=None):
    """Return a PopResult for the identifiers CallTools supplied.

    user_id is authoritative when it resolves. It may arrive blank (contact
    not yet backfilled) or stale, and neither must dead-end an agent who is
    already talking to someone, so both fall through to the phone match.
    """
    if user_id not in (None, ""):
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            uid = None
        if uid is not None and uid not in _PG_INTEGER_RANGE:
            uid = None
        if uid is not None:
            match = _live_users().filter(pk=uid).first()
            if match is not None:
                return PopResult(kind="match", user_id=match.user_id)

    if not phone:
        return PopResult(kind="unknown")

    normalised = format_phone_for_storage(phone)
    # format_phone_for_storage returns its input unchanged when it can't
    # extract 10 digits, so a non-phone string like "+1abcde12345" would
    # otherwise pass through unnormalised -- check the actual shape rather
    # than trusting the utility.
    if not _PHONE_RE.fullmatch(normalised):
        return PopResult(kind="unknown")

    candidates = list(_live_users().filter(phone_number=normalised)[:10])

    if len(candidates) == 1:
        return PopResult(kind="match", user_id=candidates[0].user_id, phone=normalised)
    if len(candidates) > 1:
        return PopResult(kind="ambiguous", candidates=candidates, phone=normalised)
    return PopResult(kind="unknown", phone=normalised)
