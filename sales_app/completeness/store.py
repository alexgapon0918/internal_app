"""The one place a PropertyDetail payload is fetched and persisted.

Lifted verbatim out of fetch_property_data's loop, because three callers now
need it: that command, the Property Timeline page, and the Property Data page.
Before this existed, property_detail_view called the vendor on every single
page open and stored nothing, so each rep click was billed.

Nothing here writes a FIGURE to users or financial_status. A deed lender and
a bureau servicer are different facts that legitimately differ; these values
fill display gaps only, labelled as public-record sourced. The one write is a
name: the title's co-owner into the client's Spouse Name (EXSTNGIMPL-395, see
spouse_sync.py), which is what that column is documented to hold.

The one exception lives outside this module, in completeness/autofill.py:
when a rep creates a client by hand, blank fields are filled from a
name-confirmed title under the Edit page's guards. It is called explicitly by
the create paths, never by a store.
"""

import logging

from django.db import transaction
from django.utils import timezone

from sales_app.completeness.crossval import extract_crossval, extract_liens
from sales_app.completeness.deed import classify_outcome, extract_deed, name_matches
from sales_app.completeness.spouse_sync import sync_spouse_from_title
from sales_app.models import PropertyLien, PropertyRecord
from sales_app.property_tax import record_reading
from sales_app.utils.zip_code import format_zip_code

# This import must stay top-level, and views.py must NOT import this module
# at module scope -- views.py is only ~800 lines into defining
# fetch_property_detail_api when it would need to import store, so a
# module-level import there would close a cycle on a name that does not
# exist yet. Callers inside views.py import fetch_and_store inside the
# function body instead, the same workaround signals.py already uses for
# sales_app.views.compute_cached_monthly_savings_decimal (see signals.py:40).
from sales_app.views import fetch_property_detail_api

logger = logging.getLogger(__name__)


def store_property_record(user, payload):
    """Persist one vendor payload against a client, overwriting any prior row.

    fetched_at is set explicitly rather than relying on the model default,
    which only fires on INSERT. Omitting it on the UPDATE path leaves the old
    timestamp in place, so the row keeps re-selecting by cooldown age and gets
    re-fetched forever (see PropertyRecord.fetched_at's help_text).
    """
    outcome = classify_outcome(payload)
    defaults = {
        # EXSTNGIMPL-325 B8: this must match the string the call was actually
        # made with, and fetch_property_detail_api formats the ZIP. users.
        # zip_code is an integer, so for the 8,397 clients whose ZIP begins 0
        # a raw read records a 4-digit ZIP -- an audit field that disagrees
        # with the request it claims to describe, and which would misfire the
        # moment PropertyRecord's "detects a moved client" comparison is
        # implemented.
        "address_used": (
            f"{user.address}, {user.city} {user.state} "
            f"{format_zip_code(user.zip_code)}"
        ),
        "outcome": outcome,
        "fetched_at": timezone.now(),
    }
    # A failed call is not an answer: a timeout or 5xx must not overwrite a
    # client's already-stored deed data, payload or name confirmation with
    # the blanks that a None payload produces. A not_found IS the vendor
    # answering -- the address is confirmed to have nothing on it -- so that
    # outcome still clears stale columns below, on purpose.
    if outcome != PropertyRecord.Outcome.ERROR:
        defaults["payload"] = payload if isinstance(payload, dict) else None
        defaults["name_confirmed"] = name_matches(
            payload, user.first_name, user.last_name
        )
        defaults.update(extract_deed(payload))
        # Every cross-validation column, from the same payload. Same rule as
        # the deed columns: a not_found clears them, an error leaves them.
        defaults.update(extract_crossval(payload))

    # Read before the overwrite: the spouse sync compares the deed it replaces
    # with the new one, to tell a re-fetch of the same deed from a new one.
    previous_payload = (
        PropertyRecord.objects.filter(user_id=user.user_id)
        .values_list("payload", flat=True)
        .first()
    )

    with transaction.atomic():
        record, _created = PropertyRecord.objects.update_or_create(
            user_id=user.user_id,
            defaults=defaults,
        )
        if outcome != PropertyRecord.Outcome.ERROR:
            replace_liens(record)

    # The vendor call is already paid for and the record is saved; a fault in
    # the name sync must not lose it, so it is logged rather than raised. Its
    # own savepoint, so a database error there cannot poison the caller's
    # transaction either.
    try:
        with transaction.atomic():
            sync_spouse_from_title(
                user, record.outcome, record.payload, previous_payload
            )
    except Exception:
        logger.exception("spouse sync failed for user %s", user.user_id)

    # EXSTNGIMPL-312. PropertyRecord above is overwritten in place on every
    # refresh, so without this line the previous county tax reading is gone
    # and "how much did your tax go up" stays unanswerable forever. One row
    # per (client, tax year): re-reading a client whose county has not
    # reassessed updates that year's row rather than inventing a second
    # data point. See sales_app/property_tax.py.
    #
    # Only on a real answer. An ERROR payload has already been excluded from
    # the column writes above for the same reason -- a timeout is not a
    # county saying the tax changed.
    # The outcome and name_confirmed gates live inside record_reading, so the
    # store hook and the backfill cannot drift apart on which records are
    # trustworthy enough to keep (review of #405).
    #
    # Fail-open, and not for tidiness. This module is on the path of every
    # /property-detail/ and /property-timeline/ view, and production
    # migrations in this repo are applied BY HAND -- so between a deploy and
    # someone running migrate, property_tax_readings does not exist.
    # Unguarded, that window turns a display-only tax figure into a 500 on
    # both property pages for every client. The deed record above is already
    # committed by this point and is the part that matters; a missed reading
    # is recoverable by the backfill command, an outage is not.
    try:
        record_reading(record)
    except Exception:
        logger.exception("property tax: could not record reading for %s", user.user_id)

    return record


def replace_liens(record):
    """Rewrite a record's PropertyLien rows from its stored payload.

    Wholesale, because the payload is the whole truth: a lien released since
    the last fetch must disappear, not linger as open.
    """
    PropertyLien.objects.filter(record=record).delete()
    rows = extract_liens(record.payload) if isinstance(record.payload, dict) else []
    PropertyLien.objects.bulk_create(
        [PropertyLien(record=record, user_id=record.user_id, **row) for row in rows]
    )
    return len(rows)


def refresh_crossval(record):
    """Re-extract one stored record's cross-validation columns and liens.

    For rows stored before these columns existed, or by an older
    CROSSVAL_VERSION. Reads only the stored payload: no vendor call. An ERROR
    row has no payload worth reading and is left alone.
    """
    if record.outcome == PropertyRecord.Outcome.ERROR:
        return False
    values = extract_crossval(record.payload)
    with transaction.atomic():
        PropertyRecord.objects.filter(pk=record.pk).update(**values)
        for column, value in values.items():
            setattr(record, column, value)
        replace_liens(record)
    return True


def fetch_and_store(user, caller):
    """Spend one vendor call for this client and persist whatever comes back.

    A miss is stored as deliberately as a hit: without a row, the next page
    view would call the vendor again for an address the vendor has already
    said it knows nothing about.
    """
    payload = fetch_property_detail_api(user, caller=caller)
    return store_property_record(user, payload)
