"""Which financial_status row the August 2026 "-1" rate repair rewrote.

EXSTNGIMPL-315. Two commands need this answer and must not answer it
differently: ``backfill_provenance_row_scope`` fixes the rows already written,
and ``import_field_provenance`` writes new ones. One rule, one place.

The repair replaced a ``-1`` sentinel with one of exactly two modelled values,
so a repaired row is identifiable by its rate alone. That is only decisive when
the client owns exactly ONE such row -- measured on production 2026-08-19,
8,042 of 8,043 clients do.

Deliberately conservative: an ambiguous client resolves to ``None``, which
leaves the provenance exception unscoped. Unscoped still means "any row", the
behaviour those rows have had since they were written, so an unresolved client
is never made worse. Guessing could brand the wrong row, and there is no
evidence left to settle it -- the repair overwrote the originals in place and
its backup CSVs are gone.
"""

from collections import defaultdict

from sales_app.services import (
    UNKNOWN_RATE_FALLBACK_DEFAULT,
    UNKNOWN_RATE_FALLBACK_LOW_ERA,
)

#: The only two values the "-1" repair ever wrote. Imported from services
#: rather than hardcoded so this cannot drift from the repair it describes.
REPAIR_RATES = (UNKNOWN_RATE_FALLBACK_LOW_ERA, UNKNOWN_RATE_FALLBACK_DEFAULT)


def repaired_row_by_user(user_ids):
    """Map each user_id to its single repaired ``financial_status_id``.

    Clients with no repaired row, or with more than one, are absent from the
    result rather than guessed at. One query for the whole set -- iterating
    per client would be thousands of round trips to production.
    """
    from sales_app.models import FinancialStatus

    found = defaultdict(list)
    for user_id, fs_id in FinancialStatus.objects.filter(
        user_id__in=list(user_ids), mortgage_current_rate__in=REPAIR_RATES
    ).values_list("user_id", "financial_status_id"):
        found[user_id].append(fs_id)

    return {uid: ids[0] for uid, ids in found.items() if len(ids) == 1}
