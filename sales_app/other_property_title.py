"""Title for each of a client's OTHER properties, and its three-way lien check.

The subject property's title is pulled on profile open (views._pull_title_record).
Until this, the client's other Pre-Fi properties (PropertyEntry, is_primary
False) never got one, so their liens had one source: Pre-Fi's OpenLoans.

On demand only -- a rep's "Pull titles" on the soft-pull page or the DSCR
dashboard, or a caller building the master MISMO -- never in bulk:

* fetch_other_property_title() spends one PropertyDetail call for one
  property, through the same client, ledger (caller "other_property") and
  live budget as the subject's pull, and the same cooldown
  (completeness.fetch.needs_fetch). It stores the answer the subject's way:
  a PropertyRecord with its PropertyLien rows, linked to the entry by
  PropertyRecord.property_entry. No spouse sync and no tax reading: those
  describe the client's own home.
* cross_check_other_properties() pairs each property's title liens, its Pre-Fi
  OpenLoans and the credit trades assigned to it (realestate_crossval). One
  loan seen three times is one lien. Reads only stored data.

A credit trade is assigned to a property when it is one of that property's
OpenLoans (balance within 10%, lender first word: PR #609's rule). The primary
property claims first, so the client's own mortgage is never handed to a
rental with a similar balance. Nothing here writes a figure to the file.
"""

import logging
import operator
import re
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from sales_app import realestate_crossval as rx
from sales_app.completeness.budget import remaining_for_live
from sales_app.completeness.crossval import extract_crossval
from sales_app.completeness.deed import (
    _mortgage_entries,
    classify_outcome,
    extract_deed,
    name_matches,
)
from sales_app.completeness.fetch import needs_fetch
from sales_app.models import ApiCallLedger, PropertyEntry, PropertyRecord, SoftPullEntry

logger = logging.getLogger(__name__)

# Soft-pull categories that are liens on real estate, and the role each plays.
CREDIT_LIEN_ROLES = {
    SoftPullEntry.Category.MORTGAGE: rx.FIRST,
    SoftPullEntry.Category.SECOND_MORTGAGE: rx.SECOND,
    SoftPullEntry.Category.HELOC: rx.HELOC,
}
# Soft-pull rows mapped FROM Pre-Fi's OpenLoans (mapping.to_soft_pull_rows'
# fallback). They are Pre-Fi, not the bureau: counting them as credit would
# have Pre-Fi agree with itself.
PREFI_ROW_SOURCE = "prefi_property"

_CITY_STATE_ZIP = re.compile(
    r"^(?P<city>.*?)[,\s]+(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?$"
)


def split_address(raw):
    """Pre-Fi's "14 Union St\\nSan Diego, CA 92101" -> (street, city, state, zip).

    None when it doesn't parse: a call made with a guessed address is billed
    for a likely miss.
    """
    text = str(raw or "").strip()
    if "\n" in text:
        street, rest = text.split("\n", 1)
    else:
        street, _, rest = text.partition(",")
    match = _CITY_STATE_ZIP.match(rest.strip())
    if not street.strip() or not match:
        return None
    return (
        street.strip(),
        match["city"].strip(" ,"),
        match["state"].upper(),
        match["zip"],
    )


def title_record_for(entry):
    return PropertyRecord.all_records.filter(property_entry=entry).first()


def store_other_property_record(user, entry, address_used, payload):
    """Persist one PropertyDetail answer for another property, with its liens.

    Mirrors store.store_property_record: an ERROR never overwrites an earlier
    answer, fetched_at is set on every write.
    """
    from sales_app.completeness.store import replace_liens

    outcome = classify_outcome(payload)
    defaults = {
        "user_id": user.user_id,
        "address_used": address_used,
        "outcome": outcome,
        "fetched_at": timezone.now(),
    }
    if outcome != PropertyRecord.Outcome.ERROR:
        defaults["payload"] = payload if isinstance(payload, dict) else None
        defaults["name_confirmed"] = name_matches(
            payload, user.first_name, user.last_name
        )
        defaults.update(extract_deed(payload))
        defaults.update(extract_crossval(payload))
    with transaction.atomic():
        record, _ = PropertyRecord.all_records.update_or_create(
            property_entry=entry, defaults=defaults
        )
        if outcome != PropertyRecord.Outcome.ERROR:
            replace_liens(record)
    return record


def fetch_other_property_title(
    user, entry, caller=ApiCallLedger.Caller.OTHER_PROPERTY, now=None
):
    """The entry's title record, spending one call only when it needs one.

    No call for the primary property (the subject's pull owns it), inside the
    cooldown, with the month's live budget spent, or for an address that
    doesn't parse. Returns the stored record, or None.
    """
    now = now or timezone.now()
    record = title_record_for(entry)
    if entry.is_primary or not needs_fetch(record, now):
        return record
    parts = split_address(entry.address)
    if parts is None or remaining_for_live(now) <= 0:
        return record
    from sales_app.views import fetch_property_detail_api

    street, city, state, zip_code = parts
    target = SimpleNamespace(
        user_id=user.user_id,
        address=street,
        city=city,
        state=state,
        zip_code=zip_code,
        first_name=user.first_name,
        last_name=user.last_name,
    )
    payload = fetch_property_detail_api(target, caller=caller)
    return store_other_property_record(
        user, entry, f"{street}, {city} {state} {zip_code}", payload
    )


def pull_other_property_titles(user, caller=ApiCallLedger.Caller.OTHER_PROPERTY):
    """fetch_other_property_title for each of this client's other properties.

    One client, on demand. The budget is re-read before every call, so a run
    stops spending the moment the month's allowance is gone. A vendor fault on
    one property is logged and the rest still run.
    """
    records = []
    for entry in PropertyEntry.objects.filter(user_id=user.user_id, is_primary=False):
        try:
            records.append(fetch_other_property_title(user, entry, caller=caller))
        except Exception:
            logger.exception(
                "other-property title failed for user %s entry %s",
                user.user_id,
                entry.pk,
            )
    return records


# ------------------------------------------------------------- cross-check


@dataclass
class PropertyCrossCheck:
    """One other property's liens, as the three sources see them."""

    entry: PropertyEntry
    record: PropertyRecord = None
    groups: list = field(default_factory=list)
    count: rx.Agreement = None  # None: the title has nothing to count
    notes: list = field(default_factory=list)

    @property
    def has_title(self):
        return self.count is not None

    @property
    def summary(self):
        if not self.has_title:
            return "no title on file"
        file_n, title_n, prefi_n = rx.lien_counts(self.groups)
        counts = f"{title_n} on title, {prefi_n} on Pre-Fi, {file_n} on credit"
        return f"{len(self.groups)} lien(s): {counts}; {self.count.evidence}"


def credit_trades(user_id):
    """The client's itemized real-estate trades, as pair_liens reads them."""
    rows = SoftPullEntry.objects.filter(
        user_id=user_id, category__in=list(CREDIT_LIEN_ROLES), omitted=False
    ).exclude(source=PREFI_ROW_SOURCE)
    return [
        {
            "id": row.pk,
            "balance": row.balance_amount,
            "lender": row.lender,
            "role": CREDIT_LIEN_ROLES[row.category],
        }
        for row in rows
    ]


def _open_loans(entry):
    raw = entry.raw_payload if isinstance(entry.raw_payload, dict) else {}
    return [loan for loan in raw.get("OpenLoans") or [] if isinstance(loan, dict)]


def _claim(trades, loans):
    """The trades that are one of `loans`, removed from `trades`."""
    claimed = []
    for loan in loans:
        for trade in trades:
            if rx.credit_is_prefi(trade, loan):
                trades.remove(trade)
                claimed.append(trade)
                break
    return claimed


def _notes(groups):
    """What the paired sources disagree on, lien by lien."""
    notes = []
    for i, group in enumerate(groups, 1):
        if group.title is None or group.prefi is None:
            continue
        title_amount = rx.num(group.title.get("amount"))
        prefi_amount = rx.num(group.prefi.get("Amount"))
        if (
            title_amount
            and prefi_amount
            and not rx.amount_close(title_amount, prefi_amount)
        ):
            notes.append(
                f"Lien {i}: recorded amount ${title_amount:,.0f} on the title, "
                f"${prefi_amount:,.0f} on Pre-Fi"
            )
        title_date = rx.vendor_date(group.title.get("recordingDate"))
        prefi_date = rx.vendor_date(group.prefi.get("RecordingDate"))
        if title_date and prefi_date and not rx.date_close(title_date, prefi_date):
            notes.append(
                f"Lien {i}: recorded {title_date:%m/%d/%Y} on the title, "
                f"{prefi_date:%m/%d/%Y} on Pre-Fi"
            )
        title_lender = rx.lender_word(group.title.get("lenderName"))
        prefi_lender = rx.lender_word(group.prefi.get("LenderName"))
        if title_lender and prefi_lender and title_lender != prefi_lender:
            notes.append(
                f"Lien {i}: lender {group.title.get('lenderName')} on the title, "
                f"{group.prefi.get('LenderName')} on Pre-Fi"
            )
    return notes


def cross_check(entry, record, trades):
    """Pair one property's title liens, Pre-Fi OpenLoans and assigned trades.

    `trades` are the credit trades already assigned to this property. A title
    that failed or found nothing has no liens to count: the check says so
    rather than reading it as free and clear.
    """
    usable = record is not None and record.outcome in (
        PropertyRecord.Outcome.HIT,
        PropertyRecord.Outcome.NO_MORTGAGE,
    )
    title_entries = _mortgage_entries(record.payload) if usable else []
    groups = rx.pair_liens(title_entries, _open_loans(entry), trades)
    count = rx.three_way(*rx.lien_counts(groups), operator.eq) if usable else None
    return PropertyCrossCheck(
        entry=entry, record=record, groups=groups, count=count, notes=_notes(groups)
    )


def cross_check_other_properties(user_id):
    """{entry id: PropertyCrossCheck} for each non-primary property. No vendor call."""
    entries = list(
        PropertyEntry.objects.filter(user_id=user_id).order_by("-is_primary", "pk")
    )
    records = {
        r.property_entry_id: r
        for r in PropertyRecord.all_records.filter(property_entry__in=entries)
    }
    trades = credit_trades(user_id)
    checks = {}
    for entry in entries:
        claimed = _claim(trades, _open_loans(entry))
        if not entry.is_primary:
            checks[entry.pk] = cross_check(entry, records.get(entry.pk), claimed)
    return checks
